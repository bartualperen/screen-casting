package dev.screencasting.client

import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorFilter
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.RectF
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.os.SystemClock
import android.text.InputType
import android.text.TextUtils
import android.text.format.DateUtils
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.animation.DecelerateInterpolator
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.HorizontalScrollView
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONObject
import java.util.Calendar
import kotlin.math.max
import kotlin.math.min

// ---- the notes from Nextcloud Deck (host/screencasting/deck.py) --------------------------------

data class DeckLabel(val title: String, val color: Int)

data class DeckCard(
    val id: Long, val title: String, val desc: String, val due: Long, val done: Boolean,
    val labels: List<DeckLabel>, val pending: Boolean = false,
)

data class DeckStack(val id: Long, val title: String, val cards: List<DeckCard>)

data class DeckBoard(val id: Long, val title: String, val color: Int?)

data class DeckState(
    val enabled: Boolean, val connected: Boolean, val error: String,
    val boards: List<DeckBoard>, val board: Long, val stacks: List<DeckStack>, val ack: Int,
) {
    companion object {
        val NONE = DeckState(false, false, "", emptyList(), 0, emptyList(), 0)

        fun color(hex: String?): Int? {
            if (hex == null || hex.length != 6) return null
            return try { Color.parseColor("#$hex") } catch (_: IllegalArgumentException) { null }
        }

        fun parse(j: JSONObject): DeckState {
            if (!j.optBoolean("enabled", false)) return NONE
            val boards = j.optJSONArray("boards")?.let { a ->
                (0 until a.length()).map { a.getJSONObject(it) }.map {
                    DeckBoard(it.optLong("id"), it.optString("title"), color(it.optString("color")))
                }
            } ?: emptyList()
            val stacks = j.optJSONArray("stacks")?.let { a ->
                (0 until a.length()).map { a.getJSONObject(it) }.map { s ->
                    val cards = s.optJSONArray("cards")?.let { ca ->
                        (0 until ca.length()).map { ca.getJSONObject(it) }.map { c ->
                            val labels = c.optJSONArray("labels")?.let { la ->
                                (0 until la.length()).map { la.getJSONObject(it) }.mapNotNull { l ->
                                    color(l.optString("c"))?.let { col -> DeckLabel(l.optString("t"), col) }
                                }
                            } ?: emptyList()
                            DeckCard(c.optLong("id"), c.optString("title"), c.optString("desc"), c.optLong("due"),
                                c.optBoolean("done"), labels)
                        }
                    } ?: emptyList()
                    DeckStack(s.optLong("id"), s.optString("title"), cards)
                }
            } ?: emptyList()
            return DeckState(true, j.optBoolean("connected"), j.optString("error"), boards, j.optLong("board"),
                stacks, j.optInt("ack"))
        }
    }
}

private fun Context.px(v: Float) = (v * resources.displayMetrics.density).toInt()

private fun label(ctx: Context, size: Float, color: Int = Color.WHITE, lines: Int = 1) = TextView(ctx).apply {
    textSize = size
    setTextColor(color)
    maxLines = lines
    ellipsize = TextUtils.TruncateAt.END
}

private val OVERDUE = Color.rgb(255, 84, 112)
private val DANGER = Color.rgb(255, 72, 104)

/** Markdown checkboxes and markup -> what a small note can show. */
fun previewText(desc: String): String = desc.lineSequence()
    .map { it.trimEnd() }
    .map { l ->
        l.replace(Regex("^\\s*[-*] \\[ \\]\\s*"), "☐ ")
            .replace(Regex("^\\s*[-*] \\[[xX]\\]\\s*"), "☑ ")
            .replace(Regex("^\\s*#{1,6}\\s+"), "")
            .replace(Regex("^\\s*[-*]\\s+"), "• ")
            .replace("**", "").replace("__", "")
    }
    .filter { it.isNotBlank() }
    .joinToString("\n")

private fun dueText(ctx: Context, due: Long): String {
    val cal = Calendar.getInstance().apply { timeInMillis = due }
    val midnight = cal.get(Calendar.HOUR_OF_DAY) == 0 && cal.get(Calendar.MINUTE) == 0
    val thisYear = Calendar.getInstance().get(Calendar.YEAR) == cal.get(Calendar.YEAR)
    var flags = DateUtils.FORMAT_SHOW_DATE or DateUtils.FORMAT_ABBREV_MONTH or
        (if (thisYear) DateUtils.FORMAT_NO_YEAR else DateUtils.FORMAT_SHOW_YEAR)
    if (!midnight) flags = flags or DateUtils.FORMAT_SHOW_TIME
    return when {
        DateUtils.isToday(due) -> ctx.getString(R.string.today) +
            if (midnight) "" else " " + DateUtils.formatDateTime(ctx, due, DateUtils.FORMAT_SHOW_TIME)
        else -> DateUtils.formatDateTime(ctx, due, flags)
    }
}

// ---- one note ------------------------------------------------------------------------------------

