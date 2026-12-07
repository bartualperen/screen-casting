package dev.screencasting.client

import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import android.graphics.Region
import android.os.Build
import org.json.JSONObject

/** The weather on the computer's side (host/screencasting/weather.py, Open-Meteo). */
data class WeatherInfo(
    val place: String,
    val temp: Double,
    val feels: Double?,
    val code: Int,
    val day: Boolean,
    val wind: Double?,
    val rain: Int,
    val rainToday: Int,
    val high: Double?,
    val low: Double?,
) {
    enum class Glyph { SUN, MOON, PARTLY_SUN, PARTLY_MOON, CLOUD, FOG, DRIZZLE, RAIN, SLEET, SNOW, THUNDER, WIND, DROP }

    /** The picture for the WMO weather code. */
    val glyph: Glyph
        get() = when (code) {
            0 -> if (day) Glyph.SUN else Glyph.MOON
            1, 2 -> if (day) Glyph.PARTLY_SUN else Glyph.PARTLY_MOON
            3 -> Glyph.CLOUD
            45, 48 -> Glyph.FOG
            51, 53, 55 -> Glyph.DRIZZLE
            56, 57, 66, 67 -> Glyph.SLEET
            61, 63, 65, 80, 81, 82 -> Glyph.RAIN
            71, 73, 75, 77, 85, 86 -> Glyph.SNOW
            95, 96, 99 -> Glyph.THUNDER
            else -> Glyph.CLOUD
        }

    /** Words for the WMO weather code. */
    val conditionRes: Int
        get() = when (code) {
            0 -> if (day) R.string.wx_sunny else R.string.wx_clear
            1 -> R.string.wx_mostly_clear
            2 -> R.string.wx_partly_cloudy
            3 -> R.string.wx_cloudy
            45, 48 -> R.string.wx_fog
            51, 53, 55 -> R.string.wx_drizzle
            56, 57, 66, 67 -> R.string.wx_freezing_rain
            61 -> R.string.wx_light_rain
            63 -> R.string.wx_rain
            65 -> R.string.wx_heavy_rain
            80, 81 -> R.string.wx_showers
            82 -> R.string.wx_heavy_rain
            71 -> R.string.wx_light_snow
            73, 77 -> R.string.wx_snow
            75 -> R.string.wx_heavy_snow
            85, 86 -> R.string.wx_snow_showers
            95 -> R.string.wx_thunder
            96, 99 -> R.string.wx_hail
            else -> R.string.wx_cloudy
        }

    companion object {
        /** null when the computer has the weather off (or has none yet). */
        fun parse(j: JSONObject): WeatherInfo? {
            if (!j.optBoolean("enabled", true)) return null
            fun num(k: String): Double? = if (j.has(k) && !j.isNull(k)) j.optDouble(k).takeIf { !it.isNaN() } else null
            val temp = num("temp") ?: return null
            return WeatherInfo(j.optString("place"), temp, num("feels"), j.optInt("code"), j.optBoolean("day", true),
                num("wind"), j.optInt("rain"), j.optInt("rain_today"), num("high"), num("low"))
        }
    }
}

/**
 * Line drawings of the weather, made for the neon look: strokes only, drawn with whatever
 * paint (and glow) the caller gives. Designed on a 24-unit grid centred on (cx, cy).
 */
object WeatherGlyphs {
    private val path = Path()
    private val tmp = Path()
    private val oval = RectF()

