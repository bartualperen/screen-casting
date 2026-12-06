package dev.screencasting.client

import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.SeekBar
import android.widget.TextView
import org.json.JSONObject
import kotlin.math.roundToInt

/**
 * What plays on the computer: cover, player, title and artist, position, the buttons and the
 * computer's volume. Tells the dashboard when the picture changes (the theme follows it).
 */
class NowPlayingCard(context: Context, private val onControl: (String, Any?) -> Unit) : LinearLayout(context) {
    private val ui = Handler(Looper.getMainLooper())
    private val dp = context.resources.displayMetrics.density
    private val frame = NeonFrame(dp, 22f)
    private val coverFrame = FrameLayout(context)
    private val coverGlow = NeonFrame(dp, 16f, glowStrength = 1.6f).apply { fill = 0x33000000 }
    private val art = ImageView(context)
    private val playerName = text(11f, Color.WHITE).apply {
        letterSpacing = 0.18f
        typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        maxLines = 1
        ellipsize = TextUtils.TruncateAt.END
    }
    private val title = text(24f, Color.WHITE).apply {
        maxLines = 2
        ellipsize = TextUtils.TruncateAt.END
        typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
    }
    private val artist = text(15f, Color.WHITE).apply { maxLines = 1; ellipsize = TextUtils.TruncateAt.END }
    private val elapsed = text(12f, Color.WHITE).apply { fontFeatureSettings = "tnum" }
    private val total = text(12f, Color.WHITE).apply { fontFeatureSettings = "tnum" }
    private val seek = SeekBar(context)
    // vector icons: emoji glyphs look different on every phone
    private val prev = icon(R.drawable.ic_prev)
    private val rewind = icon(R.drawable.ic_rewind)
    private val play = icon(R.drawable.ic_play)
    private val playRing = GlowRing(dp)
    private val forward = icon(R.drawable.ic_forward)
    private val next = icon(R.drawable.ic_next)
    private val mute = icon(R.drawable.ic_volume)
    private val volume = SeekBar(context).apply { max = 150 }
    private val volumeText = text(12f, Color.WHITE).apply { fontFeatureSettings = "tnum" }
    private val buttons = listOf(prev, rewind, forward, next, mute)
    private val info = LinearLayout(context)
    private val controls = LinearLayout(context)
    private val volumeRow = LinearLayout(context)
    private val spacer = View(context)

    private var state: JSONObject? = null
    private var stateAt = 0L
    private var artId = ""
    private var artKind = "cover"
    private val arts = LinkedHashMap<String, Bitmap>()
    private var seeking = false
    private var volumeDragging = false
    private var lastVolumeSent = 0L
    private var palette = Palette.DEFAULT
    private var coverPx = 0
    private var compact = false

    /** The picture on show changed (null: none); kind is "cover" or "icon". */
    var onArtChanged: ((Bitmap?, String) -> Unit)? = null

    companion object {
        const val SEEK_STEP_MS = 10_000
    }

    init {
        orientation = HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
        background = frame
        val pad = (18 * dp).toInt()
        setPadding(pad, pad, pad, pad)

        coverFrame.background = coverGlow
        val cp = (5 * dp).toInt()
        coverFrame.setPadding(cp, cp, cp, cp)
        art.background = GradientDrawable().apply { setColor(0x22FFFFFF); cornerRadius = 12 * dp }
        art.clipToOutline = true
        coverFrame.addView(art, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT,
            FrameLayout.LayoutParams.MATCH_PARENT))