/** The paper of a note: dark glass tinted with the note's colour, a bright strip on top. */
private class NotePaper(private val dp: Float) : Drawable() {
    var accent = Palette.DEFAULT.primary
        set(v) { field = v; invalidateSelf() }
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)
    private val r = RectF()

    override fun draw(c: Canvas) {
        val b = bounds
        val rad = 12 * dp
        r.set(b.left + 0.5f * dp, b.top + 0.5f * dp, b.right - 0.5f * dp, b.bottom - 0.5f * dp)
        p.style = Paint.Style.FILL
        p.color = withAlpha(mix(Color.rgb(10, 10, 20), accent, 0.17f), 0.8f)
        c.drawRoundRect(r, rad, rad, p)
        p.style = Paint.Style.STROKE
        p.strokeWidth = 1f * dp
        p.color = withAlpha(accent, 0.32f)
        c.drawRoundRect(r, rad, rad, p)
        // the strip: a short glowing line along the top edge
        p.strokeCap = Paint.Cap.ROUND
        val y = b.top + 3.5f * dp
        for ((w, a) in listOf(6f to 0.18f, 2.4f to 0.95f)) {
            p.strokeWidth = w * dp
            p.color = withAlpha(accent, a)
            c.drawLine(b.left + 14 * dp, y, b.left + min(b.width() * 0.45f, 70 * dp), y, p)
        }
    }

    override fun setAlpha(alpha: Int) {}
    override fun setColorFilter(colorFilter: ColorFilter?) {}
    @Deprecated("Deprecated in Java")
    override fun getOpacity() = PixelFormat.TRANSLUCENT
}

/** Small coloured dots for the labels. */
private class LabelDots(ctx: Context) : View(ctx) {
    private val dp = ctx.resources.displayMetrics.density
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)
    var colors: List<Int> = emptyList()
        set(v) { field = v.take(5); requestLayout(); invalidate() }

    override fun onMeasure(w: Int, h: Int) {
        setMeasuredDimension(if (colors.isEmpty()) 0 else (colors.size * 11 * dp).toInt(), (12 * dp).toInt())
    }

    override fun onDraw(c: Canvas) {
        for ((i, col) in colors.withIndex()) {
            val cx = (i * 11 + 5.5f) * dp
            p.color = withAlpha(col, 0.3f)
            c.drawCircle(cx, height / 2f, 5f * dp, p)
            p.color = col
            c.drawCircle(cx, height / 2f, 3.2f * dp, p)
        }
    }
}

class StickyNote(
    ctx: Context,
    private val onOpen: (DeckCard) -> Unit,
    private val onDone: (StickyNote) -> Unit,
) : FrameLayout(ctx) {
    var card = DeckCard(0, "", "", 0, false, emptyList())
        private set
    private val paper = NotePaper(ctx.resources.displayMetrics.density)
    private val title = label(ctx, 14f, lines = 5).apply { typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL) }
    private val desc = label(ctx, 12.5f, lines = 5)
    private val due = label(ctx, 11f)
    private val dots = LabelDots(ctx)
    private val footer = LinearLayout(ctx).apply { gravity = Gravity.CENTER_VERTICAL }
    private val check = ImageView(ctx)
    private var palette = Palette.DEFAULT

    init {
        background = paper
        val col = LinearLayout(ctx).apply { orientation = LinearLayout.VERTICAL }
        col.addView(title, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT).apply { rightMargin = ctx.px(22f) })
        col.addView(desc, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT).apply { topMargin = ctx.px(4f) })
        footer.addView(due)
        footer.addView(View(ctx), LinearLayout.LayoutParams(0, 1, 1f))
        footer.addView(dots)
        col.addView(footer, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT).apply { topMargin = ctx.px(7f) })
        col.setPadding(ctx.px(12f), ctx.px(13f), ctx.px(10f), ctx.px(10f))
        addView(col, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT))
        check.setImageResource(R.drawable.ic_check)
        val cp = ctx.px(7f)
        check.setPadding(cp, cp, cp, cp)
        check.contentDescription = ctx.getString(R.string.note_done)
        addView(check, LayoutParams(ctx.px(32f), ctx.px(32f), Gravity.TOP or Gravity.END).apply {
            topMargin = ctx.px(4f); rightMargin = ctx.px(3f)
        })
        check.setOnClickListener { finish() }
        isClickable = true
        foreground = RippleDrawable(ColorStateList.valueOf(0x22FFFFFF), null, GradientDrawable().apply {
            setColor(Color.WHITE); cornerRadius = ctx.px(12f).toFloat()
        })
        setOnClickListener { if (!card.pending) onOpen(card) }
    }

    fun setPalette(p: Palette) {
        palette = p
        restyle()
    }

    fun bind(c: DeckCard) {
        card = c
        title.text = c.title
        val preview = previewText(c.desc)
        desc.text = preview
        desc.visibility = if (preview.isBlank()) GONE else VISIBLE
        due.text = if (c.due > 0) dueText(context, c.due) else ""
        due.visibility = if (c.due > 0) VISIBLE else GONE
        dots.colors = c.labels.map { it.color }
        footer.visibility = if (c.due > 0 || c.labels.isNotEmpty()) VISIBLE else GONE
        alpha = if (c.pending) 0.55f else 1f
        check.visibility = if (c.pending) INVISIBLE else VISIBLE
        restyle()
    }

    private fun restyle() {
        val accent = card.labels.firstOrNull()?.color?.let { Palette.neon(hue(it), 0.8f) } ?: palette.primary
        paper.accent = accent
        title.setTextColor(if (card.done) withAlpha(Color.WHITE, 0.5f) else Color.WHITE)
        title.paintFlags = if (card.done) title.paintFlags or Paint.STRIKE_THRU_TEXT_FLAG
            else title.paintFlags and Paint.STRIKE_THRU_TEXT_FLAG.inv()
        desc.setTextColor(withAlpha(mix(Color.WHITE, accent, 0.12f), 0.68f))
        val overdue = card.due in 1 until System.currentTimeMillis() && !card.done
        val dc = if (overdue) OVERDUE else mix(accent, Color.WHITE, 0.35f)
        due.setTextColor(dc)
        due.background = GradientDrawable().apply {
            setColor(withAlpha(dc, 0.14f)); cornerRadius = context.px(8f).toFloat()
        }
        due.setPadding(context.px(7f), context.px(1.5f), context.px(7f), context.px(1.5f))
        check.background = GradientDrawable().apply {
            shape = GradientDrawable.OVAL
            setStroke(context.px(1.3f), withAlpha(accent, 0.55f))
            setColor(withAlpha(accent, 0.08f))
        }
        check.imageTintList = ColorStateList.valueOf(withAlpha(mix(accent, Color.WHITE, 0.4f), 0.55f))
    }

    /** ✓: the note glows up and goes (archived in Deck). */
    private fun finish() {
        if (card.pending || !isEnabled) return
        isEnabled = false
        check.imageTintList = ColorStateList.valueOf(Color.WHITE)
        check.background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(paper.accent) }
        animate().alpha(0f).scaleX(0.9f).scaleY(0.9f).setStartDelay(220).setDuration(240)
            .withEndAction { onDone(this) }.start()
    }

    private fun hue(c: Int): Float {
        val hsv = FloatArray(3)
        Color.colorToHSV(c, hsv)
        return hsv[0]
    }
}

