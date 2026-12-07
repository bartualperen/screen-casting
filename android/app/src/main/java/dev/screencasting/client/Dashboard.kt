package dev.screencasting.client

import android.content.Context
import android.graphics.Bitmap
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.View
import android.view.animation.AccelerateDecelerateInterpolator
import android.widget.FrameLayout
import android.widget.LinearLayout
import org.json.JSONObject
import kotlin.math.min
import kotlin.random.Random

/**
 * The whole screen: a backdrop in the colours of what plays, notifications and the battery at
 * the top, the neon clock with the date and the weather, the notes (Nextcloud Deck) beside it
 * (under it in portrait), and now playing (or, until a computer connects, the connection box).
 */
class Dashboard(context: Context, private val onControl: (String, Any?) -> Unit) : FrameLayout(context) {
    val theme = NeonTheme()
    private val ui = Handler(Looper.getMainLooper())
    private val dp = context.resources.displayMetrics.density
    private val backdrop = AmbientBackground(context)
    private val content = LinearLayout(context)
    private val topBar = FrameLayout(context)
    private val chip = NotificationChip(context)
    val battery = BatteryView(context).apply { visibility = GONE }
    private val clock = NeonClock(context)
    private val middle = LinearLayout(context)
    private val left = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
    private val notesPanel = NotesPanel(context) { action, value -> onControl(action, value) }
    private val editor = NoteEditor(context,
        { card, stack, title, desc -> if (card == null) notesPanel.create(stack, title, desc) else notesPanel.edit(card, stack, title, desc) },
        { notesPanel.done(it) }, { notesPanel.delete(it) })
    private val boardPicker = BoardPicker(context) { notesPanel.pickBoard(it) }
    private var notesWanted = false
    private var compact = false
    private var overlayOpen = false
    private val bottom = FrameLayout(context)
    private val nowPlaying = NowPlayingCard(context, onControl)
    private val noteIcons = HashMap<String, Bitmap>()
    private val panel = NotificationPanel(context, noteIcons, ::dismiss, ::clearAll)
    private val toast = NotificationToast(context) { panel.open() }
    private var waiting: View? = null
    private var notes = listOf<Note>()
    private val seen = HashSet<Long>()
    private var notesEnabled = false
    private var connected = false
    /** The notification list, the note editor or the board list opened (true) or all closed:
     *  back should close them. */
    var onPanelChanged: ((Boolean) -> Unit)? = null

    companion object {
        private const val DRIFT_EVERY_MS = 60_000L
        private const val TOAST_IF_NEWER_THAN_MS = 120_000L
    }

