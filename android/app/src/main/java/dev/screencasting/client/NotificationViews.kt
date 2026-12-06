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
import android.text.TextUtils
import android.text.format.DateUtils
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.animation.DecelerateInterpolator
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONObject
import kotlin.math.abs
import kotlin.math.min

/** One notification from the computer (see host/screencasting/notifications.py). */
data class Note(val id: Long, val app: String, val summary: String, val body: String, val icon: String,
                val time: Long, val urgency: Int) {
    val critical get() = urgency >= 2

    companion object {
        fun parse(j: JSONObject) = Note(j.optLong("id"), j.optString("app"), j.optString("summary"),
            j.optString("body"), j.optString("icon"), j.optLong("time"), j.optInt("urgency", 1))
    }
}

private val CRITICAL = Color.rgb(255, 64, 96)

private fun Context.px(v: Float) = (v * resources.displayMetrics.density).toInt()

private fun whenText(ctx: Context, time: Long): CharSequence {
    val now = System.currentTimeMillis()
    return if (now - time < 60_000) ctx.getString(R.string.just_now)
    else DateUtils.getRelativeTimeSpanString(time, now, DateUtils.MINUTE_IN_MILLIS, DateUtils.FORMAT_ABBREV_RELATIVE)
}

private fun label(ctx: Context, size: Float, color: Int = Color.WHITE, lines: Int = 1) = TextView(ctx).apply {
    textSize = size
    setTextColor(color)
    maxLines = lines
    ellipsize = TextUtils.TruncateAt.END
}

private fun iconView(ctx: Context, sizeDp: Float) = ImageView(ctx).apply {
    scaleType = ImageView.ScaleType.FIT_CENTER
    background = GradientDrawable().apply { setColor(0x1AFFFFFF); cornerRadius = ctx.px(10f).toFloat() }
    clipToOutline = true
    val p = ctx.px(sizeDp * 0.12f)
    setPadding(p, p, p, p)
}

private fun setIcon(v: ImageView, bmp: Bitmap?, palette: Palette) {
    if (bmp != null) {
        v.imageTintList = null
        v.setImageBitmap(bmp)
    } else {
        v.setImageResource(R.drawable.ic_bell)
        v.imageTintList = ColorStateList.valueOf(withAlpha(palette.primary, 0.8f))
    }
}

/** Top-left pill: a bell with the number of notifications and the newest one. Tap to open the list. */
class NotificationChip(ctx: Context) : LinearLayout(ctx) {
    private val frame = NeonFrame(ctx.resources.displayMetrics.density, 19f).apply { fill = 0x59000000 }
    private val bell = ImageView(ctx).apply { setImageResource(R.drawable.ic_bell) }
    private val badge = label(ctx, 11f, Color.BLACK).apply {
        typeface = Typeface.DEFAULT_BOLD
        gravity = Gravity.CENTER
        minWidth = ctx.px(19f)
        setPadding(ctx.px(5f), 0, ctx.px(5f), 0)
    }
    private val latest = label(ctx, 13f)
    private var palette = Palette.DEFAULT
    private var count = 0

    init {
        gravity = Gravity.CENTER_VERTICAL
        background = frame
        setPadding(ctx.px(12f), ctx.px(7f), ctx.px(14f), ctx.px(7f))
        addView(bell, LayoutParams(ctx.px(20f), ctx.px(20f)))
        addView(badge, LayoutParams(LayoutParams.WRAP_CONTENT, ctx.px(19f)).apply { leftMargin = ctx.px(6f) })
        addView(latest, LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.WRAP_CONTENT).apply { leftMargin = ctx.px(9f) })
        isClickable = true
        foreground = RippleDrawable(ColorStateList.valueOf(0x22FFFFFF), null, GradientDrawable().apply {
            setColor(Color.WHITE); cornerRadius = ctx.px(19f).toFloat()
        })
    }

    fun setMaxTextWidth(px: Int) {
        latest.maxWidth = px
    }

    fun set(notes: List<Note>) {
        count = notes.size
        badge.text = if (count > 99) "99+" else count.toString()
        badge.visibility = if (count > 0) VISIBLE else GONE
        val n = notes.firstOrNull()
        latest.text = n?.let { listOf(it.app, it.summary.ifBlank { it.body }).filter { s -> s.isNotBlank() }.joinToString(" · ") }
            ?: context.getString(R.string.no_notifications)
        latest.alpha = if (n != null) 0.92f else 0.5f
        restyle()
    }

    fun setPalette(p: Palette) {
        palette = p
        restyle()
    }

    private fun restyle() {
        frame.color = palette.primary
        frame.edge = if (count > 0) 1f else 0.45f
        bell.imageTintList = ColorStateList.valueOf(if (count > 0) mix(palette.primary, Color.WHITE, 0.2f)
            else withAlpha(Color.WHITE, 0.5f))
        badge.background = GradientDrawable().apply { setColor(palette.secondary); cornerRadius = context.px(10f).toFloat() }
        latest.setTextColor(mix(Color.WHITE, palette.primary, 0.15f))
    }
}