/** Columns of notes, each note going to the shortest column (like a board of sticky notes). */
class MasonryLayout(ctx: Context) : ViewGroup(ctx) {
    var minColumnPx = ctx.px(130f)
    private val gap = ctx.px(8f)
    private val xs = HashMap<View, Int>()
    private val ys = HashMap<View, Int>()

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val w = MeasureSpec.getSize(widthMeasureSpec)
        val cols = max(1, (w + gap) / (minColumnPx + gap))
        val cw = (w - gap * (cols - 1)) / cols
        val heights = IntArray(cols)
        xs.clear(); ys.clear()
        for (i in 0 until childCount) {
            val v = getChildAt(i)
            if (v.visibility == GONE) continue
            v.measure(MeasureSpec.makeMeasureSpec(cw, MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(0, MeasureSpec.UNSPECIFIED))
            val col = heights.indices.minBy { heights[it] }
            xs[v] = col * (cw + gap)
            ys[v] = heights[col]
            heights[col] += v.measuredHeight + gap
        }
        setMeasuredDimension(w, max(0, (heights.maxOrNull() ?: 0) - gap))
    }

    override fun onLayout(changed: Boolean, l: Int, t: Int, r: Int, b: Int) {
        for (i in 0 until childCount) {
            val v = getChildAt(i)
            val x = xs[v] ?: continue
            val y = ys[v] ?: continue
            v.layout(x, y, x + v.measuredWidth, y + v.measuredHeight)
        }
    }
}

// ---- the panel on the dashboard -----------------------------------------------------------------

/**
 * The notes of one Deck board: the board's name (tap to pick another), its stacks as tabs, the
 * cards of the chosen stack as small notes, and + for a new one. Changes show at once and go to
 * the computer, which applies them in Deck; until it confirms (ack), its older states are held back.
 */
