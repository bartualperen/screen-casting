package dev.screencasting.client

import android.animation.ValueAnimator
import android.graphics.Bitmap
import android.graphics.Color
import android.view.animation.DecelerateInterpolator
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * The dashboard's colours: two neon accents and a dark tinted background, taken from the
 * cover that is playing (or the player's icon). Without a colourful picture: cyan and magenta.
 */
data class Palette(val primary: Int, val secondary: Int, val bgStart: Int, val bgEnd: Int) {
    companion object {
        val DEFAULT = Palette(
            primary = Color.rgb(0, 229, 255),
            secondary = Color.rgb(255, 43, 214),
            bgStart = Color.rgb(6, 8, 20),
            bgEnd = Color.rgb(22, 8, 34),
        )

        private const val BINS = 36  // 10° hue buckets
        private const val SAMPLE = 32

        /** Picks the two strongest saturated hues of a picture and turns them into neon. */
        fun from(src: Bitmap): Palette {
            val small = Bitmap.createScaledBitmap(src, SAMPLE, SAMPLE, true)
            val px = IntArray(SAMPLE * SAMPLE)
            small.getPixels(px, 0, SAMPLE, 0, 0, SAMPLE, SAMPLE)
            if (small !== src) small.recycle()
            val weight = FloatArray(BINS)
            val hueX = FloatArray(BINS)  // hue as a vector, so 355° and 5° average to 0°
            val hueY = FloatArray(BINS)
            val sat = FloatArray(BINS)
            val hsv = FloatArray(3)
            var total = 0f
            for (p in px) {
                if (Color.alpha(p) < 128) continue
                Color.colorToHSV(p, hsv)
                val s = hsv[1]
                val v = hsv[2]
                if (s < 0.22f || v < 0.18f) continue  // greys and shadows carry no hue
                val w = s * s * (0.35f + v)
                val b = (hsv[0] / (360f / BINS)).toInt().coerceIn(0, BINS - 1)
                val rad = Math.toRadians(hsv[0].toDouble())
                weight[b] += w
                hueX[b] += (kotlin.math.cos(rad) * w).toFloat()
                hueY[b] += (kotlin.math.sin(rad) * w).toFloat()
                sat[b] += s * w
                total += w
            }
            if (total < px.size * 0.015f) return DEFAULT  // black & white cover
            // smooth over neighbours: a peak is a hue family, not one bucket
            val smooth = FloatArray(BINS) { i ->
                weight[(i + BINS - 1) % BINS] * 0.5f + weight[i] + weight[(i + 1) % BINS] * 0.5f
            }
            val first = smooth.indices.maxBy { smooth[it] }
            val second = smooth.indices
                .filter { binDistance(it, first) >= 5 && smooth[it] >= smooth[first] * 0.12f }
                .maxByOrNull { smooth[it] }

            fun hueOf(b: Int): Float {
                var x = 0f
                var y = 0f
                for (k in -1..1) {
                    val i = (b + k + BINS) % BINS
                    x += hueX[i]; y += hueY[i]
                }
                val h = Math.toDegrees(kotlin.math.atan2(y.toDouble(), x.toDouble())).toFloat()
                return (h + 360f) % 360f
            }
            fun satOf(b: Int) = if (weight[b] > 0f) sat[b] / weight[b] else 0.8f

            val h1 = hueOf(first)
            val h2 = if (second != null) hueOf(second) else (h1 + 40f) % 360f
            val primary = neon(h1, satOf(first))
            val secondary = neon(h2, if (second != null) satOf(second) else 0.8f)
            return Palette(
                primary = primary,
                secondary = secondary,
                bgStart = Color.HSVToColor(floatArrayOf(h1, 0.62f, 0.10f)),
                bgEnd = Color.HSVToColor(floatArrayOf(h2, 0.55f, 0.15f)),
            )
        }

        private fun binDistance(a: Int, b: Int): Int {
            val d = abs(a - b)
            return min(d, BINS - d)
        }

        /** A bright, saturated version of a hue that stays readable on a dark background:
         *  deep blues and violets get lighter (less saturated) until they glow enough. */
        fun neon(hue: Float, saturation: Float): Int {
            var s = saturation.coerceIn(0.72f, 1f)
            var c = Color.HSVToColor(floatArrayOf(hue, s, 1f))
            while (luminance(c) < 0.42f && s > 0.35f) {
                s -= 0.05f
                c = Color.HSVToColor(floatArrayOf(hue, s, 1f))
            }
            return c
        }
    }
}

/** Relative luminance (0..1) without needing API 24's Color.luminance(int). */
fun luminance(c: Int): Float {
    fun ch(v: Int): Double {
        val x = v / 255.0
        return if (x <= 0.03928) x / 12.92 else Math.pow((x + 0.055) / 1.055, 2.4)
    }
    return (0.2126 * ch(Color.red(c)) + 0.7152 * ch(Color.green(c)) + 0.0722 * ch(Color.blue(c))).toFloat()
}

/** Linear blend of two colours, alpha included (t = 0 gives a, 1 gives b). */
fun mix(a: Int, b: Int, t: Float): Int {
    val u = t.coerceIn(0f, 1f)
    fun ch(x: Int, y: Int) = (x + (y - x) * u).roundToInt()
    return Color.argb(ch(Color.alpha(a), Color.alpha(b)), ch(Color.red(a), Color.red(b)),
        ch(Color.green(a), Color.green(b)), ch(Color.blue(a), Color.blue(b)))
}

fun withAlpha(c: Int, alpha: Float): Int = (c and 0x00FFFFFF) or ((alpha.coerceIn(0f, 1f) * 255).roundToInt() shl 24)

fun lerp(a: Palette, b: Palette, t: Float) = Palette(
    mix(a.primary, b.primary, t), mix(a.secondary, b.secondary, t), mix(a.bgStart, b.bgStart, t), mix(a.bgEnd, b.bgEnd, t))

/** The current palette; views listen and repaint while it fades from one cover's colours to the next. */
class NeonTheme {
    var palette = Palette.DEFAULT
        private set
    private var target = Palette.DEFAULT
    private val watchers = mutableListOf<(Palette) -> Unit>()
    private var anim: ValueAnimator? = null

    fun listen(l: (Palette) -> Unit) {
        watchers += l
        l(palette)
    }

    fun animateTo(next: Palette, durationMs: Long = 1200) {
        if (next == target) return
        target = next
        anim?.cancel()
        val from = palette
        anim = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = durationMs
            interpolator = DecelerateInterpolator()
            addUpdateListener {
                palette = lerp(from, next, it.animatedValue as Float)
                for (l in watchers) l(palette)
            }
            start()
        }
    }
}