    init {
        addView(backdrop, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT))
        content.orientation = LinearLayout.VERTICAL
        topBar.addView(chip, LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.WRAP_CONTENT,
            Gravity.START or Gravity.CENTER_VERTICAL))
        topBar.addView(battery, LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.WRAP_CONTENT,
            Gravity.END or Gravity.CENTER_VERTICAL))
        topBar.minimumHeight = (40 * dp).toInt()
        // the top bar and the clock on the left, the notes beside them from the top (landscape)
        // or under them (portrait)
        left.addView(topBar, LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT))
        left.addView(clock, LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, 0, 1f))
        middle.addView(left, LinearLayout.LayoutParams(0, LayoutParams.MATCH_PARENT, 1f))
        middle.addView(notesPanel, LinearLayout.LayoutParams((340 * dp).toInt(), LayoutParams.MATCH_PARENT))
        notesPanel.visibility = GONE
        content.addView(middle, LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, 0, 1f))
        bottom.addView(nowPlaying, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT))
        content.addView(bottom, LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT))
        addView(content, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT))
        // the toast opens where the chip is, as if the chip grew into it
        addView(toast, LayoutParams((520 * dp).toInt(), LayoutParams.WRAP_CONTENT, Gravity.TOP or Gravity.START))
        addView(panel, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT))
        addView(boardPicker, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT))
        addView(editor, LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT))

        chip.setOnClickListener { panel.open() }
        panel.onOpenChanged = { open ->
            if (open) toast.hide()
            overlayChanged()
        }
        editor.onOpenChanged = { overlayChanged() }
        boardPicker.onOpenChanged = { overlayChanged() }
        notesPanel.onEdit = { card, stack -> editor.open(card, stack, notesPanel.stacks, compact) }
        notesPanel.onPickBoard = { boardPicker.open(notesPanel.boards, notesPanel.boardId) }
        toast.onShownChanged = { shown ->
            chip.animate().alpha(if (shown) 0f else 1f).setDuration(if (shown) 120 else 250).start()
        }
        nowPlaying.onArtChanged = { bmp, kind -> followArt(bmp, kind) }
        theme.listen { p ->
            backdrop.setPalette(p)
            clock.setPalette(p)
            battery.setPalette(p)
            chip.setPalette(p)
            nowPlaying.setPalette(p)
            toast.setPalette(p)
            panel.setPalette(p)
            notesPanel.setPalette(p)
            editor.setPalette(p)
            boardPicker.setPalette(p)
        }
        chip.set(notes)
        setConnected(false)
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        ui.postDelayed(drift, DRIFT_EVERY_MS)
    }

    override fun onDetachedFromWindow() {
        ui.removeCallbacks(drift)
        super.onDetachedFromWindow()
    }

    override fun onSizeChanged(w: Int, h: Int, ow: Int, oh: Int) {
        super.onSizeChanged(w, h, ow, oh)
        post { fitTo(w, h) }
    }

    /** Phones in landscape get a tighter layout than tablets. */
    private fun fitTo(w: Int, h: Int) {
        val hDp = h / dp
        val wDp = w / dp
        compact = hDp < 440
        val narrow = wDp < 760  // portrait (large screens may ignore the landscape request)
        val cover = min(hDp * if (compact) 0.30f else 0.31f, wDp * 0.3f).toInt().coerceIn(92, 220)
        nowPlaying.setSizes(cover, compact, narrow)
        val ph = ((if (compact) 18 else 30) * dp).toInt()
        val pv = ((if (compact) 10 else 20) * dp).toInt()
        content.setPadding(ph, pv, ph, pv)
        // the notes: a column beside the clock, or a band under it in portrait
        middle.orientation = if (narrow) LinearLayout.VERTICAL else LinearLayout.HORIZONTAL
        left.layoutParams = if (narrow) LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, 0, 1f)
            else LinearLayout.LayoutParams(0, LayoutParams.MATCH_PARENT, 1f)
        val gap = ((if (compact) 10 else 14) * dp).toInt()
        val notesW = if (narrow || !notesWanted) 0 else (w * 0.36f).toInt().coerceIn((250 * dp).toInt(), (420 * dp).toInt())
        notesPanel.layoutParams = if (narrow) {
            LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, (h * 0.3f).toInt().coerceIn((170 * dp).toInt(), (380 * dp).toInt())).apply {
                topMargin = gap / 2; bottomMargin = gap
            }
        } else {
            LinearLayout.LayoutParams(notesW, LayoutParams.MATCH_PARENT).apply {
                leftMargin = gap; bottomMargin = gap
            }
        }
        // the chip shares the left column with the battery
        val leftW = w - 2 * ph - (if (notesW > 0) notesW + gap else 0)
        chip.setMaxTextWidth((leftW - 170 * dp).toInt().coerceIn((120 * dp).toInt(), (w * 0.45f).toInt()))
        notesPanel.setCompact(compact, narrow)

        (toast.layoutParams as LayoutParams).apply {
            width = min((540 * dp).toInt(), (w * 0.72f).toInt())
            leftMargin = ph
            topMargin = pv
        }
        toast.requestLayout()
    }

    /** The connection box shown instead of now playing until a computer is connected. */
    fun setWaitingView(v: View) {
        waiting?.let { bottom.removeView(it) }
        waiting = v
        bottom.addView(v, LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.WRAP_CONTENT, Gravity.CENTER))
        v.visibility = if (connected) GONE else VISIBLE
    }

    fun setConnected(c: Boolean) {
        connected = c
        nowPlaying.visibility = if (c) VISIBLE else GONE
        waiting?.visibility = if (c) GONE else VISIBLE
        if (!c) {
            panel.close()
            editor.close()
            boardPicker.close()
            notesWanted = false
            clock.setWeather(null)
            toast.hide()
            notes = emptyList()
            notesEnabled = false
            chip.set(notes)
            panel.setNotes(notes)
            nowPlaying.update(JSONObject())  // nothing playing: default colours
        }
        chip.visibility = if (c && notesEnabled) VISIBLE else GONE
        notesPanel.visibility = if (c && notesWanted) VISIBLE else GONE
    }

    /** Nextcloud Deck notes from the computer (hidden when it has them off). */
    fun onDeck(j: JSONObject) {
        val st = DeckState.parse(j)
        if (st.enabled != notesWanted) post { fitTo(width, height) }
        notesWanted = st.enabled
        if (st.enabled) notesPanel.setState(st)
        else { editor.close(); boardPicker.close() }
        notesPanel.visibility = if (connected && notesWanted) VISIBLE else GONE
    }

    fun onWeather(j: JSONObject) = clock.setWeather(WeatherInfo.parse(j))

    private fun overlayChanged() {
        val open = panel.isOpen || editor.isOpen || boardPicker.isOpen
        if (open != overlayOpen) {
            overlayOpen = open
            onPanelChanged?.invoke(open)
        }
    }

    fun onRemote(state: JSONObject) = nowPlaying.update(state)

    fun onArt(id: String, bmp: Bitmap) {
        if (id.startsWith("n")) {  // a notification icon (covers have hex ids)
            noteIcons[id] = bmp
            panel.setIcon(id, bmp)
            toast.setIconIfShowing(id, bmp)
        } else {
            nowPlaying.setArt(id, bmp)
        }
    }

    fun onNotifications(j: JSONObject) {
        notesEnabled = j.optBoolean("enabled", true)
        val arr = j.optJSONArray("items")
        val before = notes.map { it.id }.toSet()
        notes = if (arr == null) emptyList() else (0 until arr.length()).map { Note.parse(arr.getJSONObject(it)) }
        val ids = notes.map { it.id }.toSet()
        val now = System.currentTimeMillis()
        val fresh = notes.filter { it.id !in seen && now - it.time < TOAST_IF_NEWER_THAN_MS }
        seen += ids
        noteIcons.keys.retainAll(notes.map { it.icon }.toSet())
        chip.set(notes)
        chip.visibility = if (connected && notesEnabled) VISIBLE else GONE
        panel.setNotes(notes)
        toast.hideIf(before - ids)
        val newest = fresh.firstOrNull()
        if (newest != null && notesEnabled && !panel.isOpen) toast.show(newest, noteIcons[newest.icon])
    }

    private fun dismiss(id: Long) {
        notes = notes.filter { it.id != id }
        chip.set(notes)
        toast.hideIf(setOf(id))
        onControl("dismiss", id)
    }

    private fun clearAll() {
        onControl("dismiss_all", null)
        toast.hide()
        notes = emptyList()
        chip.set(notes)
        panel.setNotes(notes)
        ui.postDelayed({ panel.close() }, 350)
    }

    /** Back closes the editor, the board list or the notification list first. */
    fun onBack(): Boolean {
        when {
            editor.isOpen -> editor.close()
            boardPicker.isOpen -> boardPicker.close()
            panel.isOpen -> panel.close()
            else -> return false
        }
        return true
    }

    private fun followArt(bmp: Bitmap?, kind: String) {
        if (bmp == null) {
            theme.animateTo(Palette.DEFAULT)
            backdrop.setBackdrop(null)
            return
        }
        theme.animateTo(Palette.from(bmp))
        // an app icon is no picture to spread over the screen; its colours are enough
        backdrop.setBackdrop(if (kind == "cover") blurredBackdrop(bmp) else null)
    }

    /** The screen is mostly static: shift it a little every minute (OLED burn-in). */
    private val drift = object : Runnable {
        override fun run() {
            val r = 10 * dp
            content.animate().translationX((Random.nextFloat() - 0.5f) * 2 * r)
                .translationY((Random.nextFloat() - 0.5f) * 2 * r)
                .setDuration(2000).setInterpolator(AccelerateDecelerateInterpolator()).start()
            backdrop.glowShiftX = (Random.nextFloat() - 0.5f) * 80 * dp
            backdrop.glowShiftY = (Random.nextFloat() - 0.5f) * 60 * dp
            ui.postDelayed(this, DRIFT_EVERY_MS)
        }
    }
}
