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
import java.util.concurrent.Executors
import kotlin.concurrent.thread

/** TCP link to the host: receives video, keeps the clocks in sync, sends stats. */
class Link(
    private val host: String,
    private val port: Int,
    private val deviceInfo: JSONObject,
    private val listener: Listener,
) {
    enum class State { CONNECTING, CONNECTED, DISCONNECTED }

    interface Listener {
        fun onState(state: State)
        fun onHello(info: JSONObject)
        fun onConfig(cfg: JSONObject)
        fun onVideo(frame: Frame)
    }

    class Frame(val data: ByteArray, val captureHostNs: Long, val key: Boolean, val arrivalNs: Long)

    companion object {
        // keep in sync with host/screencasting/protocol.py
        const val VERSION = 1
        const val T_HELLO = 0x01
        const val T_VIDEO = 0x02
        const val T_CONFIG = 0x03
        const val T_PING = 0x10
        const val T_PONG = 0x11
        const val T_STATS = 0x12
        const val T_INFO = 0x13
    }

    /** host clock - device clock (ns), from the sample with the lowest round trip. */
    @Volatile var offsetNs = 0L
        private set
    @Volatile var synced = false
        private set
    @Volatile var bestRttNs = 0L
        private set

    @Volatile private var running = false
    @Volatile private var socket: Socket? = null
    private var out: DataOutputStream? = null
    private val writeLock = Any()
    private val samples = ArrayDeque<LongArray>() // [rtt, offset]
    private val bg = Executors.newSingleThreadExecutor()

    fun start() {
        running = true
        thread(name = "link") { runLoop() }
    }

    fun stop() {
        running = false
        try { socket?.close() } catch (_: IOException) {}
        bg.shutdown()
    }

    fun hostToDevice(hostNs: Long) = hostNs - offsetNs

    /** Safe to call from the UI thread. */
    fun sendStats(j: JSONObject) {
        val b = j.toString().toByteArray()
        if (!bg.isShutdown) bg.execute { send(T_STATS, b) }
    }

    private fun runLoop() {
        while (running) {
            listener.onState(State.CONNECTING)
            try {
                val s = Socket()
                s.tcpNoDelay = true
                s.receiveBufferSize = 1 shl 20
                s.connect(InetSocketAddress(host, port), 2000)
                socket = s
                synchronized(writeLock) {
                    out = DataOutputStream(BufferedOutputStream(s.getOutputStream()))
                }
                synced = false
                synchronized(samples) { samples.clear() }
                send(T_INFO, deviceInfo.toString().toByteArray())
                thread(name = "ping") { pingLoop(s) }
                readLoop(DataInputStream(BufferedInputStream(s.getInputStream(), 1 shl 16)))
            } catch (_: IOException) {
                // no host yet, or the connection dropped
            } finally {
                try { socket?.close() } catch (_: IOException) {}
                socket = null
                synchronized(writeLock) { out = null }
                listener.onState(State.DISCONNECTED)
            }
            if (running) Thread.sleep(1000)
        }
    }

    private fun readLoop(inp: DataInputStream) {
        while (true) {
            val typ = inp.readUnsignedByte()
            val len = inp.readInt()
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
                else -> {
                    val b = ByteArray(len)
                    inp.readFully(b)
                    if (typ == T_HELLO || typ == T_CONFIG) {
                        val j = JSONObject(String(b, Charsets.UTF_8))
                        if (typ == T_HELLO) {
                            listener.onState(State.CONNECTED)
                            listener.onHello(j)
                        } else listener.onConfig(j)
                    }
                }
            }
        }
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
