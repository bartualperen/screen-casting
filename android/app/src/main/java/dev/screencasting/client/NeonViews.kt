package dev.screencasting.client

import android.animation.ValueAnimator
import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorFilter
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Path
import android.graphics.PixelFormat
import android.graphics.RadialGradient
import android.graphics.Rect
import android.graphics.RectF
import android.graphics.Shader
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import android.text.format.DateFormat
import android.util.TypedValue
import android.view.View
import java.text.NumberFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

private val Context.dp get() = resources.displayMetrics.density
private val Context.sp get() = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_SP, 1f, resources.displayMetrics)

/** Full-screen backdrop: a dark gradient in the palette's colours, the blurred cover, two soft
 *  neon glows and a vignette. Redrawn only when something changes. */
class AmbientBackground(ctx: Context) : View(ctx) {
    private var palette = Palette.DEFAULT
    private var current: Bitmap? = null
    private var previous: Bitmap? = null
    private var fade = 1f
    private var fadeAnim: ValueAnimator? = null
    private val paint = Paint()
    private val bmpPaint = Paint(Paint.FILTER_BITMAP_FLAG or Paint.ANTI_ALIAS_FLAG)
    private val dst = RectF()
    /** Moves the glows a little (with the content's burn-in drift). */
    var glowShiftX = 0f
        set(v) { field = v; invalidate() }
    var glowShiftY = 0f
        set(v) { field = v; invalidate() }

    fun setPalette(p: Palette) {
        palette = p
        invalidate()
    }

    /** Cross-fades to a new blurred picture (null: just the gradient). */
    fun setBackdrop(b: Bitmap?) {
        if (b === current) return
        fadeAnim?.cancel()
        previous = if (fade > 0.5f) current else previous
        current = b
        fade = 0f
        fadeAnim = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = 1200
            addUpdateListener { fade = it.animatedValue as Float; invalidate() }
            start()
        }
    }

    override fun onDraw(c: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 0f || h <= 0f) return
        val big = max(w, h)
        paint.shader = LinearGradient(0f, 0f, w, h, palette.bgStart, palette.bgEnd, Shader.TileMode.CLAMP)
        c.drawRect(0f, 0f, w, h, paint)
        drawBackdrop(c, previous, (1f - fade) * 0.5f)
        drawBackdrop(c, current, fade * 0.5f)
        paint.shader = RadialGradient(w * 0.15f + glowShiftX, h * 0.08f + glowShiftY, big * 0.62f,
            withAlpha(palette.primary, 0.22f), Color.TRANSPARENT, Shader.TileMode.CLAMP)
        c.drawRect(0f, 0f, w, h, paint)
        paint.shader = RadialGradient(w * 0.9f - glowShiftX, h * 0.98f - glowShiftY, big * 0.55f,
            withAlpha(palette.secondary, 0.2f), Color.TRANSPARENT, Shader.TileMode.CLAMP)
        c.drawRect(0f, 0f, w, h, paint)
        paint.shader = RadialGradient(w / 2, h * 0.42f, big * 0.72f, intArrayOf(0x22000000, 0xA6000000.toInt()),
            floatArrayOf(0.3f, 1f), Shader.TileMode.CLAMP)
        c.drawRect(0f, 0f, w, h, paint)
        paint.shader = null
    }

    private fun drawBackdrop(c: Canvas, b: Bitmap?, alpha: Float) {
        if (b == null || alpha <= 0.01f) return
        val s = max(width.toFloat() / b.width, height.toFloat() / b.height)
        val bw = b.width * s
        val bh = b.height * s
        dst.set((width - bw) / 2, (height - bh) / 2, (width + bw) / 2, (height + bh) / 2)
        bmpPaint.alpha = (alpha * 255).toInt()
        c.drawBitmap(b, null, dst, bmpPaint)
    }
}

/**
 * The clock: big thin digits that glow like neon tubes (a gradient between the palette's two
 * colours), small seconds, a line under them that fills up over the minute, and the date with
 * the weather next to it (or under it when the line would be too long).
 * Everything scales to the space it gets.
 */
