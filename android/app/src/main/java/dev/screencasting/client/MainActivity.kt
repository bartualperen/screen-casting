package dev.screencasting.client

import android.app.Activity
import android.app.AlertDialog
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.wifi.WifiManager
import android.os.BatteryManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.atomic.AtomicReference
import kotlin.concurrent.thread

class MainActivity : Activity(), Link.Listener {
    private lateinit var dashboard: Dashboard
    private lateinit var waiting: LinearLayout
    private lateinit var waitingTitle: TextView
    private lateinit var waitingText: TextView
    private lateinit var codeText: TextView
    private lateinit var hostList: LinearLayout
    private lateinit var waitingFrame: NeonFrame
    private val ui = Handler(Looper.getMainLooper())
    private val prefs by lazy { getSharedPreferences("ui", Context.MODE_PRIVATE) }
    private lateinit var hosts: Hosts
    private lateinit var discovery: Discovery
    private lateinit var deviceInfo: JSONObject
    private var palette = Palette.DEFAULT

    @Volatile private var running = true
    @Volatile private var link: Link? = null
    private var connected = false
    private val pairRequest = AtomicReference<Discovery.Found?>(null)
    private var manualHost: String? = null
    private var wifiLock: WifiManager.WifiLock? = null
    private var batteryLevel = -1
    private var batteryCharging = false
    private var batterySent: String? = null
    private var backCallback: Any? = null  // OnBackInvokedCallback (API 33)

    companion object {
        private const val SCREEN_OFF_AFTER_MS = 3 * 60_000L
        private const val USB_PORT = 27183
    }

