package dev.screencasting.client

import android.app.Activity
import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.Gravity
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import org.json.JSONObject
import kotlin.math.abs
import kotlin.random.Random

class MainActivity : Activity(), SurfaceHolder.Callback, Link.Listener {
    private lateinit var root: FrameLayout
    private lateinit var surfaceView: SurfaceView
    private lateinit var statsView: TextView
    private lateinit var waiting: LinearLayout
    private lateinit var waitingText: TextView
    private val ui = Handler(Looper.getMainLooper())
    private val prefs by lazy { getSharedPreferences("ui", Context.MODE_PRIVATE) }

    private var link: Link? = null
    @Volatile private var player: VideoPlayer? = null
    @Volatile private var surfaceReady = false
    @Volatile private var hello: JSONObject? = null
    @Volatile private var delayMs = 0
    private var host = "127.0.0.1"
    private var state = Link.State.CONNECTING
    private var wifiLock: WifiManager.WifiLock? = null

    companion object {
        private const val SCREEN_OFF_AFTER_MS = 3 * 60_000L
        private const val DRIFT_EVERY_MS = 60_000L
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (Build.VERSION.SDK_INT >= 27) {
            setShowWhenLocked(true)
            setTurnScreenOn(true)
        }
        if (Build.VERSION.SDK_INT >= 28) {
            window.attributes = window.attributes.apply {
                layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
            }
        }
        buildUi()
        hideSystemUi()

        host = intent.getStringExtra("host") ?: "127.0.0.1"
        val port = intent.getIntExtra("port", 27183)
        if (host != "127.0.0.1") acquireWifiLock()
        link = Link(host, port, deviceInfo(), this).also { it.start() }
        ui.post(statsTick)
        ui.postDelayed(drift, DRIFT_EVERY_MS)
    }