class NeonClock(ctx: Context) : View(ctx) {
    private val dp = ctx.dp
    private val sp = ctx.sp
    private var palette = Palette.DEFAULT
    private val glow = textPaint()
    private val core = textPaint()
    private val secGlow = textPaint()
    private val sec = textPaint()
    private val date = textPaint().apply {
        typeface = Typeface.create("sans-serif", Typeface.NORMAL)
        textAlign = Paint.Align.CENTER
    }
    private val line = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE; strokeCap = Paint.Cap.ROUND }
    private val dot = Paint(Paint.ANTI_ALIAS_FLAG)
    private val bounds = Rect()
    private var timeSize = 0f
    private var is24 = true
    private var minuteKey = -1L
    private var timeText = ""
    private var ampm = ""
    private var dateText = ""
    private var shaderFor = 0
    private var attached = false
    // the weather: icon, temperature, words; wind; chance of rain
    private var weather: WeatherInfo? = null
    private val wxText = textPaint().apply { typeface = Typeface.create("sans-serif", Typeface.NORMAL) }
    private val wxTemp = textPaint().apply { typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL) }
    private val wxStroke = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val wxFill = Paint(Paint.ANTI_ALIAS_FLAG)
    private var wxParts: List<WxPart> = emptyList()
    private var wxWidth = 0f
    private var wxBelow = false
    private var dateWidth = 0f

    private sealed class WxPart {
        class Icon(val glyph: WeatherInfo.Glyph) : WxPart()
        class Text(val text: String, val strong: Boolean) : WxPart()
        class Gap(val em: Float) : WxPart()
        object Dot : WxPart()
    }

    private fun textPaint() = Paint(Paint.ANTI_ALIAS_FLAG or Paint.SUBPIXEL_TEXT_FLAG).apply {
        fontFeatureSettings = "tnum"  // digits of equal width: the clock doesn't wobble
    }

    fun setPalette(p: Palette) {
        palette = p
        shaderFor = 0
        invalidate()
    }

    /** null hides it (no weather from the computer). */
    fun setWeather(w: WeatherInfo?) {
        if (w == weather) return
        weather = w
        wxParts = if (w == null) emptyList() else buildList {
            add(WxPart.Icon(w.glyph))
            add(WxPart.Gap(0.38f))
            add(WxPart.Text("${w.temp.roundToInt()}°", true))
            add(WxPart.Gap(0.45f))
            add(WxPart.Text(context.getString(w.conditionRes), false))
            if (w.wind != null) {
                add(WxPart.Dot)
                add(WxPart.Icon(WeatherInfo.Glyph.WIND))
                add(WxPart.Gap(0.3f))
                add(WxPart.Text(context.getString(R.string.wx_wind, w.wind.roundToInt()), false))
            }
            add(WxPart.Dot)
            add(WxPart.Icon(WeatherInfo.Glyph.DROP))
            add(WxPart.Gap(0.25f))
            add(WxPart.Text(NumberFormat.getPercentInstance().format(w.rain / 100.0), false))
        }
        contentDescription = w?.let { "${it.temp.roundToInt()}°, ${context.getString(it.conditionRes)}" }
        timeSize = 0f
        invalidate()
    }

    private fun wxMeasure(): Float {
        val em = wxText.textSize
        var w = 0f
        for (p in wxParts) w += when (p) {
            is WxPart.Icon -> em * 1.3f
            is WxPart.Text -> (if (p.strong) wxTemp else wxText).measureText(p.text)
            is WxPart.Gap -> em * p.em
            WxPart.Dot -> em * 1.1f
        }
        return w
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        attached = true
        minuteKey = -1
        invalidate()
    }

    override fun onDetachedFromWindow() {
        attached = false
        super.onDetachedFromWindow()
    }

    override fun onSizeChanged(w: Int, h: Int, ow: Int, oh: Int) {
        super.onSizeChanged(w, h, ow, oh)
        timeSize = 0f
    }

    private fun refreshTexts(now: Calendar) {
        val key = now.timeInMillis / 60_000
        if (key == minuteKey) return
        minuteKey = key
        is24 = DateFormat.is24HourFormat(context)
        val d = Date(now.timeInMillis)
        timeText = DateFormat.format(if (is24) "HH:mm" else "h:mm", d).toString()
        ampm = if (is24) "" else DateFormat.format("a", d).toString().uppercase(Locale.getDefault())
        val pattern = DateFormat.getBestDateTimePattern(Locale.getDefault(), "EEEEdMMMM")
        dateText = DateFormat.format(pattern, d).toString().uppercase(Locale.getDefault())
        timeSize = 0f  // the width may change (12-hour clock)
    }

    /** Text sizes that fill the view: the time's height plus the line and the date fit vertically,
     *  time and seconds horizontally. */
    private fun layoutTexts() {
        if (timeSize > 0f || width == 0 || height == 0) return
        val thin = Typeface.create("sans-serif-thin", Typeface.NORMAL)
        val light = Typeface.create("sans-serif-light", Typeface.NORMAL)
        glow.textSize = 100f
        glow.typeface = thin
        glow.getTextBounds("0123456789", 0, 10, bounds)
        val cap = bounds.height() / 100f
        val widthPer = (glow.measureText(timeText.ifEmpty { "88:88" }) +
            0.06f * 100 + 0.3f * glow.measureText("88")) / 100f
        val avail = (height - paddingTop - paddingBottom).toFloat()
        val availW = (width - paddingLeft - paddingRight).toFloat()
        val byWidth = availW * 0.9f / widthPer
        fun size(extraRow: Float): Float {
            val byHeight = (avail - extraRow) / (cap + 0.30f + 0.16f)
            return min(min(byHeight, byWidth), 240 * dp).coerceAtLeast(24 * dp)
        }
        fun dateSize(t: Float) = (t * 0.13f).coerceIn(12 * sp, 24 * sp)
        date.letterSpacing = 0.28f
        var t = size(0f)
        wxBelow = false
        if (wxParts.isNotEmpty()) {
            // the weather goes next to the date if the line fits, else on a row of its own
            date.textSize = dateSize(t)
            setWeatherSize(date.textSize)
            if (date.measureText(dateText) + date.textSize * 1.6f + wxMeasure() > availW * 0.96f) {
                wxBelow = true
                t = size(date.textSize * 1.7f)
            }
        }
        timeSize = t
        val face = if (t > 90 * dp) thin else light  // thin strokes vanish when small
        for (p in listOf(glow, core)) { p.typeface = face; p.textSize = t }
        for (p in listOf(secGlow, sec)) { p.typeface = light; p.textSize = t * 0.28f }
        date.textSize = dateSize(t)
        setWeatherSize(date.textSize)
        wxWidth = wxMeasure()
        if (wxBelow && wxWidth > availW * 0.96f) {  // a narrow screen: smaller weather
            setWeatherSize(date.textSize * availW * 0.96f / wxWidth)
            wxWidth = wxMeasure()
        }
        dateWidth = date.measureText(dateText)
        shaderFor = 0
    }

    private fun setWeatherSize(dateSize: Float) {
        wxText.textSize = dateSize * 0.98f
        wxTemp.textSize = dateSize * 1.08f
        wxText.letterSpacing = 0.04f
        wxTemp.letterSpacing = 0.02f
    }

    private fun updatePaints(x0: Float, x1: Float) {
        val key = palette.hashCode() xor x0.toInt() xor (x1.toInt() shl 16)
        if (key == shaderFor) return
        shaderFor = key
        val t = timeSize
        val p = palette
        glow.color = withAlpha(p.primary, 0.5f)
        glow.setShadowLayer(min(t * 0.09f, 25 * dp), 0f, 0f, p.primary)
        core.shader = LinearGradient(x0, 0f, x1, 0f, mix(p.primary, Color.WHITE, 0.6f), mix(p.secondary, Color.WHITE, 0.6f),
            Shader.TileMode.CLAMP)
        core.setShadowLayer(min(t * 0.025f, 8 * dp), 0f, 0f, p.primary)
        secGlow.color = withAlpha(p.secondary, 0.55f)
        secGlow.setShadowLayer(min(t * 0.05f, 14 * dp), 0f, 0f, p.secondary)
        sec.color = mix(p.secondary, Color.WHITE, 0.55f)
        date.color = withAlpha(mix(p.primary, Color.WHITE, 0.7f), 0.85f)
        date.setShadowLayer(6 * dp, 0f, 0f, withAlpha(p.primary, 0.8f))
        wxText.color = withAlpha(mix(p.primary, Color.WHITE, 0.72f), 0.82f)
        wxText.setShadowLayer(6 * dp, 0f, 0f, withAlpha(p.primary, 0.7f))
        wxTemp.color = mix(p.secondary, Color.WHITE, 0.62f)
        wxTemp.setShadowLayer(8 * dp, 0f, 0f, withAlpha(p.secondary, 0.85f))
    }

    override fun onDraw(c: Canvas) {
        val now = Calendar.getInstance()
        refreshTexts(now)
        layoutTexts()
        if (timeSize <= 0f) return
        val t = timeSize
        glow.getTextBounds("0123456789", 0, 10, bounds)
        val cap = bounds.height().toFloat()
        val tw = glow.measureText(timeText)
        val gap = t * 0.06f
        val secW = sec.measureText("88")
        val total = tw + gap + secW
        val x0 = (width - total) / 2f
        val dateH = date.textSize
        val wxRow = if (wxBelow) date.textSize * 1.7f else 0f
        val block = cap + t * 0.30f + dateH + wxRow
        val top = paddingTop + (height - paddingTop - paddingBottom - block) / 2f
        val base = top + cap
        updatePaints(x0, x0 + tw)

        c.drawText(timeText, x0, base, glow)
        c.drawText(timeText, x0, base, core)
        val secs = "%02d".format(now.get(Calendar.SECOND))
        sec.getTextBounds("0", 0, 1, bounds)
        val secBase = top + bounds.height()
        val sx = x0 + tw + gap
        c.drawText(secs, sx, secBase, secGlow)
        c.drawText(secs, sx, secBase, sec)
        if (ampm.isNotEmpty()) c.drawText(ampm, sx, base, sec)

        // the minute: a track and a glowing line that fills it, with a bright head
        val ly = base + t * 0.16f
        val lx1 = x0 + total
        val frac = (now.get(Calendar.SECOND) * 1000 + now.get(Calendar.MILLISECOND)) / 60_000f
        val hx = x0 + (lx1 - x0) * frac
        line.shader = null
        line.color = withAlpha(mix(palette.primary, Color.WHITE, 0.3f), 0.14f)
        line.strokeWidth = 2 * dp
        c.drawLine(x0, ly, lx1, ly, line)
        if (hx > x0 + 1) {
            line.shader = LinearGradient(x0, 0f, lx1, 0f, palette.primary, palette.secondary, Shader.TileMode.CLAMP)
            for ((w, a) in listOf(12f to 0.07f, 6f to 0.16f, 2.5f to 1f)) {
                line.strokeWidth = w * dp
                line.alpha = (a * 255).toInt()
                c.drawLine(x0, ly, hx, ly, line)
            }
            line.alpha = 255
            val head = mix(palette.primary, palette.secondary, frac)
            for ((r, a) in listOf(9f to 0.12f, 5.5f to 0.3f)) {
                dot.color = withAlpha(head, a)
                c.drawCircle(hx, ly, r * dp, dot)
            }
            dot.color = mix(head, Color.WHITE, 0.7f)
            c.drawCircle(hx, ly, 2.6f * dp, dot)
        }

        val dateBase = ly + t * 0.14f + dateH * 0.75f
        when {
            wxParts.isEmpty() -> c.drawText(dateText, width / 2f, dateBase, date)
            wxBelow -> {
                c.drawText(dateText, width / 2f, dateBase, date)
                drawWeather(c, (width - wxWidth) / 2f, dateBase + wxRow)
            }
            else -> {
                val gap = dateH * 1.6f
                val x = (width - (dateWidth + gap + wxWidth)) / 2f
                c.drawText(dateText, x + dateWidth / 2f, dateBase, date)
                // a short glowing tick between the date and the weather
                val mx = x + dateWidth + gap / 2f
                line.shader = null
                line.strokeWidth = 1.2f * dp
                line.color = withAlpha(mix(palette.primary, Color.WHITE, 0.4f), 0.4f)
                c.drawLine(mx, dateBase - dateH * 0.72f, mx, dateBase + dateH * 0.05f, line)
                drawWeather(c, x + dateWidth + gap, dateBase)
            }
        }

        if (attached && windowVisibility == VISIBLE) postInvalidateDelayed(40)  // ~25 fps for the line
    }

    private fun drawWeather(c: Canvas, x0: Float, base: Float) {
        val em = wxText.textSize
        val mid = base - em * 0.36f  // the middle of the digits
        val color = mix(palette.primary, Color.WHITE, 0.45f)
        var x = x0
        for (p in wxParts) {
            when (p) {
                is WxPart.Icon -> {
                    val s = em * 1.3f
                    val cx = x + s / 2f
                    // a wide faint pass for the glow, then the line itself
                    wxStroke.color = withAlpha(palette.primary, 0.25f)
                    wxFill.color = wxStroke.color
                    WeatherGlyphs.draw(c, p.glyph, cx, mid, s, wxStroke, wxFill, widthScale = 3.2f)
                    wxStroke.color = color
                    wxFill.color = color
                    WeatherGlyphs.draw(c, p.glyph, cx, mid, s, wxStroke, wxFill)
                    x += s
                }
                is WxPart.Text -> {
                    val paint = if (p.strong) wxTemp else wxText
                    c.drawText(p.text, x, base, paint)
                    x += paint.measureText(p.text)
                }
                is WxPart.Gap -> x += em * p.em
                WxPart.Dot -> {
                    dot.color = withAlpha(wxText.color, 0.5f)
                    c.drawCircle(x + em * 0.55f, mid, 1.6f * dp, dot)
                    x += em * 1.1f
                }
            }
        }
    }
}