/** A notification card: icon, app and time, summary and body; swipe sideways or tap ✕ to clear. */
class NoteCard(ctx: Context, var note: Note, private val onDismiss: (NoteCard) -> Unit) : FrameLayout(ctx) {
    private val frame = NeonFrame(ctx.resources.displayMetrics.density, 16f).apply { fill = 0x66000000 }
    private val accent = View(ctx)
    val icon = iconView(ctx, 40f)
    private val meta = label(ctx, 11.5f)
    private val summary = label(ctx, 15f, lines = 2).apply { typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL) }
    private val body = label(ctx, 13.5f, lines = 3)
    private val close = ImageView(ctx).apply {
        setImageResource(R.drawable.ic_close)
        val p = ctx.px(9f)
        setPadding(p, p, p, p)
        background = RippleDrawable(ColorStateList.valueOf(0x33FFFFFF), null, null)
        contentDescription = ctx.getString(R.string.clear)
    }
    private var expanded = false
    private val slop = ViewConfiguration.get(ctx).scaledTouchSlop
    private var downX = 0f
    private var downY = 0f
    private var dragging = false
    private var palette = Palette.DEFAULT

    init {
        background = frame
        val row = LinearLayout(ctx).apply { gravity = Gravity.TOP }
        val text = LinearLayout(ctx).apply { orientation = LinearLayout.VERTICAL }
        text.addView(meta)
        text.addView(summary)
        text.addView(body)
        row.addView(icon, LinearLayout.LayoutParams(ctx.px(40f), ctx.px(40f)).apply { topMargin = ctx.px(2f) })
        row.addView(text, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
            leftMargin = ctx.px(12f)
        })
        row.addView(close, LinearLayout.LayoutParams(ctx.px(36f), ctx.px(36f)))
        row.setPadding(ctx.px(16f), ctx.px(12f), ctx.px(6f), ctx.px(12f))
        addView(row)
        addView(accent, LayoutParams(ctx.px(3f), LayoutParams.MATCH_PARENT).apply {
            topMargin = ctx.px(14f); bottomMargin = ctx.px(14f); leftMargin = ctx.px(5f)
        })
        close.setOnClickListener { dismissAnimated(1f) }
        setOnClickListener {
            expanded = !expanded
            body.maxLines = if (expanded) 14 else 3
            summary.maxLines = if (expanded) 6 else 2
        }
        bind(note)
    }

    fun bind(n: Note) {
        note = n
        meta.text = listOf(n.app, whenText(context, n.time)).filter { it.isNotBlank() }.joinToString("  ·  ")
        summary.text = n.summary
        summary.visibility = if (n.summary.isBlank()) GONE else VISIBLE
        body.text = n.body
        body.visibility = if (n.body.isBlank()) GONE else VISIBLE
        restyle()
    }

    fun setPalette(p: Palette) {
        palette = p
        restyle()
    }

    private fun restyle() {
        val c = if (note.critical) CRITICAL else palette.primary
        frame.color = c
        frame.edge = 0.7f
        accent.background = GradientDrawable().apply { setColor(c); cornerRadius = context.px(2f).toFloat() }
        meta.setTextColor(withAlpha(mix(c, Color.WHITE, 0.25f), 0.9f))
        body.setTextColor(withAlpha(Color.WHITE, 0.72f))
        close.imageTintList = ColorStateList.valueOf(withAlpha(Color.WHITE, 0.6f))
        if (icon.drawable == null || icon.imageTintList != null) setIcon(icon, null, palette)
    }

    fun dismissAnimated(direction: Float) {
        isEnabled = false
        animate().translationX(direction * width).alpha(0f).setDuration(220).withEndAction { onDismiss(this) }.start()
    }

    override fun onInterceptTouchEvent(e: MotionEvent): Boolean {
        when (e.actionMasked) {
            MotionEvent.ACTION_DOWN -> { downX = e.rawX; downY = e.rawY; dragging = false }
            MotionEvent.ACTION_MOVE -> if (startDrag(e)) return true
        }
        return false
    }

    private fun startDrag(e: MotionEvent): Boolean {
        val dx = e.rawX - downX
        val dy = e.rawY - downY
        if (!dragging && abs(dx) > slop && abs(dx) > abs(dy) * 1.3f) {
            dragging = true
            parent?.requestDisallowInterceptTouchEvent(true)
        }
        return dragging
    }

    override fun onTouchEvent(e: MotionEvent): Boolean {
        if (!isEnabled) return true
        when (e.actionMasked) {
            MotionEvent.ACTION_DOWN -> { downX = e.rawX; downY = e.rawY; dragging = false; isPressed = true }
            MotionEvent.ACTION_MOVE -> if (startDrag(e)) {
                isPressed = false
                val dx = e.rawX - downX
                translationX = dx
                alpha = 1f - min(1f, abs(dx) / width.coerceAtLeast(1))
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                isPressed = false
                if (dragging) {
                    if (e.actionMasked == MotionEvent.ACTION_UP && abs(translationX) > width * 0.3f) {
                        dismissAnimated(if (translationX > 0) 1f else -1f)
                    } else {
                        animate().translationX(0f).alpha(1f).setDuration(180).start()
                    }
                } else if (e.actionMasked == MotionEvent.ACTION_UP) {
                    performClick()
                }
                dragging = false
            }
        }
        return true
    }

    override fun performClick(): Boolean = super.performClick()
}

