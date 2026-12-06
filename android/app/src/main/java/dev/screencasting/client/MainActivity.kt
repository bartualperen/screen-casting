package dev.screencasting.client

import android.app.Activity
import android.app.AlertDialog
import android.text.InputType
import android.widget.EditText
import android.content.Context
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.media.MediaCodecList
import android.media.MediaFormat
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.Gravity
import android.view.MotionEvent
import android.view.ViewConfiguration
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
import java.util.UUID
import java.util.concurrent.atomic.AtomicReference
import kotlin.concurrent.thread
import kotlin.math.abs
import kotlin.random.Random

class MainActivity : Activity(), SurfaceHolder.Callback, Link.Listener {
    private lateinit var root: FrameLayout
    private lateinit var surfaceView: SurfaceView
    private lateinit var statsView: TextView
    private lateinit var waiting: LinearLayout
    private lateinit var waitingText: TextView
    private lateinit var codeText: TextView
    private lateinit var hostList: LinearLayout
    private lateinit var remote: RemotePanel
    private lateinit var menuButton: TextView
    private val ui = Handler(Looper.getMainLooper())
    private val prefs by lazy { getSharedPreferences("ui", Context.MODE_PRIVATE) }
    private lateinit var hosts: Hosts
    private lateinit var discovery: Discovery
    private lateinit var deviceInfo: JSONObject

    @Volatile private var running = true
    @Volatile private var link: Link? = null
    @Volatile private var player: VideoPlayer? = null
    @Volatile private var surfaceReady = false
    @Volatile private var hello: JSONObject? = null
    @Volatile private var delayMs = 0
    private val pairRequest = AtomicReference<Discovery.Found?>(null)
    private var manualHost: String? = null
    @Volatile private var touchEnabled = false
    private var screenEmpty = false
    private var overlayShown = false
    private var remotePage = false       // the full-screen remote page instead of the picture
    private var edgeGesture = false      // a touch that started at a screen edge (page swipe)
    private lateinit var pageDots: TextView
    private var wifiLock: WifiManager.WifiLock? = null

    companion object {
        private const val SCREEN_OFF_AFTER_MS = 3 * 60_000L
        private const val DRIFT_EVERY_MS = 60_000L
        private const val USB_PORT = 27183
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
        hosts = Hosts(this)
        deviceInfo = deviceInfo()
        manualHost = intent.getStringExtra("host") ?: prefs.getString("manual_host", null)
        discovery = Discovery(this) { ui.post { showWaiting() } }
        buildUi()
        hideSystemUi()
        discovery.start()
        thread(name = "connector") { connectorLoop() }
        ui.post(statsTick)
        ui.postDelayed(drift, DRIFT_EVERY_MS)
    }