    private val batteryReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) = onBattery(intent)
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
        val filter = IntentFilter(Intent.ACTION_BATTERY_CHANGED)
        val sticky = if (Build.VERSION.SDK_INT >= 33) registerReceiver(batteryReceiver, filter, Context.RECEIVER_NOT_EXPORTED)
        else registerReceiver(batteryReceiver, filter)
        sticky?.let { onBattery(it) }
        discovery.start()
        thread(name = "connector") { connectorLoop() }
    }

    override fun onDestroy() {
        running = false
        ui.removeCallbacksAndMessages(null)
        try { unregisterReceiver(batteryReceiver) } catch (_: IllegalArgumentException) {}
        discovery.stop()
        link?.stop()
        wifiLock?.release()
        super.onDestroy()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) hideSystemUi()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {  // Android 12 and older; newer ones use backCallback
        if (!dashboard.onBack()) @Suppress("DEPRECATION") super.onBackPressed()
    }

    /** Android 13+: back closes the notification list or the note editor while one is open
     *  (predictive back). The keyboard may have shown the system bars: hide them again after. */
    private fun panelChanged(open: Boolean) {
        if (!open) ui.postDelayed({ hideSystemUi() }, 300)
        if (Build.VERSION.SDK_INT < 33) return
        val cb = (backCallback ?: android.window.OnBackInvokedCallback { dashboard.onBack() }.also { backCallback = it })
            as android.window.OnBackInvokedCallback
        if (open) onBackInvokedDispatcher.registerOnBackInvokedCallback(android.window.OnBackInvokedDispatcher.PRIORITY_DEFAULT, cb)
        else onBackInvokedDispatcher.unregisterOnBackInvokedCallback(cb)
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
            connected = false
            batterySent = null
            dashboard.setConnected(false)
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
        val dp = resources.displayMetrics.density
        dashboard = Dashboard(this) { action, value -> link?.sendControl(action, value) }
        dashboard.onPanelChanged = ::panelChanged

        waitingFrame = NeonFrame(dp, 22f).apply { fill = 0x80000000.toInt(); edge = 0.6f }
        waiting = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            background = waitingFrame
            val ph = (34 * dp).toInt()
            val pv = (20 * dp).toInt()
            setPadding(ph, pv, ph, pv)
        }
        waitingTitle = TextView(this).apply {
            text = getString(R.string.app_name).uppercase()
            letterSpacing = 0.3f
            textSize = 15f
            typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
            gravity = Gravity.CENTER
        }
        waiting.addView(waitingTitle)
        waitingText = TextView(this).apply {
            textSize = 14f
            gravity = Gravity.CENTER
            setPadding(0, (10 * dp).toInt(), 0, 0)
        }
        waiting.addView(waitingText)
        codeText = TextView(this).apply {
            textSize = 40f
            typeface = Typeface.MONOSPACE
            gravity = Gravity.CENTER
            setPadding(0, (12 * dp).toInt(), 0, 0)
            visibility = View.GONE
        }
        waiting.addView(codeText)
        hostList = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
        }
        waiting.addView(hostList)
        waiting.addView(TextView(this).apply {
            text = getString(R.string.version_hint, BuildConfig.VERSION_NAME)
            setTextColor(Color.argb(110, 255, 255, 255))
            textSize = 11f
            gravity = Gravity.CENTER
            setPadding(0, (14 * dp).toInt(), 0, 0)
        })
        waiting.setOnLongClickListener { showConnectionDialog(); true }
        dashboard.setWaitingView(waiting)
        dashboard.theme.listen { p -> palette = p; styleWaiting() }
        setContentView(dashboard)
        showWaiting()
    }

    private fun styleWaiting() {
        val p = palette
        waitingFrame.color = p.primary
        waitingTitle.setTextColor(p.primary)
        waitingTitle.setShadowLayer(10 * resources.displayMetrics.density, 0f, 0f, withAlpha(p.primary, 0.8f))
        waitingText.setTextColor(withAlpha(Color.WHITE, 0.7f))
        if (codeText.currentTextColor != Color.rgb(255, 90, 90)) codeText.setTextColor(mix(p.secondary, Color.WHITE, 0.55f))
        codeText.setShadowLayer(14 * resources.displayMetrics.density, 0f, 0f, withAlpha(p.secondary, 0.8f))
        for (i in 0 until hostList.childCount) styleHostButton(hostList.getChildAt(i) as TextView)
    }

    private fun styleHostButton(b: TextView) {
        val dp = resources.displayMetrics.density
        b.setTextColor(mix(palette.primary, Color.WHITE, 0.5f))
        b.background = GradientDrawable().apply {
            setStroke((1.3f * dp).toInt(), withAlpha(palette.primary, 0.6f))
            setColor(withAlpha(palette.primary, 0.08f))
            cornerRadius = 22 * dp
        }
    }

    /** Idle box: status, and the unpaired computers found on Wi-Fi (tap to pair). */
    private fun showWaiting() {
        if (connected) return
        val found = discovery.current()
        val unpaired = found.filter { hosts.byPrefix(it.fpPrefix) == null }
        val pairedHere = found.any { hosts.byPrefix(it.fpPrefix) != null }
        if (waitingText.tag == null) {  // an error message stays until the next connection
            waitingText.text = when {
                codeText.visibility == View.VISIBLE -> getString(R.string.pair_confirm)
                pairedHere -> getString(R.string.connecting_wifi)
                else -> getString(R.string.waiting_usb)
            }
        }
        hostList.removeAllViews()
        if (codeText.visibility != View.VISIBLE) {
            val dp = resources.displayMetrics.density
            for (f in unpaired) {
                hostList.addView(TextView(this).apply {
                    text = getString(R.string.pair_with, f.hostName)
                    textSize = 15f
                    setPadding((26 * dp).toInt(), (10 * dp).toInt(), (26 * dp).toInt(), (10 * dp).toInt())
                    styleHostButton(this)
                    setOnClickListener {
                        pairRequest.set(f)
                        waitingText.tag = null
                        waitingText.text = getString(R.string.pairing)
                    }
                }, LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT).apply { topMargin = (12 * dp).toInt() })
            }
        }
    }

    private fun showMessage(text: String) {
        waitingText.tag = "message"
        waitingText.text = text
    }

    /** Long press on the idle box: type the computer's address (when mDNS doesn't work on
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

    private fun acquireWifiLock() {
        if (wifiLock != null) return
        val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
        @Suppress("DEPRECATION")
        wifiLock = wm.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "screen-casting").apply { acquire() }
    }

    private fun releaseWifiLock() {
        wifiLock?.release()
        wifiLock = null
    }

    // ---- battery ---------------------------------------------------------------------------
    /** The status bar is hidden, so the dashboard shows the battery itself (and tells the computer). */
    private fun onBattery(i: Intent) {
        val level = i.getIntExtra(BatteryManager.EXTRA_LEVEL, -1)
        val scale = i.getIntExtra(BatteryManager.EXTRA_SCALE, 100)
        batteryLevel = if (level >= 0 && scale > 0) level * 100 / scale else -1
        // on power counts, even when full: the bolt says "plugged in"
        batteryCharging = i.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) != 0 ||
            i.getIntExtra(BatteryManager.EXTRA_STATUS, -1) == BatteryManager.BATTERY_STATUS_CHARGING
        dashboard.battery.set(batteryLevel, batteryCharging)
        sendBattery()
    }

    private fun sendBattery() {
        val l = link ?: return
        if (!connected || batteryLevel < 0) return
        val j = JSONObject().put("battery", batteryLevel).put("charging", batteryCharging)
        val raw = j.toString()
        if (raw == batterySent) return
        batterySent = raw
        l.sendStats(j)
    }

    private fun deviceInfo(): JSONObject {
        val id = prefs.getString("device_id", null) ?: UUID.randomUUID().toString().also {
            prefs.edit().putString("device_id", it).apply()
        }
        val name = Settings.Global.getString(contentResolver, Settings.Global.DEVICE_NAME)
        return JSONObject()
            .put("id", id)
            .put("v", Link.VERSION)
            .put("model", if (name.isNullOrBlank()) "${Build.MANUFACTURER} ${Build.MODEL}" else name)
            .put("android", Build.VERSION.RELEASE)
            .put("sdk", Build.VERSION.SDK_INT)
    }

    // ---- Link.Listener (link thread) -----------------------------------------------------
    override fun onHello(link: Link, info: JSONObject) {
        val v = info.optInt("v", 1)
        if (v != Link.VERSION) {
            // a newer computer needs a newer app; an older one still mirrors screens
            ui.post { showMessage(getString(if (v > Link.VERSION) R.string.update_app else R.string.update_computer)) }
            return
        }
        ui.post {
            connected = true
            waitingText.tag = null
            codeText.visibility = View.GONE
            keepScreenOn(true)
            dashboard.setConnected(true)
            sendBattery()
        }
    }

    override fun onPairCode(code: String, hostCode: String) {
        ui.post {
            codeText.text = "${code.take(3)} ${code.drop(3)}"
            codeText.setTextColor(if (code == hostCode) mix(palette.secondary, Color.WHITE, 0.55f) else Color.rgb(255, 90, 90))
            codeText.visibility = View.VISIBLE
            waitingText.tag = null
            showWaiting()
        }
    }

    override fun onPaired(hostName: String) {
        ui.post { codeText.visibility = View.GONE }
    }

    override fun onRemote(state: JSONObject) {
        ui.post { if (connected) dashboard.onRemote(state) }
    }

    override fun onArt(id: String, image: ByteArray) {
        val bmp = BitmapFactory.decodeByteArray(image, 0, image.size) ?: return
        ui.post { dashboard.onArt(id, bmp) }
    }

    override fun onNotifications(state: JSONObject) {
        ui.post { if (connected) dashboard.onNotifications(state) }
    }

    override fun onDeck(state: JSONObject) {
        ui.post { if (connected) dashboard.onDeck(state) }
    }

    override fun onWeather(state: JSONObject) {
        ui.post { if (connected) dashboard.onWeather(state) }
    }

    override fun onDenied() {
        ui.post {
            codeText.visibility = View.GONE
            showMessage(getString(R.string.denied))
        }
    }
}