        info.orientation = VERTICAL
        val head = LinearLayout(context).apply { gravity = Gravity.CENTER_VERTICAL }
        head.addView(playerName)
        info.addView(head)
        info.addView(title, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT).apply { topMargin = (6 * dp).toInt() })
        info.addView(artist)
        val seekRow = LinearLayout(context).apply { gravity = Gravity.CENTER_VERTICAL }
        seekRow.addView(elapsed)
        seekRow.addView(seek, LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f))
        seekRow.addView(total)
        info.addView(seekRow, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT).apply { topMargin = (4 * dp).toInt() })
        controls.gravity = Gravity.CENTER_VERTICAL
        for (b in listOf(prev, rewind, play, forward, next)) controls.addView(b)
        info.addView(controls)
        volumeRow.gravity = Gravity.CENTER_VERTICAL
        info.addView(volumeRow)

        addView(coverFrame)
        addView(info, LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f).apply { leftMargin = (22 * dp).toInt() })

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
        setSizes(160, compact = false, narrow = false)
        setPalette(Palette.DEFAULT)
        update(JSONObject())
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

    private fun icon(res: Int) = ImageView(context).apply {
        setImageResource(res)
        isClickable = true
        background = RippleDrawable(ColorStateList.valueOf(0x33FFFFFF), null, null)
    }

    /** Cover size and text sizes for the screen (compact: a phone in landscape; narrow: portrait,
     *  where the volume gets a row of its own). */
    fun setSizes(coverDp: Int, compact: Boolean, narrow: Boolean) {
        this.compact = compact
        for (v in listOf(spacer, mute, volume, volumeText)) (v.parent as? LinearLayout)?.removeView(v)
        val row = if (narrow) volumeRow else controls
        row.addView(spacer, LayoutParams(0, 1, 1f))
        row.addView(mute)
        row.addView(volume, LayoutParams(((if (narrow) 0 else if (compact) 110 else 160) * dp).toInt(),
            LayoutParams.WRAP_CONTENT, if (narrow) 4f else 0f))
        row.addView(volumeText)
        volumeRow.visibility = if (narrow) VISIBLE else GONE
        coverPx = (coverDp * dp).toInt()
        coverFrame.layoutParams = LayoutParams(coverPx, coverPx)
        title.textSize = if (compact) 19f else 25f
        title.maxLines = if (compact) 1 else 2
        artist.textSize = if (compact) 13f else 15f
        val btn = if (compact || narrow) 30 else 36
        for (b in buttons) {
            val pad = (8 * dp).toInt()
            b.setPadding(pad, pad, pad, pad)
            b.layoutParams = LayoutParams(((btn + 16) * dp).toInt(), ((btn + 16) * dp).toInt())
        }
        val big = if (compact || narrow) 58 else 70
        val ip = (big * 0.27f * dp).toInt()
        play.setPadding(ip, ip, ip, ip)
        play.layoutParams = LayoutParams((big * dp).toInt(), (big * dp).toInt()).apply {
            leftMargin = (6 * dp).toInt(); rightMargin = (6 * dp).toInt()
        }
        play.background = android.graphics.drawable.LayerDrawable(arrayOf(playRing,
            RippleDrawable(ColorStateList.valueOf(0x33FFFFFF), null, null)))
        applyArtStyle()
        requestLayout()
    }

    fun setPalette(p: Palette) {
        palette = p
        frame.color = p.primary
        coverGlow.color = p.primary
        playRing.color = p.primary
        val soft = mix(Color.WHITE, p.primary, 0.22f)
        playerName.setTextColor(p.primary)
        playerName.setShadowLayer(8 * dp, 0f, 0f, withAlpha(p.primary, 0.7f))
        title.setShadowLayer(14 * dp, 0f, 0f, withAlpha(p.primary, 0.45f))
        artist.setTextColor(mix(Color.WHITE, p.primary, 0.4f))
        for (t in listOf(elapsed, total, volumeText)) t.setTextColor(withAlpha(soft, 0.7f))
        for (b in buttons) b.imageTintList = ColorStateList.valueOf(soft)
        play.imageTintList = ColorStateList.valueOf(Color.WHITE)
        seek.progressTintList = ColorStateList.valueOf(p.primary)
        seek.thumbTintList = ColorStateList.valueOf(mix(p.primary, Color.WHITE, 0.45f))
        seek.progressBackgroundTintList = ColorStateList.valueOf(0x40FFFFFF)
        volume.progressTintList = ColorStateList.valueOf(p.secondary)
        volume.thumbTintList = ColorStateList.valueOf(mix(p.secondary, Color.WHITE, 0.45f))
        volume.progressBackgroundTintList = ColorStateList.valueOf(0x40FFFFFF)
        if (art.drawable == null || artKind == "none") art.imageTintList = ColorStateList.valueOf(withAlpha(p.primary, 0.75f))
    }

    private fun applyArtStyle() {
        // a cover fills the square; an app icon (or the note when nothing plays) sits in the middle
        if (artKind == "cover") {
            art.scaleType = ImageView.ScaleType.CENTER_CROP
            art.setPadding(0, 0, 0, 0)
        } else {
            art.scaleType = ImageView.ScaleType.FIT_CENTER
            val p = coverPx / if (artKind == "none") 4 else 6
            art.setPadding(p, p, p, p)
        }
    }

    private fun showPlaceholder() {
        artKind = "none"
        art.setImageResource(R.drawable.ic_music)
        art.imageTintList = ColorStateList.valueOf(withAlpha(palette.primary, 0.75f))
        applyArtStyle()
    }

    private fun showArt(bmp: Bitmap, kind: String) {
        artKind = kind
        art.imageTintList = null
        art.setImageBitmap(bmp)
        applyArtStyle()
    }

    fun update(j: JSONObject) {
        state = j
        stateAt = SystemClock.uptimeMillis()
        val p = j.optJSONObject("player")
        val players = j.optJSONArray("players")?.length() ?: 0
        playerName.text = ((p?.optString("name")?.ifBlank { null } ?: context.getString(R.string.no_player)) +
            if (players > 1) "  ⇄" else "").uppercase()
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
        play.alpha = if (p != null) 1f else 0.45f
        play.setImageResource(if (p?.optString("status") == "Playing") R.drawable.ic_pause else R.drawable.ic_play)
        val vol = j.optJSONObject("volume")
        if (vol != null && !volumeDragging) {
            val level = (vol.optDouble("level") * 100).roundToInt()
            volume.progress = level
            volumeText.text = "$level%"
            mute.setImageResource(if (vol.optBoolean("muted")) R.drawable.ic_mute else R.drawable.ic_volume)
        }
        val kind = p?.optString("art_kind")?.ifBlank { null } ?: "cover"
        val newArt = p?.optString("art") ?: ""
        if (newArt != artId || (newArt.isEmpty() && artKind != "none")) {
            // keep showing the previous picture until the new one arrives
            artId = newArt
            val bmp = arts[newArt]
            if (bmp != null) {
                showArt(bmp, kind)
                onArtChanged?.invoke(bmp, kind)
            } else if (newArt.isEmpty()) {
                showPlaceholder()
                onArtChanged?.invoke(null, "none")
            }
        }
        if (kind != artKind && artKind != "none" && arts[artId] != null) {
            artKind = kind
            applyArtStyle()
        }
        tick()
    }

    fun setArt(id: String, bmp: Bitmap) {
        arts.remove(id)
        arts[id] = bmp
        while (arts.size > 24) arts.remove(arts.keys.first { it != artId })
        if (id == artId) {
            val kind = state?.optJSONObject("player")?.optString("art_kind")?.ifBlank { null } ?: "cover"
            showArt(bmp, kind)
            onArtChanged?.invoke(bmp, kind)
        }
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

    /** The position between updates while playing. */
    private fun tick() {
        val p = state?.optJSONObject("player")
        if (p == null) {
            seek.progress = 0
            elapsed.text = ""
            return
        }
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
            if (isShown) tick()
            ui.postDelayed(this, 500)
        }
    }

    private fun time(ms: Long): String {
        val s = ms / 1000
        return if (s >= 3600) "%d:%02d:%02d".format(s / 3600, s / 60 % 60, s % 60) else "%d:%02d".format(s / 60, s % 60)
    }
}