    override fun onDestroy() {
        running = false
        ui.removeCallbacksAndMessages(null)
        discovery.stop()
        link?.stop()
        player?.release()
        wifiLock?.release()
        super.onDestroy()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) hideSystemUi()
    }

    // ---- connecting ----------------------------------------------------------------------
    /** USB first (cheap to try: fails at once without `adb reverse`), then a paired computer
     *  found on Wi-Fi, then a computer the user picked for pairing. */
    private fun connectorLoop() {
        var idle = 0
        while (running) {
            if (session(Link.Target("127.0.0.1", USB_PORT, secure = false))) { idle = 0; continue }
            val req = pairRequest.getAndSet(null)
            val paired = discovery.current().firstNotNullOfOrNull { f -> hosts.byPrefix(f.fpPrefix)?.let { f to it } }
            // mDNS can stay silent after the computer restarts: also try where paired computers last answered
            val remembered = if (idle % 3 == 2) hosts.all().filter { it.lastAddr != null } else emptyList()
            val talked = when {
                req != null -> session(Link.Target(req.host, req.port, secure = true))
                paired != null -> session(Link.Target(paired.first.host, paired.first.port, true, paired.second.fp))
                manualHost != null -> session(Link.Target(manualHost!!, 27184, true,
                    hosts.all().firstOrNull { it.lastAddr == manualHost }?.fp))
                remembered.isNotEmpty() -> remembered.any { session(Link.Target(it.lastAddr!!, it.port, true, it.fp)) }
                else -> { Thread.sleep(1000); false }
            }
            idle = if (talked) 0 else idle + 1
            if (idle > 0 && idle % 30 == 0) {  // restart discovery now and then; NSD results go stale
                discovery.stop()
                discovery.start()
            }
        }
    }

    private fun session(t: Link.Target): Boolean {
        if (t.secure) ui.post { acquireWifiLock() }
        val l = Link(t, deviceInfo, hosts, this)
        link = l
        val talked = l.run()
        link = null
        ui.post {
            hello = null
            touchEnabled = false
            screenEmpty = false
            overlayShown = false
            remotePage = false
            updateViews()
            dropPlayer()
            surfaceView.visibility = View.GONE
            statsView.visibility = View.GONE
            codeText.visibility = View.GONE
            showWaiting()
            keepScreenOn(false)
            releaseWifiLock()
        }
        if (talked) Thread.sleep(300) else if (t.secure) Thread.sleep(1000)
        return talked
    }

    // ---- UI ------------------------------------------------------------------------------
    private fun buildUi() {
        root = SwipeLayout(this).apply { setBackgroundColor(Color.BLACK) }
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
            setTextColor(Color.rgb(80, 80, 80))
            textSize = 14f
            gravity = Gravity.CENTER
            setPadding(0, 16, 0, 0)
        }
        waiting.addView(waitingText)
        codeText = TextView(this).apply {
            setTextColor(Color.rgb(200, 200, 200))
            textSize = 40f
            typeface = Typeface.MONOSPACE
            gravity = Gravity.CENTER
            setPadding(0, 24, 0, 0)
            visibility = View.GONE
        }
        waiting.addView(codeText)
        hostList = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(0, 24, 0, 0)
        }
        waiting.addView(hostList)
        waiting.addView(TextView(this).apply {
            text = getString(R.string.version_hint, BuildConfig.VERSION_NAME)
            setTextColor(Color.rgb(60, 60, 60))
            textSize = 11f
            gravity = Gravity.CENTER
            setPadding(0, 32, 0, 0)
        })
        waiting.setOnLongClickListener { showConnectionDialog(); true }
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

        remote = RemotePanel(this) { action, value ->
            link?.sendControl(action, value)
            scheduleOverlayHide()
        }.apply { visibility = View.GONE }
        root.addView(remote, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))
        remote.statsButton.setOnClickListener {
            val show = statsView.visibility != View.VISIBLE
            statsView.visibility = if (show) View.VISIBLE else View.GONE
            prefs.edit().putBoolean("stats", show).apply()
        }
        menuButton = TextView(this).apply {
            text = "⋯"
            textSize = 26f
            setTextColor(Color.WHITE)
            alpha = 0.35f
            setPadding(36, 8, 36, 8)
            visibility = View.GONE
            setOnClickListener { toggleOverlay() }
        }
        root.addView(menuButton, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.TOP or Gravity.END))
        pageDots = TextView(this).apply {
            setTextColor(Color.WHITE)
            textSize = 14f
            alpha = 0f
            setPadding(0, 0, 0, 24)
        }
        root.addView(pageDots, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.WRAP_CONTENT,
            Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL))
        statsView.bringToFront()
        surfaceView.setOnTouchListener { v, e -> onVideoTouch(v, e) }
        root.addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> hello?.let { fitSurface(it) } }
        setContentView(root)
        surfaceView.holder.addCallback(this)
        showWaiting()
    }

    /** Touch input: fingers on the picture become touches on the computer's monitor.
     *  Without it (or when the computer didn't allow it) a tap shows the controls. */
    private fun onVideoTouch(v: View, e: MotionEvent): Boolean {
        val l = link
        if (e.actionMasked == MotionEvent.ACTION_DOWN) {
            // a touch starting at the left/right edge belongs to page swiping, not to the computer
            edgeGesture = touchEnabled && atEdge(e.rawX)
        }
        if (edgeGesture) {
            if (e.actionMasked == MotionEvent.ACTION_UP || e.actionMasked == MotionEvent.ACTION_CANCEL) edgeGesture = false
            return true
        }
        if (!touchEnabled || l == null) {
            if (e.actionMasked == MotionEvent.ACTION_UP) toggleOverlay()
            return true
        }
        val w = v.width.toFloat().coerceAtLeast(1f)
        val h = v.height.toFloat().coerceAtLeast(1f)
        fun send(action: Int, i: Int) = l.sendTouch(action, e.getPointerId(i) and 0xff, e.getX(i) / w, e.getY(i) / h)
        when (e.actionMasked) {
            MotionEvent.ACTION_DOWN, MotionEvent.ACTION_POINTER_DOWN -> send(Link.TOUCH_DOWN, e.actionIndex)
            MotionEvent.ACTION_MOVE -> for (i in 0 until e.pointerCount) send(Link.TOUCH_MOVE, i)
            MotionEvent.ACTION_UP, MotionEvent.ACTION_POINTER_UP -> send(Link.TOUCH_UP, e.actionIndex)
            MotionEvent.ACTION_CANCEL -> for (i in 0 until e.pointerCount) send(Link.TOUCH_CANCEL, i)
        }
        return true
    }

    private val hideOverlay = Runnable { overlayShown = false; updateViews() }

    private fun scheduleOverlayHide() {
        ui.removeCallbacks(hideOverlay)
        if (overlayShown) ui.postDelayed(hideOverlay, 6000)
    }

    private fun toggleOverlay() {
        overlayShown = !overlayShown
        updateViews()
        scheduleOverlayHide()
    }

    private val edgePx get() = 28 * resources.displayMetrics.density

    private fun atEdge(x: Float) = x < edgePx || x > root.width - edgePx

    /** Where a horizontal swipe may switch pages. */
    private fun canSwipeFrom(x: Float, y: Float): Boolean {
        if (hello == null) return false
        if (remote.visibility == View.VISIBLE && remote.isOnSlider(x, y)) return false
        if (remotePage || !touchEnabled) return true
        return atEdge(x)  // the picture with touch input: fingers go to the computer
    }

    private fun swipePage() {
        remotePage = !remotePage
        overlayShown = false
        updateViews()
        val dots = if (remotePage) "●  ○" else "○  ●"
        pageDots.text = dots
        pageDots.bringToFront()
        pageDots.animate().cancel()
        pageDots.alpha = 0.8f
        pageDots.animate().alpha(0f).setStartDelay(1200).setDuration(600).start()
    }

    /** Two pages: the remote (also what you get when nothing is on the monitor) and the picture,
     *  with the controls as a bar over the picture on demand. */
    private fun updateViews() {
        if (hello == null) {
            remote.visibility = View.GONE
            menuButton.visibility = View.GONE
            return
        }
        when {
            remotePage -> {
                remote.overlay = false
                remote.visibility = View.VISIBLE
                menuButton.visibility = View.GONE
            }
            overlayShown -> {
                remote.overlay = true
                remote.visibility = View.VISIBLE
                menuButton.visibility = View.GONE
            }
            else -> {
                remote.visibility = View.GONE
                menuButton.visibility = if (touchEnabled) View.VISIBLE else View.GONE
            }
        }
        statsView.bringToFront()
    }

    /** Idle screen: status, and the unpaired computers found on Wi-Fi (tap to pair). */
    private fun showWaiting() {
        if (hello != null) return
        val found = discovery.current()
        val unpaired = found.filter { hosts.byPrefix(it.fpPrefix) == null }
        val pairedHere = found.any { hosts.byPrefix(it.fpPrefix) != null }
        waitingText.text = when {
            codeText.visibility == View.VISIBLE -> getString(R.string.pair_confirm)
            pairedHere -> getString(R.string.connecting_wifi)
            else -> getString(R.string.waiting_usb)
        }
        hostList.removeAllViews()
        if (codeText.visibility != View.VISIBLE) {
            for (f in unpaired) {
                hostList.addView(TextView(this).apply {
                    text = getString(R.string.pair_with, f.hostName)
                    setTextColor(Color.rgb(170, 170, 170))
                    textSize = 16f
                    setPadding(40, 20, 40, 20)
                    background = GradientDrawable().apply {
                        setStroke(2, Color.rgb(70, 70, 70)); cornerRadius = 16f
                    }
                    setOnClickListener {
                        pairRequest.set(f)
                        waitingText.text = getString(R.string.pairing)
                    }
                }, LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT).apply { topMargin = 12 })
            }
        }
        waiting.visibility = View.VISIBLE
    }

    /** Long press on the idle screen: type the computer's address (when mDNS doesn't work on
     *  the network) or forget all paired computers. */
    private fun showConnectionDialog() {
        val input = EditText(this).apply {
            hint = "192.168.1.20"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            setText(manualHost ?: "")
        }
        AlertDialog.Builder(this)
            .setTitle(R.string.address_title)
            .setMessage(R.string.address_message)
            .setView(input)
            .setPositiveButton(android.R.string.ok) { _, _ ->
                val v = input.text.toString().trim().ifBlank { null }
                manualHost = v
                prefs.edit().putString("manual_host", v).apply()
            }
            .setNeutralButton(R.string.forget_computers) { _, _ ->
                hosts.forgetAll()
                manualHost = null
                prefs.edit().remove("manual_host").apply()
                showWaiting()
            }
            .setNegativeButton(android.R.string.cancel, null)
            .show()
    }

    /** Moves the idle text a little every minute so the OLED doesn't burn in. */
    private val drift = object : Runnable {
        override fun run() {
            if (waiting.visibility == View.VISIBLE && codeText.visibility != View.VISIBLE) {
                waiting.translationX = (Random.nextFloat() - 0.5f) * root.width * 0.25f
                waiting.translationY = (Random.nextFloat() - 0.5f) * root.height * 0.2f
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
        if (wifiLock != null) return
        val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
        @Suppress("DEPRECATION")
        val mode = if (Build.VERSION.SDK_INT >= 29) WifiManager.WIFI_MODE_FULL_LOW_LATENCY
        else WifiManager.WIFI_MODE_FULL_HIGH_PERF
        wifiLock = wm.createWifiLock(mode, "screen-casting").apply { acquire() }
    }

    private fun releaseWifiLock() {
        wifiLock?.release()
        wifiLock = null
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
        val id = prefs.getString("device_id", null) ?: UUID.randomUUID().toString().also {
            prefs.edit().putString("device_id", it).apply()
        }
        val name = Settings.Global.getString(contentResolver, Settings.Global.DEVICE_NAME)
        val dm = resources.displayMetrics
        // the whole panel (we draw under the camera cutout too), not just the app area
        val (pw, ph) = if (Build.VERSION.SDK_INT >= 30) {
            windowManager.maximumWindowMetrics.bounds.let { it.width() to it.height() }
        } else {
            val m = android.util.DisplayMetrics()
            @Suppress("DEPRECATION")
            windowManager.defaultDisplay.getRealMetrics(m)
            m.widthPixels to m.heightPixels
        }
        val w = maxOf(pw, ph)
        val h = minOf(pw, ph)
        val (sw, sh) = streamSize(w, h)
        return JSONObject()
            .put("id", id)
            .put("v", Link.VERSION)
            .put("model", if (name.isNullOrBlank()) "${Build.MANUFACTURER} ${Build.MODEL}" else name)
            .put("android", Build.VERSION.RELEASE)
            .put("sdk", Build.VERSION.SDK_INT)
            .put("width", w)
            .put("height", h)
            .put("xdpi", if (dm.widthPixels >= dm.heightPixels) dm.xdpi else dm.ydpi)
            .put("stream_w", sw)
            .put("stream_h", sh)
    }

    /** Largest size with the screen's aspect ratio (up to 1920x1200) that the H.264 decoder
     *  can play at 60 fps. Measured rates win over the declared ones: e.g. a Snapdragon 680
     *  declares 1080p30 but measures 180 fps at 1080p. */
    private fun streamSize(w: Int, h: Int): Pair<Int, Int> {
        val caps = MediaCodecList(MediaCodecList.REGULAR_CODECS).codecInfos
            .filter { !it.isEncoder && it.supportedTypes.any { t -> t.equals(MediaFormat.MIMETYPE_VIDEO_AVC, true) } }
            .map { it.getCapabilitiesForType(MediaFormat.MIMETYPE_VIDEO_AVC).videoCapabilities }
        fun ok(c: android.media.MediaCodecInfo.VideoCapabilities, sw: Int, sh: Int): Boolean {
            if (!c.isSizeSupported(sw, sh)) return false
            val measured = try { c.getAchievableFrameRatesFor(sw, sh) } catch (_: IllegalArgumentException) { null }
            return (measured != null && measured.upper >= 60.0) || c.areSizeAndRateSupported(sw, sh, 60.0)
        }
        var s = minOf(1f, 1920f / w, 1200f / h)
        while (s > 0.3f) {
            val sw = (w * s).toInt() / 8 * 8
            val sh = (h * s).toInt() / 8 * 8
            if (caps.any { ok(it, sw, sh) }) return sw to sh
            s -= 0.05f
        }
        return 1280 to 720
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
    override fun onHello(link: Link, info: JSONObject) {
        if (info.optInt("v", 1) > Link.VERSION) {
            ui.post { waitingText.text = getString(R.string.update_app) }
            return
        }
        dropPlayer()
        hello = info
        touchEnabled = info.optBoolean("touch", false)
        delayMs = info.optInt("delay_ms", 0)
        ui.post {
            keepScreenOn(true)
            pickRefreshRate(info.optInt("fps", 60))
            fitSurface(info)
            waiting.visibility = View.GONE
            codeText.visibility = View.GONE
            surfaceView.visibility = View.VISIBLE
            statsView.visibility = if (prefs.getBoolean("stats", false)) View.VISIBLE else View.GONE
            updateViews()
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

    override fun onPairCode(code: String, hostCode: String) {
        ui.post {
            codeText.text = "${code.take(3)} ${code.drop(3)}"
            codeText.setTextColor(if (code == hostCode) Color.rgb(200, 200, 200) else Color.rgb(255, 90, 90))
            codeText.visibility = View.VISIBLE
            waiting.translationX = 0f
            waiting.translationY = 0f
            showWaiting()
        }
    }

    override fun onPaired(hostName: String) {
        ui.post { codeText.visibility = View.GONE }
    }

    override fun onRemote(state: JSONObject) {
        ui.post {
            remote.update(state)
            val empty = state.optBoolean("screen_empty", false)
            if (empty != screenEmpty) {
                // something appeared on / left the monitor: show the matching page
                screenEmpty = empty
                remotePage = empty
                overlayShown = false
                updateViews()
            }
        }
    }

    override fun onArt(id: String, jpeg: ByteArray) {
        val bmp = BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size) ?: return
        ui.post { remote.setArt(id, bmp) }
    }

    override fun onDenied() {
        ui.post {
            codeText.visibility = View.GONE
            waitingText.text = getString(R.string.denied)
        }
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
                        s.getInt("late"), s.getDouble("rtt"), s.getString("codec")) +
                        if (l.secure) " · Wi-Fi" else " · USB"
                }
            }
            ui.postDelayed(this, 1000)
        }
    }

    /** Root view: turns horizontal swipes into page switches, leaving taps and vertical drags
     *  (and sliders) to the children. */
    private inner class SwipeLayout(ctx: Context) : FrameLayout(ctx) {
        private val slop = ViewConfiguration.get(ctx).scaledTouchSlop
        private var downX = 0f
        private var downY = 0f
        private var tracking = false
        private var swiping = false

        override fun onInterceptTouchEvent(e: MotionEvent): Boolean {
            when (e.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downX = e.x
                    downY = e.y
                    swiping = false
                    tracking = canSwipeFrom(e.x, e.y)
                }
                MotionEvent.ACTION_POINTER_DOWN -> tracking = false
                MotionEvent.ACTION_MOVE -> if (tracking && !swiping) {
                    val dx = e.x - downX
                    val dy = e.y - downY
                    if (abs(dx) > slop * 3 && abs(dx) > abs(dy) * 1.5f) {
                        swiping = true
                        return true
                    }
                }
            }
            return false
        }

        override fun onTouchEvent(e: MotionEvent): Boolean {
            if (!swiping) return super.onTouchEvent(e)
            when (e.actionMasked) {
                MotionEvent.ACTION_UP -> {
                    if (abs(e.x - downX) > 60 * resources.displayMetrics.density) swipePage()
                    swiping = false
                }
                MotionEvent.ACTION_CANCEL -> swiping = false
            }
            return true
        }

        override fun onLayout(changed: Boolean, l: Int, t: Int, r: Int, b: Int) {
            super.onLayout(changed, l, t, r, b)
            if (android.os.Build.VERSION.SDK_INT >= 29) {
                // keep the system back gesture off the middle of the edges we use for swiping
                val e = edgePx.toInt()
                val half = (100 * resources.displayMetrics.density).toInt()
                val cy = (b - t) / 2
                systemGestureExclusionRects = listOf(
                    android.graphics.Rect(0, cy - half, e, cy + half),
                    android.graphics.Rect(r - l - e, cy - half, r - l, cy + half))
            }
        }
    }
}