class NotesPanel(ctx: Context, private val onAction: (String, JSONObject) -> Unit) : LinearLayout(ctx) {
    private val prefs = ctx.getSharedPreferences("ui", Context.MODE_PRIVATE)
    private val frame = NeonFrame(ctx.resources.displayMetrics.density, 20f).apply { fill = 0x52000000 }
    private val heading = label(ctx, 11f).apply {
        letterSpacing = 0.2f
        typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        text = ctx.getString(R.string.notes).uppercase()
    }
    private val boardName = label(ctx, 12.5f).apply {
        setPadding(ctx.px(10f), ctx.px(4f), ctx.px(10f), ctx.px(4f))
        isClickable = true
    }
    private val add = ImageView(ctx).apply {
        setImageResource(R.drawable.ic_add)
        val p = ctx.px(7f)
        setPadding(p, p, p, p)
        contentDescription = ctx.getString(R.string.note_add)
    }
    private val header = LinearLayout(ctx).apply { gravity = Gravity.CENTER_VERTICAL }
    private val tabs = LinearLayout(ctx).apply { gravity = Gravity.CENTER_VERTICAL }
    private val tabScroll = HorizontalScrollView(ctx).apply {
        isHorizontalScrollBarEnabled = false
        overScrollMode = OVER_SCROLL_NEVER
        addView(tabs)
    }
    private val grid = MasonryLayout(ctx)
    private val scroll = ScrollView(ctx).apply {
        isVerticalScrollBarEnabled = false
        overScrollMode = OVER_SCROLL_NEVER
        addView(grid)
    }
    private val empty = label(ctx, 13f, lines = 5).apply {
        gravity = Gravity.CENTER
        alpha = 0.6f
        setPadding(ctx.px(12f), 0, ctx.px(12f), 0)
    }
    private val message = label(ctx, 11.5f, OVERDUE, lines = 2)
    private val notes = HashMap<Long, StickyNote>()
    private var palette = Palette.DEFAULT
    private var state = DeckState.NONE
    private var held: DeckState? = null
    // grows across restarts too, so it stays above what the computer last confirmed
    private var seq = (System.currentTimeMillis() / 1000 - 1_700_000_000L).toInt()
    private var sentAt = 0L
    private var localId = -1L
    var stackId = 0L
        private set

    /** Open the editor: a card, or null for a new note in the given stack. */
    var onEdit: ((DeckCard?, Long) -> Unit)? = null
    var onPickBoard: (() -> Unit)? = null

    val stacks get() = state.stacks
    val boards get() = state.boards
    val boardId get() = state.board
    val usable get() = state.enabled

    companion object {
        private const val HOLD_MS = 8000L
    }