/** A small battery: outline, fill and the percentage inside it; a lightning bolt while charging. */
class BatteryView(ctx: Context) : View(ctx) {
    private val dp = ctx.dp
    private var palette = Palette.DEFAULT
    var level = -1
        private set
    var charging = false
        private set
    private val stroke = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG)
    private val text = Paint(Paint.ANTI_ALIAS_FLAG or Paint.SUBPIXEL_TEXT_FLAG).apply {
        typeface = Typeface.create("sans-serif-medium", Typeface.BOLD)
        textAlign = Paint.Align.CENTER
        textSize = 11.5f * ctx.sp
        fontFeatureSettings = "tnum"
    }
    private val body = RectF()
    private val r = RectF()
    private val bolt = Path()

    companion object {
        private val LOW = Color.rgb(255, 64, 96)
    }

    fun set(level: Int, charging: Boolean) {
        if (level == this.level && charging == this.charging) return
        this.level = level
        this.charging = charging
        contentDescription = "$level%"
        visibility = if (level >= 0) VISIBLE else GONE
        invalidate()
    }

    fun setPalette(p: Palette) {
        palette = p
        invalidate()
    }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        setMeasuredDimension((62 * dp).toInt(), (26 * dp).toInt())
    }

    override fun onDraw(c: Canvas) {
        if (level < 0) return
        val low = level <= 15 && !charging
        val accent = if (low) LOW else palette.primary
        val bw = 42 * dp
        val bh = 21 * dp
        val nub = 3 * dp
        val right = width - nub - 2 * dp
        body.set(right - bw, (height - bh) / 2, right, (height + bh) / 2)
        val rad = 5.5f * dp
        // glow, then the outline
        for ((w, a) in listOf(6f to 0.10f, 3.5f to 0.22f)) {
            stroke.strokeWidth = w * dp
            stroke.color = withAlpha(accent, a)
            c.drawRoundRect(body, rad, rad, stroke)
        }
        stroke.strokeWidth = 1.6f * dp
        stroke.color = mix(accent, Color.WHITE, 0.25f)
        c.drawRoundRect(body, rad, rad, stroke)
        fill.color = withAlpha(accent, 0.85f)
        r.set(body.right + 0.8f * dp, body.centerY() - 4 * dp, body.right + nub + 0.8f * dp, body.centerY() + 4 * dp)
        c.drawRoundRect(r, 1.5f * dp, 1.5f * dp, fill)
        // the charge
        val inset = 2.8f * dp
        val fw = (bw - 2 * inset) * level.coerceIn(0, 100) / 100f
        if (fw > 0.5f) {
            fill.color = withAlpha(accent, if (low) 0.75f else 0.5f)
            r.set(body.left + inset, body.top + inset, body.left + inset + fw, body.bottom - inset)
            c.drawRoundRect(r, rad - inset * 0.7f, rad - inset * 0.7f, fill)
        }
        text.color = Color.WHITE
        text.setShadowLayer(2.5f * dp, 0f, 0f, Color.BLACK)
        val fm = text.fontMetrics
        c.drawText(level.toString(), body.centerX(), body.centerY() - (fm.ascent + fm.descent) / 2, text)
        if (charging) {
            val bx = body.left - 11 * dp
            val cy = height / 2f
            bolt.reset()
            bolt.moveTo(bx + 5.5f * dp, cy - 8 * dp)
            bolt.lineTo(bx + 1 * dp, cy + 1 * dp)
            bolt.lineTo(bx + 4.2f * dp, cy + 1 * dp)
            bolt.lineTo(bx + 3 * dp, cy + 8 * dp)
            bolt.lineTo(bx + 8 * dp, cy - 1.5f * dp)
            bolt.lineTo(bx + 4.8f * dp, cy - 1.5f * dp)
            bolt.close()
            stroke.strokeWidth = 3.5f * dp
            stroke.color = withAlpha(palette.secondary, 0.3f)
            c.drawPath(bolt, stroke)
            fill.color = mix(palette.secondary, Color.WHITE, 0.35f)
            c.drawPath(bolt, fill)
        }
    }
}