    override fun onDestroy() {
        ui.removeCallbacksAndMessages(null)
        link?.stop()
        player?.release()
        wifiLock?.release()
        super.onDestroy()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) hideSystemUi()
    }

    // ---- UI ------------------------------------------------------------------------------
    private fun buildUi() {
        root = FrameLayout(this).apply { setBackgroundColor(Color.BLACK) }
        surfaceView = SurfaceView(this).apply { visibility = View.GONE }
        root.addView(surfaceView, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT, Gravity.CENTER))

        waiting = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
        }
        waiting.addView(TextView(this).apply {
            text = getString(R.string.app_name)
            setTextColor(Color.rgb(90, 90, 90))
            textSize = 22f
            gravity = Gravity.CENTER
        })
        waitingText = TextView(this).apply {
            setTextColor(Color.rgb(70, 70, 70))
            textSize = 14f
            gravity = Gravity.CENTER
            setPadding(0, 16, 0, 0)
        }
        waiting.addView(waitingText)
        root.addView(waiting, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.CENTER))

        statsView = TextView(this).apply {
            setTextColor(Color.rgb(120, 255, 140))
            setBackgroundColor(0x99000000.toInt())
            typeface = Typeface.MONOSPACE
            textSize = 11f
            setPadding(18, 10, 18, 10)
            visibility = View.GONE  // only while streaming (static text burns into OLEDs)
        }
        root.addView(statsView, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.TOP or Gravity.START))

        surfaceView.setOnClickListener {
            val show = statsView.visibility != View.VISIBLE
            statsView.visibility = if (show) View.VISIBLE else View.GONE
            prefs.edit().putBoolean("stats", show).apply()
        }
        root.addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> hello?.let { fitSurface(it) } }
        setContentView(root)
        surfaceView.holder.addCallback(this)
        showWaiting()
    }

    private fun showWaiting() {
        waitingText.text = when (state) {
            Link.State.CONNECTED -> getString(R.string.starting)
            else -> if (host == "127.0.0.1") getString(R.string.waiting_usb)
            else getString(R.string.waiting_wifi, host)
        }
        waiting.visibility = View.VISIBLE
    }

    /** Moves the idle text a little every minute so the OLED doesn't burn in. */
    private val drift = object : Runnable {
        override fun run() {
            if (waiting.visibility == View.VISIBLE) {
                waiting.translationX = (Random.nextFloat() - 0.5f) * root.width * 0.3f
                waiting.translationY = (Random.nextFloat() - 0.5f) * root.height * 0.3f
            }
            ui.postDelayed(this, DRIFT_EVERY_MS)
        }
    }

    private val allowScreenOff = Runnable { window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON) }

    private fun keepScreenOn(on: Boolean) {
        ui.removeCallbacks(allowScreenOff)
        if (on) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else ui.postDelayed(allowScreenOff, SCREEN_OFF_AFTER_MS)
    }

    private fun hideSystemUi() {
        if (Build.VERSION.SDK_INT >= 30) {
            window.setDecorFitsSystemWindows(false)
            window.insetsController?.let {
                it.hide(WindowInsets.Type.systemBars())
                it.systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            }
        } else {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility = (View.SYSTEM_UI_FLAG_FULLSCREEN
                or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                or View.SYSTEM_UI_FLAG_LAYOUT_STABLE or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION)
        }
    }

    /** Picks the display mode whose refresh rate is a multiple of the stream's fps (60 fps judders at 90 Hz). */
    private fun pickRefreshRate(fps: Int) {
        @Suppress("DEPRECATION")
        val d = (if (Build.VERSION.SDK_INT >= 30) display else windowManager.defaultDisplay) ?: return
        val cur = d.mode
        val best = d.supportedModes
            .filter { it.physicalWidth == cur.physicalWidth && it.physicalHeight == cur.physicalHeight }
            .minByOrNull { m -> val r = m.refreshRate / fps; abs(r - Math.round(r)) * 100 + m.refreshRate / 1000 }
            ?: return
        window.attributes = window.attributes.apply { preferredDisplayModeId = best.modeId }
    }

    private fun acquireWifiLock() {
        val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
        @Suppress("DEPRECATION")
        val mode = if (Build.VERSION.SDK_INT >= 29) WifiManager.WIFI_MODE_FULL_LOW_LATENCY
        else WifiManager.WIFI_MODE_FULL_HIGH_PERF
        wifiLock = wm.createWifiLock(mode, "screen-casting").apply { acquire() }
    }

    /** Letterboxes the video inside the screen, keeping its aspect ratio. */
    private fun fitSurface(info: JSONObject) {
        val w = info.getInt("w")
        val h = info.getInt("h")
        if (root.width <= 0 || root.height <= 0) return
        val s = minOf(root.width.toFloat() / w, root.height.toFloat() / h)
        val lp = surfaceView.layoutParams as FrameLayout.LayoutParams
        val nw = (w * s).toInt()
        val nh = (h * s).toInt()
        if (lp.width != nw || lp.height != nh) {
            surfaceView.layoutParams = FrameLayout.LayoutParams(nw, nh, Gravity.CENTER)
        }
    }

    private fun deviceInfo(): JSONObject {
        val name = Settings.Global.getString(contentResolver, Settings.Global.DEVICE_NAME)
        val dm = resources.displayMetrics
        return JSONObject()
            .put("model", if (name.isNullOrBlank()) "${Build.MANUFACTURER} ${Build.MODEL}" else name)
            .put("android", Build.VERSION.RELEASE)
            .put("sdk", Build.VERSION.SDK_INT)
            .put("width", maxOf(dm.widthPixels, dm.heightPixels))
            .put("height", minOf(dm.widthPixels, dm.heightPixels))
    }

    // ---- player --------------------------------------------------------------------------
    @Synchronized
    private fun ensurePlayer() {
        val h = hello ?: return
        if (!surfaceReady || player != null) return
        val l = link ?: return
        player = VideoPlayer(surfaceView.holder.surface, h.getInt("w"), h.getInt("h"), delayMs, l)
    }

    @Synchronized
    private fun dropPlayer() {
        player?.release()
        player = null
    }

    override fun surfaceCreated(holder: SurfaceHolder) {
        surfaceReady = true
        ensurePlayer()
    }

    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {}

    override fun surfaceDestroyed(holder: SurfaceHolder) {
        surfaceReady = false
        dropPlayer()
    }

    // ---- Link.Listener (link thread) -----------------------------------------------------
    override fun onState(state: Link.State) {
        ui.post {
            this.state = state
            if (state != Link.State.CONNECTED) {
                hello = null
                dropPlayer()
                surfaceView.visibility = View.GONE
                statsView.visibility = View.GONE
                showWaiting()
                keepScreenOn(false)
            }
        }
    }

    override fun onHello(info: JSONObject) {
        if (info.optInt("v", 1) > Link.VERSION) {
            ui.post { waitingText.text = getString(R.string.update_app) }
            return
        }
        dropPlayer()
        hello = info
        delayMs = info.optInt("delay_ms", 0)
        ui.post {
            keepScreenOn(true)
            pickRefreshRate(info.optInt("fps", 60))
            fitSurface(info)
            waiting.visibility = View.GONE
            surfaceView.visibility = View.VISIBLE
            statsView.visibility = if (prefs.getBoolean("stats", false)) View.VISIBLE else View.GONE
            ensurePlayer()
        }
    }

    override fun onConfig(cfg: JSONObject) {
        if (cfg.has("delay_ms")) {
            delayMs = cfg.getInt("delay_ms")
            player?.delayMs = delayMs
        }
    }

    override fun onVideo(frame: Link.Frame) {
        player?.enqueue(frame)
    }

    private val statsTick = object : Runnable {
        override fun run() {
            val p = player
            val l = link
            if (p != null && l != null) {
                val s = p.takeStats()
                l.sendStats(s)
                if (statsView.visibility == View.VISIBLE) {
                    statsView.text = getString(R.string.stats,
                        s.getInt("fps"), s.getDouble("net"), s.getDouble("dec"),
                        s.getDouble("e2e"), s.getDouble("e2e95"), delayMs,
                        s.getInt("late"), s.getDouble("rtt"), s.getString("codec"))
                }
            }
            ui.postDelayed(this, 1000)
        }
    }
}