    init {
        orientation = VERTICAL
        background = frame
        setPadding(ctx.px(14f), ctx.px(10f), ctx.px(12f), ctx.px(12f))
        header.addView(heading)
        header.addView(boardName, LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.WRAP_CONTENT).apply {
            leftMargin = ctx.px(6f)
        })
        header.addView(View(ctx), LayoutParams(0, 1, 1f))
        header.addView(add, LayoutParams(ctx.px(34f), ctx.px(34f)))
        addView(header, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT))
        addView(tabScroll, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT).apply {
            topMargin = ctx.px(6f)
        })
        val body = FrameLayout(ctx)
        body.addView(scroll, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))
        body.addView(empty, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))
        addView(body, LayoutParams(LayoutParams.MATCH_PARENT, 0, 1f).apply { topMargin = ctx.px(8f) })
        addView(message, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT).apply { topMargin = ctx.px(6f) })
        message.visibility = GONE
        add.setOnClickListener { if (state.connected && stackId != 0L) onEdit?.invoke(null, stackId) }
        boardName.setOnClickListener { if (state.boards.size > 1) onPickBoard?.invoke() }
        render()
    }

    /** Phones: smaller columns, and the stacks go into the header row (no heading) to leave
     *  room for the notes. */
    fun setCompact(compact: Boolean, narrow: Boolean) {
        grid.minColumnPx = context.px(if (compact || narrow) 118f else 132f)
        grid.requestLayout()
        val inHeader = tabScroll.parent === header
        if (compact != inHeader) {
            (tabScroll.parent as? ViewGroup)?.removeView(tabScroll)
            if (compact) {
                header.addView(tabScroll, 2, LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f).apply { leftMargin = context.px(6f) })
                header.getChildAt(3).visibility = GONE  // the spacer: the tabs take the room
            } else {
                header.getChildAt(2).visibility = VISIBLE
                addView(tabScroll, 1, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT).apply {
                    topMargin = context.px(6f)
                })
            }
        }
        heading.visibility = if (compact) GONE else VISIBLE
        setPadding(context.px(if (compact) 10f else 14f), context.px(if (compact) 8f else 10f),
            context.px(if (compact) 8f else 12f), context.px(if (compact) 8f else 12f))
        renderTabs()
    }

    fun setState(s: DeckState) {
        if (s.ack < seq && SystemClock.uptimeMillis() - sentAt < HOLD_MS && sentAt != 0L) {
            held = s  // the computer hasn't seen our latest change yet: keep showing it
            if (s.error.isNotEmpty()) showMessage(s.error)
            return
        }
        held = null
        state = s
        render()
        showMessage(s.error)
    }

    fun setPalette(p: Palette) {
        palette = p
        frame.color = p.primary
        heading.setTextColor(p.primary)
        heading.setShadowLayer(context.px(8f).toFloat(), 0f, 0f, withAlpha(p.primary, 0.7f))
        add.imageTintList = ColorStateList.valueOf(Color.WHITE)
        add.background = LayeredRing(context, p.secondary)
        renderTabs()
        styleBoard()
        for (n in notes.values) n.setPalette(p)
    }

    private fun styleBoard() {
        val b = state.boards.firstOrNull { it.id == state.board }
        boardName.setTextColor(mix(palette.primary, Color.WHITE, 0.55f))
        boardName.text = (b?.title ?: "") + if (state.boards.size > 1) "  ▾" else ""
        boardName.background = if (state.boards.size > 1) GradientDrawable().apply {
            setColor(withAlpha(palette.primary, 0.1f)); cornerRadius = context.px(12f).toFloat()
        } else null
        val dot = b?.color
        boardName.setCompoundDrawablesRelativeWithIntrinsicBounds(if (dot != null) GradientDrawable().apply {
            shape = GradientDrawable.OVAL; setColor(dot); setSize(context.px(8f), context.px(8f))
        } else null, null, null, null)
        boardName.compoundDrawablePadding = context.px(7f)
        boardName.visibility = if (b == null || (heading.visibility == GONE && state.boards.size < 2)) GONE else VISIBLE
    }

    private fun showMessage(text: String) {
        message.text = text
        message.visibility = if (text.isBlank()) GONE else VISIBLE
    }

    private fun render() {
        val stacks = state.stacks
        val saved = prefs.getLong("deck_stack_${state.board}", 0L)
        stackId = when {
            stacks.any { it.id == stackId } -> stackId
            stacks.any { it.id == saved } -> saved
            else -> stacks.firstOrNull()?.id ?: 0L
        }
        styleBoard()
        renderTabs()
        add.visibility = if (state.connected && stackId != 0L) VISIBLE else GONE
        val cards = stacks.firstOrNull { it.id == stackId }?.cards ?: emptyList()
        val ids = cards.map { it.id }.toSet()
        for (id in notes.keys.filter { it !in ids }) notes.remove(id)?.let { grid.removeView(it) }
        for ((i, c) in cards.withIndex()) {
            val v = notes.getOrPut(c.id) {
                StickyNote(context, { card -> onEdit?.invoke(card, stackId) }, ::finished)
            }
            v.bind(c)
            v.setPalette(palette)
            if (v.parent == null) grid.addView(v, i.coerceAtMost(grid.childCount))
            else if (grid.indexOfChild(v) != i) {
                grid.removeView(v)
                grid.addView(v, i.coerceAtMost(grid.childCount))
            }
        }
        empty.text = when {
            !state.connected -> context.getString(R.string.notes_not_connected)
            state.boards.isEmpty() -> if (state.error.isBlank()) context.getString(R.string.notes_no_boards) else ""
            cards.isEmpty() -> context.getString(R.string.notes_empty)
            else -> ""
        }
        empty.visibility = if (empty.text.isNullOrBlank()) GONE else VISIBLE
    }

    private fun renderTabs() {
        tabs.removeAllViews()
        val stacks = state.stacks
        tabScroll.visibility = if (stacks.size > 1) VISIBLE else if (tabScroll.parent === header) INVISIBLE else GONE
        for (s in stacks) {
            val selected = s.id == stackId
            val chip = label(context, 12f).apply {
                text = if (s.cards.isEmpty()) s.title else "${s.title}  ${s.cards.size}"
                setPadding(context.px(11f), context.px(4f), context.px(11f), context.px(4f))
                setTextColor(if (selected) Color.WHITE else withAlpha(mix(palette.primary, Color.WHITE, 0.5f), 0.75f))
                background = GradientDrawable().apply {
                    cornerRadius = context.px(13f).toFloat()
                    if (selected) {
                        setColor(withAlpha(palette.primary, 0.28f))
                        setStroke(context.px(1.2f), withAlpha(palette.primary, 0.85f))
                    } else {
                        setStroke(context.px(1f), withAlpha(palette.primary, 0.25f))
                    }
                }
                setOnClickListener { selectStack(s.id) }
            }
            tabs.addView(chip, LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.WRAP_CONTENT).apply {
                rightMargin = context.px(6f)
            })
        }
    }

    private fun selectStack(id: Long) {
        if (id == stackId) return
        stackId = id
        prefs.edit().putLong("deck_stack_${state.board}", id).apply()
        scroll.scrollTo(0, 0)
        render()
    }

    // ---- changes --------------------------------------------------------------------------
    private fun send(action: String, v: JSONObject) {
        seq += 1
        sentAt = SystemClock.uptimeMillis()
        onAction(action, v.put("seq", seq))
        showMessage("")
        postDelayed({ releaseHeld() }, HOLD_MS + 50)
    }

    private fun local(change: (List<DeckStack>) -> List<DeckStack>) {
        state = state.copy(stacks = change(state.stacks))
        render()
    }

    fun create(stack: Long, title: String, desc: String) {
        send("deck_add", JSONObject().put("stack", stack).put("title", title).put("desc", desc))
        val card = DeckCard(localId--, title, desc, 0, false, emptyList(), pending = true)
        local { ss -> ss.map { if (it.id == stack) it.copy(cards = listOf(card) + it.cards) else it } }
        if (stack != stackId) selectStack(stack)
        scroll.smoothScrollTo(0, 0)
    }

    fun edit(card: DeckCard, stack: Long, title: String, desc: String) {
        val from = state.stacks.firstOrNull { s -> s.cards.any { it.id == card.id } }?.id ?: stack
        if (title == card.title && desc == card.desc && from == stack) return
        send("deck_edit", JSONObject().put("card", card.id).put("stack", stack).put("title", title).put("desc", desc))
        val changed = card.copy(title = title, desc = desc)
        local { ss ->
            ss.map { s ->
                when {
                    from == stack && s.id == stack -> s.copy(cards = s.cards.map { if (it.id == card.id) changed else it })
                    s.id == from -> s.copy(cards = s.cards.filter { it.id != card.id })
                    s.id == stack -> s.copy(cards = listOf(changed) + s.cards)
                    else -> s
                }
            }
        }
    }

    fun done(card: DeckCard) = remove(card, "deck_done")

    fun delete(card: DeckCard) = remove(card, "deck_delete")

    private fun remove(card: DeckCard, action: String) {
        send(action, JSONObject().put("card", card.id))
        local { ss -> ss.map { s -> s.copy(cards = s.cards.filter { it.id != card.id }) } }
    }

    private fun finished(v: StickyNote) = done(v.card)

    fun pickBoard(id: Long) {
        if (id == state.board) return
        send("deck_board", JSONObject().put("board", id))
        state = state.copy(board = id, stacks = emptyList())
        notes.clear()
        grid.removeAllViews()
        render()
    }

    /** The host's state that was held back, once nothing is in flight any more. */
    fun releaseHeld() {
        val h = held ?: return
        if (SystemClock.uptimeMillis() - sentAt >= HOLD_MS) {
            held = null
            state = h
            render()
        }
    }
}

