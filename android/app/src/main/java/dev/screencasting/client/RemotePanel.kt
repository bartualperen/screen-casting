package dev.screencasting.client

import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.Rect
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.text.TextUtils
import android.text.format.DateFormat
import android.view.Gravity
import android.view.View
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.SeekBar
import android.widget.TextView
import org.json.JSONObject
import java.util.Date
import java.util.Locale
import kotlin.math.roundToInt
import kotlin.random.Random

/**
 * Now playing on the computer + its volume, with the date and time. Used full screen (its own
 * page, swiped to from the picture), and as a translucent bar over the video.
 */
class RemotePanel(context: Context, private val onControl: (String, Any?) -> Unit) : FrameLayout(context) {
    private val ui = Handler(Looper.getMainLooper())
    private val dp = context.resources.displayMetrics.density
    private val column = LinearLayout(context)
    private val clockBox = LinearLayout(context)
    private val clock = text(64f, Color.WHITE)
    private val date = text(18f, Color.rgb(160, 160, 160))
    private val box = LinearLayout(context)
    private val art = ImageView(context)
    private val playerName = text(13f, Color.rgb(140, 140, 140))
    private val title = text(22f, Color.WHITE).apply { maxLines = 2; ellipsize = TextUtils.TruncateAt.END }
    private val artist = text(15f, Color.rgb(180, 180, 180)).apply { maxLines = 1; ellipsize = TextUtils.TruncateAt.END }
    private val elapsed = text(12f, Color.rgb(150, 150, 150))
    private val total = text(12f, Color.rgb(150, 150, 150))
    private val seek = SeekBar(context)
    // vector icons: emoji glyphs look different on every phone
    private val prev = icon(R.drawable.ic_prev, 36)
    private val rewind = icon(R.drawable.ic_rewind, 36)
    private val play = icon(R.drawable.ic_play, 52)
    private val forward = icon(R.drawable.ic_forward, 36)
    private val next = icon(R.drawable.ic_next, 36)
    private val mute = icon(R.drawable.ic_volume, 30)
    private val volume = SeekBar(context).apply { max = 150 }
    private val volumeText = text(12f, Color.rgb(150, 150, 150))
    val statsButton = icon(R.drawable.ic_info, 24).apply { alpha = 0.6f }

    private var state: JSONObject? = null
    private var stateAt = 0L
    private var artId = ""
    private var artKind = "cover"
    private val arts = HashMap<String, Bitmap>()
    private var seeking = false
    private var volumeDragging = false
    private var lastVolumeSent = 0L
    private var lastDrift = 0L

    var overlay = false
        set(v) { field = v; restyle() }

    companion object {
        const val SEEK_STEP_MS = 10_000
    }