/** Pops up at the top for a few seconds when a notification arrives. */
class NotificationToast(ctx: Context, private val onOpen: () -> Unit) : FrameLayout(ctx) {
    private val ui = Handler(Looper.getMainLooper())
    private val frame = NeonFrame(ctx.resources.displayMetrics.density, 20f, glowStrength = 1.5f).apply { fill = 0xE60A0A14.toInt() }
    val icon = iconView(ctx, 44f)
    private val meta = label(ctx, 11.5f)
    private val summary = label(ctx, 16f, lines = 2).apply { typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL) }
    private val body = label(ctx, 13.5f, lines = 2)
    private var palette = Palette.DEFAULT
    private var note: Note? = null
    private val hide = Runnable { hide() }
    /** Shown (true) or hidden: the dashboard hides the chip under it meanwhile. */
    var onShownChanged: ((Boolean) -> Unit)? = null

    init {
        background = frame
        visibility = GONE
        val row = LinearLayout(ctx).apply { gravity = Gravity.CENTER_VERTICAL }
        val text = LinearLayout(ctx).apply { orientation = LinearLayout.VERTICAL }
        text.addView(meta)
        text.addView(summary)
        text.addView(body)
        row.addView(icon, LinearLayout.LayoutParams(ctx.px(44f), ctx.px(44f)))
        row.addView(text, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
            leftMargin = ctx.px(14f)
        })
        row.setPadding(ctx.px(16f), ctx.px(14f), ctx.px(18f), ctx.px(14f))
        addView(row)
        setOnClickListener { hide(); onOpen() }
    }

    fun show(n: Note, bmp: Bitmap?) {
        note = n
        meta.text = n.app.ifBlank { context.getString(R.string.notifications) }
        summary.text = n.summary.ifBlank { n.body }
        body.text = if (n.summary.isBlank()) "" else n.body
        body.visibility = if (body.text.isNullOrBlank()) GONE else VISIBLE
        setIcon(icon, bmp, palette)
        restyle()
        ui.removeCallbacks(hide)
        if (visibility != VISIBLE) {
            visibility = VISIBLE
            alpha = 0f
            translationY = -context.px(24f).toFloat()
            onShownChanged?.invoke(true)
        }
        animate().cancel()
        animate().alpha(1f).translationY(0f).setDuration(260).setInterpolator(DecelerateInterpolator()).start()
        ui.postDelayed(hide, if (n.critical) 12_000L else 6_000L)
    }

    fun setIconIfShowing(id: String, bmp: Bitmap) {
        if (visibility == VISIBLE && note?.icon == id) setIcon(icon, bmp, palette)
    }

    fun hideIf(gone: Set<Long>) {
        if (note?.id in gone) hide()
    }

    fun hide() {
        ui.removeCallbacks(hide)
        if (visibility != VISIBLE) return
        animate().cancel()
        onShownChanged?.invoke(false)
        animate().alpha(0f).translationY(-context.px(16f).toFloat()).setDuration(200)
            .withEndAction { visibility = GONE }.start()
    }

    fun setPalette(p: Palette) {
        palette = p
        restyle()
    }

    private fun restyle() {
        val c = if (note?.critical == true) CRITICAL else palette.primary
        frame.color = c
        meta.setTextColor(mix(c, Color.WHITE, 0.25f))
        body.setTextColor(withAlpha(Color.WHITE, 0.75f))
        if (icon.imageTintList != null) icon.imageTintList = ColorStateList.valueOf(withAlpha(palette.primary, 0.8f))
    }
}