/** The + button: a small glowing ring. */
private class LayeredRing(ctx: Context, private val color: Int) : Drawable() {
    private val dp = ctx.resources.displayMetrics.density
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)

    override fun draw(c: Canvas) {
        val cx = bounds.exactCenterX()
        val cy = bounds.exactCenterY()
        val r = min(bounds.width(), bounds.height()) / 2f - 3 * dp
        p.style = Paint.Style.FILL
        p.color = withAlpha(color, 0.22f)
        c.drawCircle(cx, cy, r, p)
        p.style = Paint.Style.STROKE
        p.strokeWidth = 5 * dp
        p.color = withAlpha(color, 0.14f)
        c.drawCircle(cx, cy, r, p)
        p.strokeWidth = 1.4f * dp
        p.color = mix(color, Color.WHITE, 0.3f)
        c.drawCircle(cx, cy, r, p)
    }

    override fun setAlpha(alpha: Int) {}
    override fun setColorFilter(colorFilter: ColorFilter?) {}
    @Deprecated("Deprecated in Java")
    override fun getOpacity() = PixelFormat.TRANSLUCENT
}

// ---- sheets over the dashboard ------------------------------------------------------------------

/** A dimmed screen with a glass sheet near the top (where the keyboard doesn't cover it). */
open class Sheet(ctx: Context) : FrameLayout(ctx) {
    private val scrim = View(ctx).apply { setBackgroundColor(0xA6000000.toInt()) }
    protected val frame = NeonFrame(ctx.resources.displayMetrics.density, 22f, glowStrength = 1.4f).apply {
        fill = 0xF20A0A14.toInt()
    }
    protected val sheet = LinearLayout(ctx).apply { orientation = LinearLayout.VERTICAL }
    protected var sheetPalette = Palette.DEFAULT
    var isOpen = false
        private set
    var onOpenChanged: ((Boolean) -> Unit)? = null

    init {
        visibility = GONE
        addView(scrim, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT))
        scrim.setOnClickListener { close() }
        sheet.background = frame
        sheet.isClickable = true
        sheet.isFocusableInTouchMode = true  // takes the focus off the text fields
        sheet.setPadding(ctx.px(18f), ctx.px(16f), ctx.px(18f), ctx.px(14f))
        addView(sheet, LayoutParams(ctx.px(560f), LayoutParams.WRAP_CONTENT, Gravity.TOP or Gravity.CENTER_HORIZONTAL).apply {
            topMargin = ctx.px(14f)
        })
    }

    override fun onSizeChanged(w: Int, h: Int, ow: Int, oh: Int) {
        super.onSizeChanged(w, h, ow, oh)
        val want = min(context.px(560f), (w * 0.94f).toInt())
        val lp = sheet.layoutParams as LayoutParams
        if (lp.width != want) post { lp.width = want; sheet.layoutParams = lp }
    }

    open fun setPalette(p: Palette) {
        sheetPalette = p
        frame.color = p.primary
    }

    protected fun show() {
        if (!isOpen) {
            isOpen = true
            onOpenChanged?.invoke(true)
        }
        visibility = VISIBLE
        scrim.alpha = 0f
        scrim.animate().alpha(1f).setDuration(180).start()
        sheet.alpha = 0f
        sheet.translationY = -context.px(20f).toFloat()
        sheet.animate().alpha(1f).translationY(0f).setDuration(220).setInterpolator(DecelerateInterpolator()).start()
    }

    open fun close() {
        if (!isOpen) return
        isOpen = false
        hideKeyboard()
        onOpenChanged?.invoke(false)
        scrim.animate().alpha(0f).setDuration(160).start()
        sheet.animate().alpha(0f).translationY(-context.px(14f).toFloat()).setDuration(160)
            .withEndAction { if (!isOpen) visibility = GONE }.start()
    }

    protected fun hideKeyboard() {
        val imm = context.getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager
        imm.hideSoftInputFromWindow(windowToken, 0)
    }

    protected fun heading(text: String) = label(context, 12f).apply {
        this.text = text.uppercase()
        letterSpacing = 0.2f
        typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
    }

    protected fun button(text: String, filled: Boolean, color: Int) = label(context, 14f).apply {
        this.text = text
        gravity = Gravity.CENTER
        setPadding(context.px(16f), context.px(8f), context.px(16f), context.px(8f))
        isClickable = true
        setTextColor(if (filled) Color.WHITE else mix(color, Color.WHITE, 0.35f))
        background = GradientDrawable().apply {
            cornerRadius = context.px(18f).toFloat()
            if (filled) setColor(withAlpha(color, 0.55f)) else setColor(withAlpha(color, 0.08f))
            setStroke(context.px(1.2f), withAlpha(color, if (filled) 0.95f else 0.6f))
        }
    }
}

