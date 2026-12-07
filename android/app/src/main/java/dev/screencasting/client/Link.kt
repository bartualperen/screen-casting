package dev.screencasting.client

import org.json.JSONException
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.BufferedOutputStream
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Socket
import java.nio.ByteBuffer
import java.security.SecureRandom
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.Executors
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSocket
import javax.net.ssl.X509TrustManager
import kotlin.concurrent.thread

/**
 * One connection to a host: USB (plain TCP through `adb reverse`) or Wi-Fi (TLS with the
 * host certificate pinned once paired). Receives what plays on the computer and its
 * notifications, sends button presses and the battery level.
 */
class Link(
    private val target: Target,
    private val deviceInfo: JSONObject,
    private val hosts: Hosts,
    private val listener: Listener,
) {
    /** pinnedFp == null on Wi-Fi means "pairing": accept the certificate, show the code. */
    data class Target(val host: String, val port: Int, val secure: Boolean, val pinnedFp: String? = null)

    interface Listener {
        fun onHello(link: Link, info: JSONObject)
        fun onPairCode(code: String, hostCode: String)
        fun onPaired(hostName: String)
        fun onDenied()
        fun onRemote(state: JSONObject)
        fun onArt(id: String, image: ByteArray)
        fun onNotifications(state: JSONObject)
        fun onDeck(state: JSONObject)
        fun onWeather(state: JSONObject)
    }

    companion object {
        // keep in sync with host/screencasting/protocol.py
        const val VERSION = 3
        const val T_HELLO = 0x01
        const val T_PAIR = 0x04
        const val T_PAIRED = 0x05
        const val T_DENIED = 0x06
        const val T_REMOTE = 0x07
        const val T_ART = 0x08
        const val T_NOTIFY = 0x09
        const val T_PING = 0x10
        const val T_PONG = 0x11
        const val T_STATS = 0x12
        const val T_INFO = 0x13
        const val T_CONTROL = 0x14
        const val T_DECK = 0x16     // 0.3: notes (Nextcloud Deck)
        const val T_WEATHER = 0x17  // 0.3: the weather
        private const val PING_EVERY_MS = 2000L
        // the host answers every ping: this much silence means the connection is gone
        private const val READ_TIMEOUT_MS = 10_000
        private const val MAX_MESSAGE = 16 shl 20
    }

    val secure get() = target.secure

    @Volatile private var running = true
    @Volatile private var socket: Socket? = null
    @Volatile private var serverFp: String? = null
    private var out: DataOutputStream? = null
    private val writeLock = Any()
    private val bg = Executors.newSingleThreadExecutor()
    private val nonce = ByteArray(16).also { SecureRandom().nextBytes(it) }.joinToString("") { "%02x".format(it) }

    /** Safe on the UI thread: closing a TLS socket writes to the network (close_notify), which
     *  Android forbids on the main thread. */
    fun stop() {
        running = false
        val s = socket ?: return
        thread(name = "close") { try { s.close() } catch (_: IOException) {} }
    }

    /** Battery level etc. Safe to call from the UI thread. */
    fun sendStats(j: JSONObject) = post(T_STATS, j)

    /** Remote buttons: "playpause", "next", "prev", "seek", "seek_by", "volume", "mute", "select",
     *  "dismiss" / "dismiss_all" for notifications, and "deck_*" for notes (value: a JSONObject).
     *  Safe to call from the UI thread. */
    fun sendControl(action: String, value: Any?) {
        val j = JSONObject().put("action", action)
        if (value != null) j.put("value", value)
        post(T_CONTROL, j)
    }

    private fun post(typ: Int, j: JSONObject) {
        val b = j.toString().toByteArray()
        try {
            if (!bg.isShutdown) bg.execute { send(typ, b) }
        } catch (_: java.util.concurrent.RejectedExecutionException) {
        }
    }

    /** Connects and runs until the connection ends. Returns true if the host talked to us. */
    fun run(): Boolean {
        var talked = false
        try {
            val plain = Socket()
            plain.tcpNoDelay = true
            plain.connect(InetSocketAddress(target.host, target.port), if (target.secure) 2000 else 1000)
            plain.soTimeout = READ_TIMEOUT_MS
            val s = if (target.secure) tls(plain) else plain
            s.soTimeout = READ_TIMEOUT_MS
            if (target.secure) serverFp?.let { hosts.updateAddr(it, target.host) }
            socket = s
            synchronized(writeLock) { out = DataOutputStream(BufferedOutputStream(s.getOutputStream())) }
            val fp = if (target.secure) serverFp else hosts.lastUsbFp
            val info = JSONObject(deviceInfo.toString()).put("nonce", nonce)
            hosts.byFp(fp)?.let { info.put("token", it.token) }
            send(T_INFO, info.toString().toByteArray())
            thread(name = "ping") { pingLoop(s) }
            readLoop(DataInputStream(BufferedInputStream(s.getInputStream(), 1 shl 16))) { talked = true }
        } catch (e: IOException) {
            // no host there, the connection dropped, or the host went silent
            if (target.secure || talked) android.util.Log.i("ScreenCasting", "${target.host}:${target.port}: ${e.message}")
        } finally {
            running = false
            try { socket?.close() } catch (_: IOException) {}
            synchronized(writeLock) { out = null }
            bg.shutdown()
        }
        return talked
    }

    private fun tls(plain: Socket): Socket {
        val tm = object : X509TrustManager {
            override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {
                val fp = Hosts.sha256Hex(chain[0].encoded)
                serverFp = fp
                val pinned = target.pinnedFp
                if (pinned != null && !fp.equals(pinned, ignoreCase = true)) {
                    throw CertificateException("certificate changed (expected $pinned)")
                }
            }
            override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) =
                throw CertificateException("not a server")
            override fun getAcceptedIssuers(): Array<X509Certificate> = arrayOf()
        }
        val ctx = SSLContext.getInstance("TLS")
        ctx.init(null, arrayOf(tm), SecureRandom())
        val s = ctx.socketFactory.createSocket(plain, target.host, target.port, true) as SSLSocket
        s.startHandshake()
        return s
    }

    private fun readLoop(inp: DataInputStream, talked: () -> Unit) {
        while (running) {
            val typ = inp.readUnsignedByte()
            val len = inp.readInt()
            if (len < 0 || len > MAX_MESSAGE) throw IOException("bad message length $len")
            val body = ByteArray(len).also { inp.readFully(it) }
            talked()
            when (typ) {
                T_PONG -> {}  // keepalive answer
                T_ART -> {
                    val idLen = body[0].toInt() and 0xff
                    if (len > 1 + idLen) {
                        listener.onArt(String(body, 1, idLen), body.copyOfRange(1 + idLen, len))
                    }
                }
                T_HELLO, T_PAIR, T_PAIRED, T_DENIED, T_REMOTE, T_NOTIFY, T_DECK, T_WEATHER -> {
                    val j = try {
                        if (len > 0) JSONObject(String(body, Charsets.UTF_8)) else JSONObject()
                    } catch (_: JSONException) {
                        continue
                    }
                    when (typ) {
                        T_HELLO -> listener.onHello(this, j)
                        T_PAIR -> listener.onPairCode(
                            Hosts.pairingCode(serverFp ?: "", deviceInfo.getString("id"), nonce), j.optString("code"))
                        T_PAIRED -> onPaired(j)
                        T_DENIED -> { listener.onDenied(); return }
                        T_REMOTE -> listener.onRemote(j)
                        T_NOTIFY -> listener.onNotifications(j)
                        T_DECK -> listener.onDeck(j)
                        T_WEATHER -> listener.onWeather(j)
                    }
                }
                else -> {}  // e.g. video from a computer that still runs the screen-mirroring version
            }
        }
    }

    private fun onPaired(j: JSONObject) {
        val fp = j.optString("fp")
        if (fp.isBlank()) return
        if (target.secure && !fp.equals(serverFp, ignoreCase = true)) return  // must be the cert we see
        hosts.put(fp, j.getString("token"), j.optString("name", "?"), j.optInt("port", 27184),
            if (target.secure) target.host else null)
        if (!target.secure) hosts.lastUsbFp = fp.lowercase()
        listener.onPaired(j.optString("name", "?"))
    }

    private fun pingLoop(s: Socket) {
        try {
            while (running && socket === s) {
                send(T_PING, ByteBuffer.allocate(8).putLong(System.nanoTime()).array())
                Thread.sleep(PING_EVERY_MS)
            }
        } catch (_: InterruptedException) {
        }
    }

    private fun send(typ: Int, payload: ByteArray) {
        synchronized(writeLock) {
            val o = out ?: return
            try {
                o.writeByte(typ)
                o.writeInt(payload.size)
                o.write(payload)
                o.flush()
            } catch (_: IOException) {
            }
        }
    }
}