    init {
        column.orientation = LinearLayout.VERTICAL
        clockBox.orientation = LinearLayout.VERTICAL
        clockBox.gravity = Gravity.CENTER_HORIZONTAL
        clock.gravity = Gravity.CENTER
        date.gravity = Gravity.CENTER
        clockBox.addView(clock)
        clockBox.addView(date)
        clockBox.setPadding(0, 0, 0, (24 * dp).toInt())

        box.orientation = LinearLayout.HORIZONTAL
        box.gravity = Gravity.CENTER_VERTICAL
        val pad = (16 * dp).toInt()
        box.setPadding(pad, pad, pad, pad)
        art.background = GradientDrawable().apply { setColor(Color.rgb(35, 35, 35)); cornerRadius = 12 * dp }
        art.clipToOutline = true

        val info = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        info.addView(playerName)
        info.addView(title)
        info.addView(artist)
        val seekRow = LinearLayout(context).apply { gravity = Gravity.CENTER_VERTICAL }
        seekRow.addView(elapsed)
        seekRow.addView(seek, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        seekRow.addView(total)
        info.addView(seekRow)
        val controls = LinearLayout(context).apply { gravity = Gravity.CENTER_VERTICAL }
        for (b in listOf(prev, rewind, play, forward, next)) controls.addView(b)
        controls.addView(View(context), LinearLayout.LayoutParams(0, 1, 1f))
        controls.addView(mute)
        controls.addView(volume, LinearLayout.LayoutParams((150 * dp).toInt(), LinearLayout.LayoutParams.WRAP_CONTENT))
        controls.addView(volumeText)
        controls.addView(statsButton)
        info.addView(controls)

        box.addView(art)
        box.addView(info, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
            leftMargin = (20 * dp).toInt()
        })
        column.addView(clockBox, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT))
        column.addView(box, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT))
        addView(column)

        play.setOnClickListener { onControl("playpause", null) }
        prev.setOnClickListener { onControl("prev", null) }
        next.setOnClickListener { onControl("next", null) }
        rewind.setOnClickListener { onControl("seek_by", -SEEK_STEP_MS) }
        forward.setOnClickListener { onControl("seek_by", SEEK_STEP_MS) }
        mute.setOnClickListener { onControl("mute", null) }
        playerName.setOnClickListener { cyclePlayer() }
        seek.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(s: SeekBar, p: Int, fromUser: Boolean) {
                if (fromUser) elapsed.text = time(p.toLong())
            }
            override fun onStartTrackingTouch(s: SeekBar) { seeking = true }
            override fun onStopTrackingTouch(s: SeekBar) {
                seeking = false
                onControl("seek", s.progress)
            }
        })
        volume.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(s: SeekBar, p: Int, fromUser: Boolean) {
                if (!fromUser) return
                volumeText.text = "$p%"
                val now = SystemClock.uptimeMillis()
                if (now - lastVolumeSent > 80) {  // smooth but not flooding
                    lastVolumeSent = now
                    onControl("volume", p / 100.0)
                }
            }
            override fun onStartTrackingTouch(s: SeekBar) { volumeDragging = true }
            override fun onStopTrackingTouch(s: SeekBar) {
                volumeDragging = false
                onControl("volume", s.progress / 100.0)
            }
        })
        restyle()
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        ui.post(ticker)
    }

    override fun onDetachedFromWindow() {
        ui.removeCallbacks(ticker)
        super.onDetachedFromWindow()
    }

    private fun text(size: Float, color: Int) = TextView(context).apply { textSize = size; setTextColor(color) }

    private fun icon(res: Int, sizeDp: Int) = ImageView(context).apply {
        setImageResource(res)
        val pad = (8 * dp).toInt()
        setPadding(pad, pad, pad, pad)
        layoutParams = LinearLayout.LayoutParams(((sizeDp + 16) * dp).toInt(), ((sizeDp + 16) * dp).toInt())
        isClickable = true
        background = RippleDrawable(ColorStateList.valueOf(0x33FFFFFF), null, null)
    }

    private fun restyle() {
        val artSize = ((if (overlay) 96 else 200) * dp).toInt()
        art.layoutParams = LinearLayout.LayoutParams(artSize, artSize)
        title.textSize = if (overlay) 18f else 26f
        clockBox.visibility = if (overlay) View.GONE else View.VISIBLE
        // overlay: a translucent bar at the bottom, the video stays visible (and touchable) above it
        setBackgroundColor(if (overlay) Color.TRANSPARENT else Color.BLACK)
        box.setBackgroundColor(if (overlay) 0xCC000000.toInt() else Color.TRANSPARENT)
        column.layoutParams = LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT,
            if (overlay) Gravity.BOTTOM else Gravity.CENTER)
        column.translationX = 0f
        column.translationY = 0f
        applyArtStyle()
    }

    private fun applyArtStyle() {
        // a cover or a video frame fills the square; an app icon sits in the middle of it
        if (artKind == "icon") {
            art.scaleType = ImageView.ScaleType.FIT_CENTER
            val p = (art.layoutParams?.width ?: 0) / 5
            art.setPadding(p, p, p, p)
        } else {
            art.scaleType = ImageView.ScaleType.CENTER_CROP
            art.setPadding(0, 0, 0, 0)
        }
    }

    /** True if (x, y) in this view hits a slider (horizontal drags there are not page swipes). */
    fun isOnSlider(x: Float, y: Float): Boolean {
        val r = Rect()
        val me = IntArray(2).also { getLocationOnScreen(it) }
        for (v in listOf(seek, volume)) {
            if (!v.isShown) continue
            v.getGlobalVisibleRect(r)
            r.offset(-me[0], -me[1])
            r.inset(0, -(12 * dp).toInt())
            if (r.contains(x.toInt(), y.toInt())) return true
        }
        return false
    }

    fun update(j: JSONObject) {
        state = j
        stateAt = SystemClock.uptimeMillis()
        val p = j.optJSONObject("player")
        playerName.text = (p?.optString("name") ?: "—") +
            if ((j.optJSONArray("players")?.length() ?: 0) > 1) "  ⇄" else ""
        title.text = p?.optString("title")?.ifBlank { null } ?: context.getString(R.string.nothing_playing)
        artist.text = p?.optString("artist") ?: ""
        artist.visibility = if (artist.text.isNullOrBlank()) View.GONE else View.VISIBLE
        val length = p?.optLong("length_ms") ?: 0
        val canSeek = p?.optBoolean("can_seek") == true
        seek.max = length.toInt().coerceAtLeast(1)
        seek.isEnabled = canSeek && length > 0
        total.text = if (length > 0) time(length) else ""
        prev.alpha = if (p?.optBoolean("can_prev") == true) 1f else 0.3f
        next.alpha = if (p?.optBoolean("can_next") == true) 1f else 0.3f
        rewind.alpha = if (canSeek) 1f else 0.3f
        forward.alpha = if (canSeek) 1f else 0.3f
        play.setImageResource(if (p?.optString("status") == "Playing") R.drawable.ic_pause else R.drawable.ic_play)
        val vol = j.optJSONObject("volume")
        if (vol != null && !volumeDragging) {
            val level = (vol.optDouble("level") * 100).roundToInt()
            volume.progress = level
            volumeText.text = "$level%"
            mute.setImageResource(if (vol.optBoolean("muted")) R.drawable.ic_mute else R.drawable.ic_volume)
        }
        val kind = p?.optString("art_kind")?.ifBlank { null } ?: "cover"
        if (kind != artKind) {
            artKind = kind
            applyArtStyle()
        }
        val newArt = p?.optString("art") ?: ""
        if (newArt != artId) {
            // keep showing the previous picture until the new one arrives (video frames refresh)
            artId = newArt
            arts[newArt]?.let { art.setImageBitmap(it) }
            if (newArt.isEmpty()) art.setImageDrawable(null)
        }
        tick()
    }

    fun setArt(id: String, bmp: Bitmap) {
        arts[id] = bmp
        if (arts.size > 16) arts.keys.filter { it != id && it != artId }.take(8).forEach { arts.remove(it) }
        if (id == artId) art.setImageBitmap(bmp)
    }

    private fun cyclePlayer() {
        val j = state ?: return
        val players = j.optJSONArray("players") ?: return
        if (players.length() < 2) return
        val cur = j.optJSONObject("player")?.optString("id")
        var i = 0
        for (k in 0 until players.length()) if (players.getJSONObject(k).optString("id") == cur) i = k
        onControl("select", players.getJSONObject((i + 1) % players.length()).optString("id"))
    }

    /** Clock, and the position bar between updates while playing. */
    private fun tick() {
        val now = Date()
        val pattern = if (DateFormat.is24HourFormat(context)) "HH:mm" else "h:mm"
        clock.text = DateFormat.format(pattern, now)
        date.text = DateFormat.format(DateFormat.getBestDateTimePattern(Locale.getDefault(), "EEEEdMMMMyyyy"), now)
        if (!overlay) {
            // the full-screen page is mostly static: shift it a little every minute (OLED burn-in)
            val t = SystemClock.uptimeMillis()
            if (t - lastDrift > 60_000) {
                lastDrift = t
                column.translationX = (Random.nextFloat() - 0.5f) * 24 * dp
                column.translationY = (Random.nextFloat() - 0.5f) * 24 * dp
            }
        }
        val p = state?.optJSONObject("player") ?: return
        if (seeking) return
        var pos = p.optLong("position_ms")
        if (p.optString("status") == "Playing") pos += SystemClock.uptimeMillis() - stateAt
        val len = p.optLong("length_ms")
        if (len > 0) pos = pos.coerceAtMost(len)
        seek.progress = pos.toInt()
        elapsed.text = if (len > 0 || pos > 0) time(pos) else ""
    }

    private val ticker = object : Runnable {
        override fun run() {
            if (visibility == View.VISIBLE) tick()
            ui.postDelayed(this, 500)
        }
    }

    private fun time(ms: Long): String {
        val s = ms / 1000
        return if (s >= 3600) "%d:%02d:%02d".format(s / 3600, s / 60 % 60, s % 60) else "%d:%02d".format(s / 60, s % 60)
    }
}