/** Write a new note or change one: title, details, the stack it is in; done and delete. */
class NoteEditor(
    ctx: Context,
    private val onSave: (card: DeckCard?, stack: Long, title: String, desc: String) -> Unit,
    private val onDone: (DeckCard) -> Unit,
    private val onDelete: (DeckCard) -> Unit,
) : Sheet(ctx) {
    private val title = heading("")
    private val titleInput = input(18f, ctx.getString(R.string.note_title_hint)).apply {
        inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_CAP_SENTENCES
        imeOptions = EditorInfo.IME_ACTION_DONE or EditorInfo.IME_FLAG_NO_EXTRACT_UI or EditorInfo.IME_FLAG_NO_FULLSCREEN
        setHorizontallyScrolling(false)
        maxLines = 3
        typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
    }
    private val descInput = input(15f, ctx.getString(R.string.note_desc_hint)).apply {
        inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE or InputType.TYPE_TEXT_FLAG_CAP_SENTENCES
        imeOptions = EditorInfo.IME_FLAG_NO_EXTRACT_UI or EditorInfo.IME_FLAG_NO_FULLSCREEN
        minLines = 2
        maxLines = 6
        gravity = Gravity.TOP or Gravity.START
    }
    private val stackRow = LinearLayout(ctx).apply { gravity = Gravity.CENTER_VERTICAL }
    private val stackScroll = HorizontalScrollView(ctx).apply {
        isHorizontalScrollBarEnabled = false
        addView(stackRow)
    }
    private val buttons = LinearLayout(ctx).apply { gravity = Gravity.CENTER_VERTICAL }
    private var card: DeckCard? = null
    private var stack = 0L
    private var stacks = listOf<DeckStack>()
    private var confirmDelete = false

    init {
        sheet.addView(title)
        sheet.addView(stackScroll, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT).apply { topMargin = ctx.px(8f) })
        sheet.addView(titleInput, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT).apply { topMargin = ctx.px(10f) })
        sheet.addView(descInput, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT).apply { topMargin = ctx.px(8f) })
        sheet.addView(buttons, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT).apply { topMargin = ctx.px(12f) })
        titleInput.setOnEditorActionListener { _, id, _ ->
            if (id == EditorInfo.IME_ACTION_DONE) { save(); true } else false
        }
    }

    private fun input(size: Float, hint: String) = EditText(context).apply {
        textSize = size
        this.hint = hint
        setTextColor(Color.WHITE)
        setHintTextColor(withAlpha(Color.WHITE, 0.35f))
        setPadding(context.px(12f), context.px(9f), context.px(12f), context.px(9f))
    }

    /** card == null: a new note in [inStack]. */
    fun open(card: DeckCard?, inStack: Long, all: List<DeckStack>, compact: Boolean) {
        this.card = card
        stack = all.firstOrNull { s -> card != null && s.cards.any { it.id == card.id } }?.id ?: inStack
        stacks = all
        confirmDelete = false
        title.text = context.getString(if (card == null) R.string.note_new else R.string.note_edit).uppercase()
        titleInput.setText(card?.title ?: "")
        titleInput.setSelection(titleInput.text.length)
        descInput.setText(card?.desc ?: "")
        descInput.maxLines = if (compact) 3 else 6
        descInput.minLines = if (compact) 1 else 2
        renderStacks()
        renderButtons()
        restyle()
        show()
        if (card == null) {  // a new note: straight to typing; an existing one is mostly read
            titleInput.requestFocus()
            postDelayed({
                val imm = context.getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager
                imm.showSoftInput(titleInput, InputMethodManager.SHOW_IMPLICIT)
            }, 180)
        } else {
            titleInput.clearFocus()
            sheet.requestFocus()
        }
    }

    private fun renderStacks() {
        stackRow.removeAllViews()
        stackScroll.visibility = if (stacks.size > 1) VISIBLE else GONE
        for (s in stacks) {
            val selected = s.id == stack
            stackRow.addView(label(context, 12.5f).apply {
                text = s.title
                setPadding(context.px(12f), context.px(5f), context.px(12f), context.px(5f))
                setTextColor(if (selected) Color.WHITE else withAlpha(mix(sheetPalette.primary, Color.WHITE, 0.5f), 0.75f))
                background = GradientDrawable().apply {
                    cornerRadius = context.px(14f).toFloat()
                    if (selected) {
                        setColor(withAlpha(sheetPalette.primary, 0.3f))
                        setStroke(context.px(1.2f), sheetPalette.primary)
                    } else setStroke(context.px(1f), withAlpha(sheetPalette.primary, 0.3f))
                }
                setOnClickListener { stack = s.id; renderStacks() }
            }, LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply {
                rightMargin = context.px(6f)
            })
        }
    }

    private fun renderButtons() {
        buttons.removeAllViews()
        val c = card
        val lp = { LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply {
            rightMargin = context.px(8f)
        } }
        if (c != null) {
            buttons.addView(button(context.getString(if (confirmDelete) R.string.note_delete_confirm else R.string.note_delete),
                confirmDelete, DANGER).apply {
                setOnClickListener {
                    if (confirmDelete) { close(); onDelete(c) }
                    else { confirmDelete = true; renderButtons(); postDelayed({ if (confirmDelete) { confirmDelete = false; renderButtons() } }, 3500) }
                }
            }, lp())
            buttons.addView(button(context.getString(R.string.note_done), false, sheetPalette.secondary).apply {
                setOnClickListener { close(); onDone(c) }
            }, lp())
        }
        buttons.addView(View(context), LinearLayout.LayoutParams(0, 1, 1f))
        buttons.addView(button(context.getString(R.string.note_cancel), false, sheetPalette.primary).apply {
            setOnClickListener { close() }
        }, lp())
        buttons.addView(button(context.getString(R.string.note_save), true, sheetPalette.primary).apply {
            setOnClickListener { save() }
        }, LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT))
    }

    private fun restyle() {
        title.setTextColor(sheetPalette.primary)
        title.setShadowLayer(context.px(8f).toFloat(), 0f, 0f, withAlpha(sheetPalette.primary, 0.7f))
        for (e in listOf(titleInput, descInput)) {
            e.background = GradientDrawable().apply {
                cornerRadius = context.px(10f).toFloat()
                setColor(0x1AFFFFFF)
                setStroke(context.px(1f), withAlpha(sheetPalette.primary, 0.35f))
            }
            e.highlightColor = withAlpha(sheetPalette.primary, 0.4f)
        }
    }

    override fun setPalette(p: Palette) {
        super.setPalette(p)
        if (isOpen) { renderStacks(); renderButtons(); restyle() }
    }

    private fun save() {
        if (!isOpen) return  // Enter on a hardware keyboard can ask twice
        val t = titleInput.text.toString().trim()
        if (t.isEmpty()) {
            titleInput.requestFocus()
            return
        }
        val d = descInput.text.toString().trim()
        close()
        onSave(card, stack, t, d)
    }
}