/** Glass panel with a neon edge: a translucent fill and a border that glows inwards (so the
 *  glow is never clipped by the view). */
class NeonFrame(private val dp: Float, private val radiusDp: Float, private val glowStrength: Float = 1f) : Drawable() {
    var fill = 0x66000000
        set(v) { field = v; invalidateSelf() }
    var color = Palette.DEFAULT.primary
        set(v) { field = v; invalidateSelf() }
    /** 0..1: how strong the edge is (e.g. dimmer for secondary panels). */
    var edge = 1f
        set(v) { field = v; invalidateSelf() }
    private val fillPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val stroke = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val rect = RectF()

    override fun draw(c: Canvas) {
        val b = bounds
        val rad = radiusDp * dp
        rect.set(b.left + 1 * dp, b.top + 1 * dp, b.right - 1 * dp, b.bottom - 1 * dp)
        fillPaint.shader = null
        fillPaint.color = fill
        c.drawRoundRect(rect, rad, rad, fillPaint)
        // a faint sheen from the top-left corner
        fillPaint.shader = LinearGradient(rect.left, rect.top, rect.left + rect.width() * 0.6f, rect.bottom,
            0x14FFFFFF, 0x00FFFFFF, Shader.TileMode.CLAMP)
        c.drawRoundRect(rect, rad, rad, fillPaint)
        for ((w, a) in listOf(9f to 0.05f, 5f to 0.09f)) {
            stroke.strokeWidth = w * dp
            stroke.color = withAlpha(color, a * edge * glowStrength)
            val inset = w * dp / 2 + 1 * dp
            rect.set(b.left + inset, b.top + inset, b.right - inset, b.bottom - inset)
            c.drawRoundRect(rect, max(0f, rad - inset + dp), max(0f, rad - inset + dp), stroke)
        }
        stroke.strokeWidth = 1.2f * dp
        stroke.color = withAlpha(color, 0.55f * edge)
        rect.set(b.left + 1.6f * dp, b.top + 1.6f * dp, b.right - 1.6f * dp, b.bottom - 1.6f * dp)
        c.drawRoundRect(rect, rad - 0.6f * dp, rad - 0.6f * dp, stroke)
    }