/** The list: slides in from the right over a dimmed dashboard. */
class NotificationPanel(
    ctx: Context,
    private val icons: Map<String, Bitmap>,
    private val onDismiss: (Long) -> Unit,
    private val onClearAll: () -> Unit,
) : FrameLayout(ctx) {
    private val scrim = View(ctx).apply { setBackgroundColor(0x99000000.toInt()) }
    private val sheetFrame = NeonFrame(ctx.resources.displayMetrics.density, 26f).apply { fill = 0xE6070710.toInt() }
    private val sheet = LinearLayout(ctx).apply { orientation = LinearLayout.VERTICAL }
    private val title = label(ctx, 13f).apply {
        letterSpacing = 0.22f
        typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
    }
    private val clearAll = label(ctx, 13f).apply {
        text = ctx.getString(R.string.clear_all)
        gravity = Gravity.CENTER
        setPadding(ctx.px(16f), ctx.px(8f), ctx.px(16f), ctx.px(8f))
        isClickable = true
    }
    private val list = LinearLayout(ctx).apply { orientation = LinearLayout.VERTICAL }
    private val scroll = ScrollView(ctx).apply { isVerticalScrollBarEnabled = false; overScrollMode = OVER_SCROLL_NEVER }
    private val empty = label(ctx, 15f, lines = 3).apply {
        text = ctx.getString(R.string.no_notifications)
        gravity = Gravity.CENTER
        alpha = 0.55f
    }
    private val cards = LinkedHashMap<Long, NoteCard>()
    private var palette = Palette.DEFAULT
    private var opened = false
    val isOpen get() = opened
    var onOpenChanged: ((Boolean) -> Unit)? = null

    init {
        visibility = GONE
        addView(scrim, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT))
        scrim.setOnClickListener { close() }
        sheet.background = sheetFrame
        sheet.setPadding(ctx.px(18f), ctx.px(18f), ctx.px(18f), ctx.px(10f))
        sheet.isClickable = true  // taps on the sheet don't close it
        val header = LinearLayout(ctx).apply { gravity = Gravity.CENTER_VERTICAL }
        header.addView(title, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        header.addView(clearAll)
        sheet.addView(header, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT).apply { bottomMargin = ctx.px(12f) })
        scroll.addView(list)
        val body = FrameLayout(ctx)
        body.addView(scroll)
        body.addView(empty, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT))
        sheet.addView(body, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f))
        addView(sheet, LayoutParams(ctx.px(420f), LayoutParams.MATCH_PARENT, Gravity.END).apply {
            setMargins(ctx.px(12f), ctx.px(12f), ctx.px(12f), ctx.px(12f))
        })
        clearAll.setOnClickListener { onClearAll() }
    }

    override fun onSizeChanged(w: Int, h: Int, ow: Int, oh: Int) {
        super.onSizeChanged(w, h, ow, oh)
        val want = min(context.px(440f), (w * 0.62f).toInt())
        val lp = sheet.layoutParams as LayoutParams
        if (lp.width != want) post { lp.width = want; sheet.layoutParams = lp }
    }

    fun setNotes(notes: List<Note>) {
        val ids = notes.map { it.id }.toSet()
        for (id in cards.keys.filter { it !in ids }) {
            val card = cards.remove(id) ?: continue
            if (card.alpha > 0.05f && isOpen) {
                card.animate().alpha(0f).setDuration(180).withEndAction { list.removeView(card) }.start()
            } else {
                list.removeView(card)
            }
        }
        for ((i, n) in notes.withIndex()) {
            val card = cards[n.id]
            if (card != null) {
                card.bind(n)
                val at = list.indexOfChild(card)
                if (at != i && at >= 0) {  // updated on the computer: it moved up
                    list.removeViewAt(at)
                    list.addView(card, i.coerceAtMost(list.childCount))
                }
                continue
            }
            val c = NoteCard(context, n) { gone ->
                cards.remove(gone.note.id)
                list.removeView(gone)
                onDismiss(gone.note.id)
                refreshHeader()
            }
            c.setPalette(palette)
            icons[n.icon]?.let { setIcon(c.icon, it, palette) }
            cards[n.id] = c
            list.addView(c, i.coerceAtMost(list.childCount), LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply {
                bottomMargin = context.px(10f)
            })
        }
        refreshHeader()
    }

    private fun refreshHeader() {
        val n = cards.size
        title.text = context.getString(R.string.notifications).uppercase() + if (n > 0) "  ·  $n" else ""
        empty.visibility = if (n == 0) VISIBLE else GONE
        clearAll.visibility = if (n == 0) INVISIBLE else VISIBLE
    }

    fun setIcon(id: String, bmp: Bitmap) {
        for (c in cards.values) if (c.note.icon == id) setIcon(c.icon, bmp, palette)
    }

    fun setPalette(p: Palette) {
        palette = p
        sheetFrame.color = p.primary
        title.setTextColor(p.primary)
        title.setShadowLayer(context.px(8f).toFloat(), 0f, 0f, withAlpha(p.primary, 0.7f))
        clearAll.setTextColor(mix(p.secondary, Color.WHITE, 0.3f))
        clearAll.background = GradientDrawable().apply {
            setStroke(context.px(1.2f), withAlpha(p.secondary, 0.7f))
            setColor(withAlpha(p.secondary, 0.1f))
            cornerRadius = context.px(18f).toFloat()
        }
        for (c in cards.values) c.setPalette(p)
    }

    fun open() {
        if (opened) return
        opened = true
        onOpenChanged?.invoke(true)
        for (c in cards.values) c.bind(c.note)  // fresh "5 min ago"
        visibility = VISIBLE
        scroll.scrollTo(0, 0)
        scrim.alpha = 0f
        scrim.animate().alpha(1f).setDuration(200).start()
        sheet.translationX = sheet.width.toFloat().coerceAtLeast(context.px(300f).toFloat())
        sheet.animate().translationX(0f).setDuration(260).setInterpolator(DecelerateInterpolator()).start()
    }

    fun close() {
        if (!opened) return
        opened = false
        onOpenChanged?.invoke(false)
        scrim.animate().alpha(0f).setDuration(200).start()
        sheet.animate().translationX(sheet.width.toFloat() + context.px(24f)).setDuration(220)
            .withEndAction { if (!opened) visibility = GONE }.start()
    }
}
