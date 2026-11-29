package `is`.xyz.mpv.bridge

import android.animation.ValueAnimator
import android.content.Context
import android.content.res.ColorStateList
import android.graphics.*
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.os.Build
import android.provider.Settings
import android.view.View
import android.view.animation.DecelerateInterpolator

/** Presentation primitives shared by the companion screens, with no playback state. */
internal object BridgePresentation {
    val background = Color.rgb(9, 13, 20)
    val panel = Color.rgb(18, 26, 38)
    val raised = Color.rgb(26, 37, 53)
    val line = Color.rgb(43, 58, 79)
    val ink = Color.rgb(238, 244, 255)
    val muted = Color.rgb(154, 174, 199)
    val accent = Color.rgb(125, 211, 252)
    val violet = Color.rgb(169, 154, 255)
    fun dp(context: Context, value: Int) = (value * context.resources.displayMetrics.density + .5f).toInt()
    fun shape(context: Context, color: Int, radius: Int = 18, stroke: Int? = null) = GradientDrawable().apply {
        setColor(color); cornerRadius = dp(context, radius).toFloat()
        if (stroke != null) setStroke(dp(context, 1), stroke)
    }
    fun surface(context: Context, color: Int = raised, radius: Int = 16, stroke: Int? = line) =
        RippleDrawable(ColorStateList.valueOf(Color.argb(35, 125, 211, 252)), shape(context, color, radius, stroke), null)
    fun motionAllowed(context: Context): Boolean = if (Build.VERSION.SDK_INT >= 26) ValueAnimator.areAnimatorsEnabled()
        else Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) != 0f
    fun enter(view: View, delay: Long = 0) {
        if (!motionAllowed(view.context)) return
        view.alpha = 0f; view.translationY = dp(view.context, 10).toFloat()
        view.animate().alpha(1f).translationY(0f).setDuration(280).setStartDelay(delay)
            .setInterpolator(DecelerateInterpolator(1.5f)).start()
    }
    fun reveal(view: View, visible: Boolean) {
        view.animate().cancel()
        if (!motionAllowed(view.context)) { view.visibility = if (visible) View.VISIBLE else View.GONE; view.alpha = 1f; return }
        if (visible) {
            view.visibility = View.VISIBLE; view.alpha = 0f; view.translationY = dp(view.context, -5).toFloat()
            view.animate().alpha(1f).translationY(0f).setDuration(180).setStartDelay(0).start()
        } else view.animate().alpha(0f).setDuration(120).setStartDelay(0).withEndAction {
            view.visibility = View.GONE; view.alpha = 1f
        }.start()
    }

    enum class Symbol { CLOSE, SEARCH, CHEVRON, UP, DOWN, CHECK, PLUS, SETTINGS, LINK, PLAY, PC, TABLET, LAYERS, HELP }
    fun icon(symbol: Symbol, color: Int = ink) = object : Drawable() {
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            this.color = color; style = Paint.Style.STROKE; strokeWidth = 1.7f
            strokeCap = Paint.Cap.ROUND; strokeJoin = Paint.Join.ROUND
        }
        override fun draw(canvas: Canvas) {
            val save = canvas.save(); canvas.translate(bounds.left.toFloat(), bounds.top.toFloat())
            canvas.scale(bounds.width() / 24f, bounds.height() / 24f)
            fun line(x: Float, y: Float, xx: Float, yy: Float) = canvas.drawLine(x, y, xx, yy, paint)
            fun path(vararg coordinates: Float) {
                val p = Path(); p.moveTo(coordinates[0], coordinates[1])
                for (i in 2 until coordinates.size step 2) p.lineTo(coordinates[i], coordinates[i + 1])
                canvas.drawPath(p, paint)
            }
            when (symbol) {
                Symbol.CLOSE -> { line(6f, 6f, 18f, 18f); line(18f, 6f, 6f, 18f) }
                Symbol.SEARCH -> { canvas.drawCircle(10.5f, 10.5f, 6f, paint); line(15f, 15f, 20f, 20f) }
                Symbol.CHEVRON -> path(9f, 5f, 16f, 12f, 9f, 19f)
                Symbol.UP -> path(6f, 14f, 12f, 8f, 18f, 14f)
                Symbol.DOWN -> path(6f, 9f, 12f, 15f, 18f, 9f)
                Symbol.CHECK -> path(5f, 12f, 10f, 17f, 19f, 7f)
                Symbol.PLUS -> { line(12f, 5f, 12f, 19f); line(5f, 12f, 19f, 12f) }
                Symbol.SETTINGS -> {
                    canvas.drawCircle(12f, 12f, 3f, paint); canvas.drawCircle(12f, 12f, 7f, paint)
                    for (i in 0..7) { val angle = i * Math.PI / 4; line((12 + 7 * kotlin.math.cos(angle)).toFloat(), (12 + 7 * kotlin.math.sin(angle)).toFloat(), (12 + 9.3 * kotlin.math.cos(angle)).toFloat(), (12 + 9.3 * kotlin.math.sin(angle)).toFloat()) }
                }
                Symbol.LINK -> { canvas.drawArc(RectF(3f, 7f, 14f, 18f), 45f, 270f, false, paint); canvas.drawArc(RectF(10f, 3f, 21f, 14f), 225f, 270f, false, paint); line(8f, 16f, 16f, 8f) }
                Symbol.PLAY -> path(8f, 5f, 19f, 12f, 8f, 19f, 8f, 5f)
                Symbol.PC -> { canvas.drawRoundRect(3f, 4f, 21f, 16f, 2f, 2f, paint); line(12f, 16f, 12f, 20f); line(8f, 20f, 16f, 20f) }
                Symbol.TABLET -> { canvas.drawRoundRect(2f, 5f, 22f, 19f, 2f, 2f, paint); line(19f, 11f, 19f, 13f) }
                Symbol.LAYERS -> { path(3f, 8f, 12f, 3f, 21f, 8f, 12f, 13f, 3f, 8f); path(3f, 12f, 12f, 17f, 21f, 12f); path(3f, 16f, 12f, 21f, 21f, 16f) }
                Symbol.HELP -> { canvas.drawCircle(12f, 12f, 9f, paint); canvas.drawArc(RectF(9f, 6f, 15f, 12f), 180f, 230f, false, paint); line(12f, 12f, 12f, 14f); canvas.drawPoint(12f, 17f, paint) }
            }
            canvas.restoreToCount(save)
        }
        override fun setAlpha(alpha: Int) { paint.alpha = alpha; invalidateSelf() }
        override fun setColorFilter(colorFilter: ColorFilter?) { paint.colorFilter = colorFilter; invalidateSelf() }
        @Deprecated("Deprecated in Java") override fun getOpacity() = PixelFormat.TRANSLUCENT
        override fun getIntrinsicWidth() = 24
        override fun getIntrinsicHeight() = 24
    }
}

/** A quiet light wash; static so playback and system reduced-motion settings stay undisturbed. */
internal class BridgeAtmosphere(context: Context) : View(context) {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    override fun onDraw(canvas: Canvas) {
        canvas.drawColor(BridgePresentation.background)
        val radius = maxOf(width, height) * .75f
        paint.shader = RadialGradient(width * .13f, height * .1f, radius,
            intArrayOf(Color.rgb(22, 40, 61), Color.TRANSPARENT), null, Shader.TileMode.CLAMP)
        canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), paint)
        paint.shader = RadialGradient(width * .95f, height * .8f, radius * .65f,
            intArrayOf(Color.argb(45, 98, 80, 160), Color.TRANSPARENT), null, Shader.TileMode.CLAMP)
        canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), paint)
    }
}
