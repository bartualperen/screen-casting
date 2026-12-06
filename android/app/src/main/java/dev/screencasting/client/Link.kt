package dev.screencasting.client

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
 * host certificate pinned once paired). Receives video, keeps the clocks in sync, sends stats.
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
        fun onConfig(cfg: JSONObject)
        fun onVideo(frame: Frame)
        fun onPairCode(code: String, hostCode: String)
        fun onPaired(hostName: String)
        fun onDenied()
        fun onRemote(state: JSONObject)
        fun onArt(id: String, jpeg: ByteArray)
    }

    class Frame(val data: ByteArray, val captureHostNs: Long, val key: Boolean, val arrivalNs: Long)

    companion object {
        // keep in sync with host/screencasting/protocol.py
        const val VERSION = 2
        const val T_HELLO = 0x01
        const val T_VIDEO = 0x02
        const val T_CONFIG = 0x03
        const val T_PAIR = 0x04
        const val T_PAIRED = 0x05
        const val T_DENIED = 0x06
        const val T_REMOTE = 0x07
        const val T_ART = 0x08
        const val T_PING = 0x10
        const val T_PONG = 0x11
        const val T_STATS = 0x12
        const val T_INFO = 0x13
        const val T_CONTROL = 0x14
        const val T_TOUCH = 0x15
        const val TOUCH_DOWN = 0
        const val TOUCH_MOVE = 1
        const val TOUCH_UP = 2
        const val TOUCH_CANCEL = 3
    }

    /** host clock - device clock (ns), from the sample with the lowest round trip. */
    @Volatile var offsetNs = 0L
        private set
    @Volatile var synced = false
        private set
    @Volatile var bestRttNs = 0L
        private set
    val secure get() = target.secure

    @Volatile private var running = true
    @Volatile private var socket: Socket? = null
    @Volatile private var serverFp: String? = null
    private var out: DataOutputStream? = null
    private val writeLock = Any()
    private val samples = ArrayDeque<LongArray>() // [rtt, offset]
    private val bg = Executors.newSingleThreadExecutor()
    private val nonce = ByteArray(16).also { SecureRandom().nextBytes(it) }.joinToString("") { "%02x".format(it) }

    fun hostToDevice(hostNs: Long) = hostNs - offsetNs

    fun stop() {
        running = false
        try { socket?.close() } catch (_: IOException) {}
    }

    /** Safe to call from the UI thread. */
    fun sendStats(j: JSONObject) {
        val b = j.toString().toByteArray()
        if (!bg.isShutdown) bg.execute { send(T_STATS, b) }
    }

    /** Remote buttons: action ("playpause", "next", "prev", "seek", "volume", "mute", "select"). */
    fun sendControl(action: String, value: Any?) {
        val j = JSONObject().put("action", action)
        if (value != null) j.put("value", value)
        val b = j.toString().toByteArray()
        if (!bg.isShutdown) bg.execute { send(T_CONTROL, b) }
    }

    /** Touch on the picture, x/y in 0..1. Safe to call from the UI thread. */
    fun sendTouch(action: Int, slot: Int, x: Float, y: Float) {
        val b = ByteBuffer.allocate(10).put(action.toByte()).put(slot.toByte()).putFloat(x).putFloat(y).array()
        if (!bg.isShutdown) bg.execute { send(T_TOUCH, b) }
    }

    /** Connects and runs until the connection ends. Returns true if the host talked to us. */
    fun run(): Boolean {
        var talked = false
        try {
            val plain = Socket()
            plain.tcpNoDelay = true
            plain.receiveBufferSize = 1 shl 20
            plain.connect(InetSocketAddress(target.host, target.port), if (target.secure) 2000 else 1000)
            val s = if (target.secure) tls(plain) else plain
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
            // no host there, or the connection dropped
            if (target.secure) android.util.Log.i("ScreenCasting", "${target.host}:${target.port}: ${e.message}")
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
            talked()
            when (typ) {
                T_VIDEO -> {
                    val flags = inp.readUnsignedByte()
                    val cap = inp.readLong()
                    val data = ByteArray(len - 9)
                    inp.readFully(data)
                    listener.onVideo(Frame(data, cap, flags and 1 != 0, System.nanoTime()))
                }
                T_PONG -> {
                    val t0 = inp.readLong()
                    val t1 = inp.readLong()
                    val t2 = inp.readLong()
                    onPong(t0, t1, t2, System.nanoTime())
                }
                T_ART -> {
                    val idLen = inp.readUnsignedByte()
                    val id = ByteArray(idLen).also { inp.readFully(it) }
                    val jpeg = ByteArray(len - 1 - idLen).also { inp.readFully(it) }
                    listener.onArt(String(id), jpeg)
                }
                else -> {
                    val b = ByteArray(len)
                    inp.readFully(b)
                    val j = if (len > 0) JSONObject(String(b, Charsets.UTF_8)) else JSONObject()
                    when (typ) {
                        T_HELLO -> listener.onHello(this, j)
                        T_CONFIG -> listener.onConfig(j)
                        T_PAIR -> listener.onPairCode(
                            Hosts.pairingCode(serverFp ?: "", deviceInfo.getString("id"), nonce), j.optString("code"))
                        T_PAIRED -> onPaired(j)
                        T_DENIED -> { listener.onDenied(); return }
                        T_REMOTE -> listener.onRemote(j)
                    }
                }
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
        var n = 0
        try {
            while (running && socket === s) {
                send(T_PING, ByteBuffer.allocate(8).putLong(System.nanoTime()).array())
                n++
                Thread.sleep(if (n < 30) 100 else 1000)
            }
        } catch (_: InterruptedException) {
        }
    }

    private fun onPong(t0: Long, t1: Long, t2: Long, t3: Long) {
        val rtt = (t3 - t0) - (t2 - t1)
        val off = ((t1 - t0) + (t2 - t3)) / 2
        synchronized(samples) {
            samples.addLast(longArrayOf(rtt, off))
            while (samples.size > 20) samples.removeFirst()
            val best = samples.minBy { it[0] }
            bestRttNs = best[0]
            offsetNs = best[1]
        }
        synced = true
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