/** Pick the Deck board shown on the dashboard. */
class BoardPicker(ctx: Context, private val onPick: (Long) -> Unit) : Sheet(ctx) {
    private val list = LinearLayout(ctx).apply { orientation = LinearLayout.VERTICAL }
    private val title = heading(ctx.getString(R.string.boards))

    init {
        sheet.addView(title)
        sheet.addView(ScrollView(ctx).apply { addView(list) }, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply { topMargin = ctx.px(10f) })
    }

    fun open(boards: List<DeckBoard>, current: Long) {
        title.setTextColor(sheetPalette.primary)
        list.removeAllViews()
        for (b in boards) {
            val selected = b.id == current
            list.addView(label(context, 16f).apply {
                text = b.title
                setPadding(context.px(14f), context.px(11f), context.px(14f), context.px(11f))
                setTextColor(if (selected) Color.WHITE else withAlpha(Color.WHITE, 0.8f))
                background = GradientDrawable().apply {
                    cornerRadius = context.px(12f).toFloat()
                    setColor(if (selected) withAlpha(sheetPalette.primary, 0.25f) else 0x0DFFFFFF)
                    if (selected) setStroke(context.px(1.2f), sheetPalette.primary)
                }
                val dot = b.color ?: sheetPalette.primary
                setCompoundDrawablesRelativeWithIntrinsicBounds(GradientDrawable().apply {
                    shape = GradientDrawable.OVAL; setColor(dot); setSize(context.px(10f), context.px(10f))
                }, null, null, null)
                compoundDrawablePadding = context.px(12f)
                setOnClickListener { close(); onPick(b.id) }
            }, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply {
                bottomMargin = context.px(6f)
            })
        }
        show()
    }
}