    override fun setAlpha(alpha: Int) {}
    override fun setColorFilter(colorFilter: ColorFilter?) {}
    @Deprecated("Deprecated in Java")
    override fun getOpacity() = PixelFormat.TRANSLUCENT
}

/** Round button background: a glowing ring (the play button). */
class GlowRing(private val dp: Float) : Drawable() {
    var color = Palette.DEFAULT.primary
        set(v) { field = v; invalidateSelf() }
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)

    override fun draw(c: Canvas) {
        val cx = bounds.exactCenterX()
        val cy = bounds.exactCenterY()
        val r = min(bounds.width(), bounds.height()) / 2f - 5 * dp
        p.style = Paint.Style.FILL
        p.color = withAlpha(color, 0.14f)
        c.drawCircle(cx, cy, r, p)
        p.style = Paint.Style.STROKE
        for ((w, a) in listOf(8f to 0.08f, 4.5f to 0.18f)) {
            p.strokeWidth = w * dp
            p.color = withAlpha(color, a)
            c.drawCircle(cx, cy, r, p)
        }
        p.strokeWidth = 1.8f * dp
        p.color = mix(color, Color.WHITE, 0.3f)
        c.drawCircle(cx, cy, r, p)
    }

    override fun setAlpha(alpha: Int) {}
    override fun setColorFilter(colorFilter: ColorFilter?) {}
    @Deprecated("Deprecated in Java")
    override fun getOpacity() = PixelFormat.TRANSLUCENT
}