/** Soft, blurred copy of a picture for the background (box blur on a small copy: cheap, no
 *  RenderScript / RenderEffect needed). */
fun blurredBackdrop(src: Bitmap, size: Int = 48, radius: Int = 5, passes: Int = 3): Bitmap {
    val bmp = Bitmap.createScaledBitmap(src, size, size, true).copy(Bitmap.Config.ARGB_8888, true)
    val px = IntArray(size * size)
    bmp.getPixels(px, 0, size, 0, 0, size, size)
    val tmp = IntArray(px.size)
    repeat(passes) {
        boxBlur(px, tmp, size, size, radius, horizontal = true)
        boxBlur(tmp, px, size, size, radius, horizontal = false)
    }
    bmp.setPixels(px, 0, size, 0, 0, size, size)
    return bmp
}

private fun boxBlur(src: IntArray, dst: IntArray, w: Int, h: Int, r: Int, horizontal: Boolean) {
    val lines = if (horizontal) h else w
    val len = if (horizontal) w else h
    for (line in 0 until lines) {
        for (i in 0 until len) {
            var a = 0; var rr = 0; var g = 0; var b = 0; var n = 0
            for (k in max(0, i - r)..min(len - 1, i + r)) {
                val p = if (horizontal) src[line * w + k] else src[k * w + line]
                a += p ushr 24; rr += (p shr 16) and 0xff; g += (p shr 8) and 0xff; b += p and 0xff
                n++
            }
            val out = ((a / n) shl 24) or ((rr / n) shl 16) or ((g / n) shl 8) or (b / n)
            if (horizontal) dst[line * w + i] = out else dst[i * w + line] = out
        }
    }
}