    fun draw(c: Canvas, g: WeatherInfo.Glyph, cx: Float, cy: Float, size: Float, stroke: Paint, fill: Paint,
             widthScale: Float = 1f) {
        val u = size / 24f
        stroke.strokeWidth = (1.7f * u).coerceAtLeast(1f) * widthScale
        stroke.strokeCap = Paint.Cap.ROUND
        stroke.strokeJoin = Paint.Join.ROUND
        when (g) {
            WeatherInfo.Glyph.SUN -> sun(c, cx, cy, u, 1f, stroke)
            WeatherInfo.Glyph.MOON -> moon(c, cx, cy, u, 1f, stroke)
            WeatherInfo.Glyph.PARTLY_SUN, WeatherInfo.Glyph.PARTLY_MOON -> {
                val cloud = cloudPath(cx + 2.2f * u, cy + 2.6f * u, u * 0.78f)
                c.save()
                clipOut(c, cloud)
                if (g == WeatherInfo.Glyph.PARTLY_SUN) sun(c, cx - 4.2f * u, cy - 4.2f * u, u, 0.68f, stroke)
                else moon(c, cx - 3.8f * u, cy - 3.8f * u, u, 0.68f, stroke)
                c.restore()
                c.drawPath(cloud, stroke)
            }
            WeatherInfo.Glyph.CLOUD -> c.drawPath(cloudPath(cx, cy, u), stroke)
            WeatherInfo.Glyph.FOG -> {
                c.drawPath(cloudPath(cx, cy - 3f * u, u * 0.8f), stroke)
                c.drawLine(cx - 8f * u, cy + 5.5f * u, cx + 6f * u, cy + 5.5f * u, stroke)
                c.drawLine(cx - 5f * u, cy + 9f * u, cx + 8f * u, cy + 9f * u, stroke)
            }
            WeatherInfo.Glyph.DRIZZLE, WeatherInfo.Glyph.RAIN, WeatherInfo.Glyph.SLEET,
            WeatherInfo.Glyph.SNOW, WeatherInfo.Glyph.THUNDER -> {
                c.drawPath(cloudPath(cx, cy - 3.5f * u, u * 0.82f), stroke)
                val top = cy + 4.5f * u
                when (g) {
                    WeatherInfo.Glyph.THUNDER -> {
                        path.reset()
                        path.moveTo(cx + 0.5f * u, top - 0.5f * u)
                        path.lineTo(cx - 2.5f * u, top + 4.5f * u)
                        path.lineTo(cx + 0.5f * u, top + 4.5f * u)
                        path.lineTo(cx - 1.5f * u, top + 8.5f * u)
                        c.drawPath(path, stroke)
                    }
                    else -> for (i in -1..1) {
                        val x = cx + i * 4.5f * u
                        val snowy = g == WeatherInfo.Glyph.SNOW || (g == WeatherInfo.Glyph.SLEET && i == 0)
                        when {
                            snowy -> {
                                c.drawCircle(x, top + 2f * u, 0.9f * u, fill)
                                c.drawCircle(x - 1.2f * u, top + 6.5f * u, 0.9f * u, fill)
                            }
                            g == WeatherInfo.Glyph.DRIZZLE -> {
                                c.drawLine(x, top + 1f * u, x - 0.6f * u, top + 2.4f * u, stroke)
                                c.drawLine(x - 1.4f * u, top + 5f * u, x - 2f * u, top + 6.4f * u, stroke)
                            }
                            else -> c.drawLine(x + 0.6f * u, top + 0.8f * u, x - 1.6f * u, top + 6.8f * u, stroke)
                        }
                    }
                }
            }
            WeatherInfo.Glyph.WIND -> {
                path.reset()
                path.moveTo(cx - 9f * u, cy - 3f * u)
                path.lineTo(cx + 4f * u, cy - 3f * u)
                oval.set(cx + 1.5f * u, cy - 8f * u, cx + 6.5f * u, cy - 3f * u)
                path.arcTo(oval, 90f, -270f)
                c.drawPath(path, stroke)
                path.reset()
                path.moveTo(cx - 9f * u, cy + 1.5f * u)
                path.lineTo(cx + 6f * u, cy + 1.5f * u)
                oval.set(cx + 3.5f * u, cy + 1.5f * u, cx + 8.5f * u, cy + 6.5f * u)
                path.arcTo(oval, -90f, 270f)
                c.drawPath(path, stroke)
                c.drawLine(cx - 9f * u, cy + 6f * u, cx - 2f * u, cy + 6f * u, stroke)
            }
            WeatherInfo.Glyph.DROP -> {
                path.reset()
                path.moveTo(cx, cy - 9.5f * u)
                path.cubicTo(cx + 2.5f * u, cy - 5.5f * u, cx + 6.5f * u, cy - 1.5f * u, cx + 6.5f * u, cy + 2.5f * u)
                oval.set(cx - 6.5f * u, cy - 4f * u, cx + 6.5f * u, cy + 9f * u)
                path.arcTo(oval, 0f, 180f)
                path.cubicTo(cx - 6.5f * u, cy - 1.5f * u, cx - 2.5f * u, cy - 5.5f * u, cx, cy - 9.5f * u)
                path.close()
                c.drawPath(path, stroke)
            }
        }
    }

    private fun sun(c: Canvas, cx: Float, cy: Float, u: Float, k: Float, stroke: Paint) {
        c.drawCircle(cx, cy, 4.2f * u * k, stroke)
        for (i in 0 until 8) {
            val a = Math.toRadians(i * 45.0)
            val r0 = 7f * u * k
            val r1 = 9.6f * u * k
            c.drawLine(cx + (Math.cos(a) * r0).toFloat(), cy + (Math.sin(a) * r0).toFloat(),
                cx + (Math.cos(a) * r1).toFloat(), cy + (Math.sin(a) * r1).toFloat(), stroke)
        }
    }

    private fun moon(c: Canvas, cx: Float, cy: Float, u: Float, k: Float, stroke: Paint) {
        path.reset()
        path.addCircle(cx, cy, 8f * u * k, Path.Direction.CW)
        tmp.reset()
        tmp.addCircle(cx + 4.6f * u * k, cy - 3.4f * u * k, 6.8f * u * k, Path.Direction.CW)
        path.op(tmp, Path.Op.DIFFERENCE)
        c.drawPath(path, stroke)
    }

    /** A cloud about 18 x 12 units, centred on (cx, cy). */
    private fun cloudPath(cx: Float, cy: Float, u: Float): Path {
        val p = Path()
        p.addCircle(cx - 4.5f * u, cy + 1f * u, 4f * u, Path.Direction.CW)
        tmp.reset()
        tmp.addCircle(cx + 1f * u, cy - 1.5f * u, 5.5f * u, Path.Direction.CW)
        p.op(tmp, Path.Op.UNION)
        tmp.reset()
        tmp.addCircle(cx + 5.5f * u, cy + 1.5f * u, 3.5f * u, Path.Direction.CW)
        p.op(tmp, Path.Op.UNION)
        tmp.reset()
        tmp.addRect(cx - 4.5f * u, cy + 1f * u, cx + 5.5f * u, cy + 5f * u, Path.Direction.CW)
        p.op(tmp, Path.Op.UNION)
        p.offset(-0.5f * u, 0.5f * u)
        return p
    }

    private fun clipOut(c: Canvas, p: Path) {
        if (Build.VERSION.SDK_INT >= 26) c.clipOutPath(p)
        else @Suppress("DEPRECATION") c.clipPath(p, Region.Op.DIFFERENCE)
    }
}
