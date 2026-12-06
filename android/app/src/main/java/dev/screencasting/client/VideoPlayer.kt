package dev.screencasting.client

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.Process
import android.util.Log
import android.view.Surface
import org.json.JSONObject
import java.nio.ByteBuffer
import java.util.concurrent.LinkedBlockingDeque
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.locks.LockSupport
import kotlin.concurrent.thread

/**
 * H.264 decoder with fixed-latency presentation.
 *
 * Each frame is shown exactly [delayMs] after the host captured it. Compressed frames wait
 * in a queue and are fed to the decoder [feedMarginNs] before their presentation time; the
 * decoded frame is then scheduled for that vsync with releaseOutputBuffer(index, time).
 * delayMs = 0 means "as soon as possible".
 */
class VideoPlayer(
    private val surface: Surface,
    private val width: Int,
    private val height: Int,
    @Volatile var delayMs: Int,
    private val link: Link,
) {
    private val tag = "ScreenCasting"
    private val frames = LinkedBlockingDeque<Link.Frame>()
    private val freeInputs = LinkedBlockingQueue<Int>()
    private var codec: MediaCodec? = null
    @Volatile var codecName = "-"
        private set
    @Volatile private var running = true
    private val cbThread = HandlerThread("codec-cb", Process.THREAD_PRIORITY_URGENT_DISPLAY).apply { start() }
    private val cbHandler = Handler(cbThread.looper)
    private val fedAt = HashMap<Long, Long>()
    private val lifecycle = Any()  // configure() vs release(): only one codec may own the surface
    @Volatile private var feedMarginNs = 25_000_000L

    // stats for the current 1 s window
    private val st = Any()
    private var rendered = 0
    private var late = 0
    private val netMs = ArrayList<Double>()
    private val decMs = ArrayList<Double>()
    private val e2eMs = ArrayList<Double>()

    private val feeder = thread(name = "feeder") {
        try { Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_DISPLAY) } catch (_: Exception) {}
        try {
            feedLoop()
        } catch (_: InterruptedException) {
            // release() was called
        }
    }

    fun enqueue(f: Link.Frame) {
        if (frames.size > 90) frames.clear() // ~1.5 s backlog: drop it, wait for the next keyframe
        frames.addLast(f)
        if (link.synced) {
            synchronized(st) { netMs.add((f.arrivalNs - link.hostToDevice(f.captureHostNs)) / 1e6) }
        }
    }

    private fun feedLoop() {
        var needKey = true
        while (running) {
            val f = frames.pollFirst(100, TimeUnit.MILLISECONDS) ?: continue
            if (needKey && !f.key) continue
            if (codec == null && !configureSafely(f)) continue
            needKey = false
            val d = delayMs
            if (d > 0 && link.synced) {
                val feedAt = link.hostToDevice(f.captureHostNs) + d * 1_000_000L - feedMarginNs
                var wait = feedAt - System.nanoTime()
                while (running && wait > 0) {
                    LockSupport.parkNanos(minOf(wait, 2_000_000L))
                    wait = feedAt - System.nanoTime()
                }
            }
            val idx = freeInputs.poll(200, TimeUnit.MILLISECONDS)
            if (idx == null) {
                Log.w(tag, "no input buffer, dropping until next keyframe")
                needKey = true
                continue
            }
            val c = codec ?: continue
            try {
                val buf = c.getInputBuffer(idx)!!
                buf.clear()
                buf.put(f.data)
                val ptsUs = f.captureHostNs / 1000
                synchronized(fedAt) { fedAt[ptsUs] = System.nanoTime() }
                c.queueInputBuffer(idx, 0, f.data.size, ptsUs, 0)
            } catch (e: IllegalStateException) {
                Log.e(tag, "queueInputBuffer", e)
            }
        }
    }

    private fun configureSafely(first: Link.Frame): Boolean = synchronized(lifecycle) {
        if (!running) return false
        try {
            configure(first)
        } catch (e: Exception) {  // e.g. the surface is still held by a previous decoder
            Log.e(tag, "decoder setup failed, retrying on the next keyframe", e)
            codec?.let { try { it.release() } catch (_: Exception) {} }
            codec = null
            false
        }
    }

    private fun configure(first: Link.Frame): Boolean {
        val nals = splitNals(first.data)
        val sps = nals.firstOrNull { (it[4].toInt() and 0x1f) == 7 }
        val pps = nals.firstOrNull { (it[4].toInt() and 0x1f) == 8 }
        if (sps == null || pps == null) {
            Log.w(tag, "keyframe without SPS/PPS")
            return false
        }
        val mime = MediaFormat.MIMETYPE_VIDEO_AVC
        val fmt = MediaFormat.createVideoFormat(mime, width, height)
        fmt.setByteBuffer("csd-0", ByteBuffer.wrap(sps))
        fmt.setByteBuffer("csd-1", ByteBuffer.wrap(pps))
        fmt.setInteger(MediaFormat.KEY_PRIORITY, 0)
        // Qualcomm low-latency switches (ignored by other decoders)
        fmt.setInteger("vendor.qti-ext-dec-picture-order.enable", 1)
        fmt.setInteger("vendor.qti-ext-dec-low-latency.enable", 1)
        val c = MediaCodec.createDecoderByType(mime)
        if (Build.VERSION.SDK_INT >= 30) {
            val caps = c.codecInfo.getCapabilitiesForType(mime)
            if (caps.isFeatureSupported(MediaCodecInfo.CodecCapabilities.FEATURE_LowLatency)) {
                fmt.setInteger(MediaFormat.KEY_LOW_LATENCY, 1)
            }
        }
        c.setCallback(object : MediaCodec.Callback() {
            override fun onInputBufferAvailable(mc: MediaCodec, index: Int) {
                freeInputs.offer(index)
            }

            override fun onOutputBufferAvailable(mc: MediaCodec, index: Int, info: MediaCodec.BufferInfo) {
                onOutput(mc, index, info)
            }

            override fun onError(mc: MediaCodec, e: MediaCodec.CodecException) {
                Log.e(tag, "codec error", e)
            }

            override fun onOutputFormatChanged(mc: MediaCodec, format: MediaFormat) {
                Log.i(tag, "output format: $format")
            }
        }, cbHandler)
        c.configure(fmt, surface, null, 0)
        c.setVideoScalingMode(MediaCodec.VIDEO_SCALING_MODE_SCALE_TO_FIT)
        c.setOnFrameRenderedListener({ _, ptsUs, renderNs ->
            if (link.synced) {
                val cap = link.hostToDevice(ptsUs * 1000)
                synchronized(st) { e2eMs.add((renderNs - cap) / 1e6) }
            }
        }, cbHandler)
        c.start()
        codec = c
        codecName = c.name
        Log.i(tag, "decoder: ${c.name} ${width}x$height")
        return true
    }

    private fun onOutput(mc: MediaCodec, index: Int, info: MediaCodec.BufferInfo) {
        val now = System.nanoTime()
        val pts = info.presentationTimeUs
        val fed = synchronized(fedAt) { fedAt.remove(pts) }
        if (fed != null) {
            val dec = now - fed
            synchronized(st) { decMs.add(dec / 1e6) }
            // adapt the feed margin to the decode time (+ one vsync of headroom)
            feedMarginNs = (feedMarginNs * 0.95 + (dec + 12_000_000L) * 0.05).toLong()
                .coerceIn(8_000_000L, 60_000_000L)
        }
        val d = delayMs
        try {
            if (d <= 0 || !link.synced) {
                mc.releaseOutputBuffer(index, true)
            } else {
                val target = link.hostToDevice(pts * 1000) + d * 1_000_000L
                if (target < now - 4_000_000L) synchronized(st) { late++ }
                mc.releaseOutputBuffer(index, target.coerceIn(now, now + 900_000_000L))
            }
            synchronized(st) { rendered++ }
        } catch (e: IllegalStateException) {
            Log.e(tag, "releaseOutputBuffer", e)
        }
    }

    /** Returns the stats of the last ~1 s and resets them. */
    fun takeStats(): JSONObject = synchronized(st) {
        fun avg(l: List<Double>) = if (l.isEmpty()) 0.0 else l.average()
        fun p95(l: List<Double>) = if (l.isEmpty()) 0.0 else l.sorted()[(l.size * 0.95).toInt().coerceAtMost(l.size - 1)]
        val j = JSONObject()
            .put("fps", rendered)
            .put("net", r1(avg(netMs)))
            .put("dec", r1(avg(decMs)))
            .put("e2e", r1(avg(e2eMs)))
            .put("e2e95", r1(p95(e2eMs)))
            .put("late", late)
            .put("rtt", r1(link.bestRttNs / 1e6))
            .put("q", frames.size)
            .put("margin", r1(feedMarginNs / 1e6))
            .put("codec", codecName)
        rendered = 0; late = 0
        netMs.clear(); decMs.clear(); e2eMs.clear()
        j
    }

    private fun r1(v: Double) = Math.round(v * 10) / 10.0

    fun release() {
        running = false
        feeder.interrupt()
        synchronized(lifecycle) {
            try {
                codec?.stop()
                codec?.release()
            } catch (_: Exception) {
            }
            codec = null
        }
        cbThread.quitSafely()
    }

    companion object {
        /** Splits an Annex-B access unit into NAL units, each prefixed with 00 00 00 01. */
        fun splitNals(d: ByteArray): List<ByteArray> {
            val starts = ArrayList<Int>() // index of each NAL header byte
            var i = 0
            while (i + 3 <= d.size) {
                if (d[i].toInt() == 0 && d[i + 1].toInt() == 0 && d[i + 2].toInt() == 1) {
                    starts.add(i + 3); i += 3
                } else i++
            }
            val out = ArrayList<ByteArray>()
            for (k in starts.indices) {
                val s = starts[k]
                var e = if (k + 1 < starts.size) starts[k + 1] - 3 else d.size
                while (e > s && d[e - 1].toInt() == 0) e-- // leading zero of a 4-byte start code
                val nal = ByteArray(4 + e - s)
                nal[3] = 1
                System.arraycopy(d, s, nal, 4, e - s)
                out.add(nal)
            }
            return out
        }
    }
}
