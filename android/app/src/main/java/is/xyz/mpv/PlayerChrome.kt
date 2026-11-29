package `is`.xyz.mpv

import android.animation.AnimatorSet
import android.animation.ObjectAnimator
import android.animation.StateListAnimator
import android.animation.ValueAnimator
import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorFilter
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.os.Build
import android.provider.Settings
import android.text.SpannableString
import android.text.Spanned
import android.text.style.ForegroundColorSpan
import android.text.style.RelativeSizeSpan
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.animation.DecelerateInterpolator
import android.widget.ImageButton
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AlertDialog

/** Presentation only: no player properties, requests, or playback state. */
internal object PlayerChrome {
    val ink = Color.rgb(238, 244, 255)
    val muted = Color.rgb(154, 174, 199)
    val accent = Color.rgb(125, 211, 252)
    val violet = Color.rgb(169, 154, 255)
    val surface = Color.rgb(18, 26, 38)
    val raised = Color.rgb(26, 37, 53)
    fun dp(context: Context, value: Int) = (context.resources.displayMetrics.density * value).toInt()
    fun duration(context: Context, normal: Long): Long {
        val enabled = if (Build.VERSION.SDK_INT >= 26) ValueAnimator.areAnimatorsEnabled()
            else Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) > 0f
        return if (enabled) normal else 0
    }
    fun rounded(context: Context, color: Int, radius: Int = 20, border: Int = 0): GradientDrawable = GradientDrawable().apply {
        setColor(color)
        cornerRadius = dp(context, radius).toFloat()
        if (border != 0) setStroke(dp(context, 1).coerceAtLeast(1), border)
    }
    fun ripple(context: Context, color: Int = raised, radius: Int = 18): Drawable = RippleDrawable(
        ColorStateList.valueOf(0x257DD3FC), rounded(context, color, radius), rounded(context, Color.WHITE, radius))
    fun press(view: View) {
        fun scale(value: Float, time: Long) = AnimatorSet().apply {
            playTogether(ObjectAnimator.ofFloat(view, View.SCALE_X, value), ObjectAnimator.ofFloat(view, View.SCALE_Y, value))
            duration = PlayerChrome.duration(view.context, time)
            interpolator = DecelerateInterpolator()
        }
        view.stateListAnimator = StateListAnimator().apply {
            addState(intArrayOf(android.R.attr.state_pressed), scale(.94f, 90))
            addState(intArrayOf(), scale(1f, 170))
        }
    }
    fun seekPreview(view: TextView, seconds: Int) {
        val title = "SEEK TO"
        view.text = SpannableString("$title\n${Utils.prettyTime(seconds)}").apply {
            setSpan(RelativeSizeSpan(.43f), 0, title.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            setSpan(ForegroundColorSpan(muted), 0, title.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        }
    }
    class SeekThumb(private val context: Context) : Drawable() {
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        private var amount = 0f
        private var animation: ValueAnimator? = null
        override fun getIntrinsicWidth() = dp(context, 28)
        override fun getIntrinsicHeight() = dp(context, 28)
        override fun isStateful() = true
        override fun onStateChange(state: IntArray): Boolean {
            val target = if (android.R.attr.state_pressed in state) 1f else 0f
            if (amount == target && animation?.isRunning != true) return false
            animation?.cancel()
            animation = ValueAnimator.ofFloat(amount, target).apply {
                duration = PlayerChrome.duration(context, 140)
                addUpdateListener { amount = it.animatedValue as Float; invalidateSelf() }
                start()
            }
            return true
        }
        override fun draw(canvas: Canvas) {
            val x = bounds.exactCenterX(); val y = bounds.exactCenterY()
            if (amount > 0) {
                paint.color = 0x337DD3FC
                canvas.drawCircle(x, y, dp(context, 13) * amount, paint)
            }
            paint.color = accent
            canvas.drawCircle(x, y, dp(context, 5).toFloat() + dp(context, 2) * amount, paint)
            paint.color = ink
            canvas.drawCircle(x, y, dp(context, 2).toFloat(), paint)
        }
        override fun setVisible(visible: Boolean, restart: Boolean): Boolean {
            if (!visible) animation?.cancel()
            return super.setVisible(visible, restart)
        }
        override fun setAlpha(alpha: Int) { paint.alpha = alpha; invalidateSelf() }
        override fun setColorFilter(colorFilter: ColorFilter?) { paint.colorFilter = colorFilter }
        @Deprecated("Deprecated in Java") override fun getOpacity() = PixelFormat.TRANSLUCENT
    }

    data class Action(val title: String, val detail: String, val icon: Int, val invoke: () -> Unit)

    fun menu(context: Context, title: String, description: String, actions: List<Action>, onCancel: () -> Unit): AlertDialog {
        val root = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(context, 26), dp(context, 22), dp(context, 26), dp(context, 24))
        }
        val header = LinearLayout(context).apply { gravity = Gravity.CENTER_VERTICAL }
        val heading = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        heading.addView(label(context, title, 25f, ink, true))
        heading.addView(label(context, description, 13f, muted).apply { setPadding(0, dp(context, 6), 0, 0) })
        header.addView(heading, LinearLayout.LayoutParams(0, -2, 1f))
        val close = ImageButton(context).apply {
            setImageResource(R.drawable.bridge_close); imageTintList = ColorStateList.valueOf(muted)
            background = ripple(context); contentDescription = "Close menu"
            setPadding(dp(context, 13), dp(context, 13), dp(context, 13), dp(context, 13)); press(this)
        }
        header.addView(close, LinearLayout.LayoutParams(dp(context, 46), dp(context, 46)).apply { leftMargin = dp(context, 12) })
        root.addView(header)
        val scroll = object : ScrollView(context) {
            override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
                val limit = (resources.displayMetrics.heightPixels * .62f).toInt()
                super.onMeasure(widthMeasureSpec, MeasureSpec.makeMeasureSpec(limit, MeasureSpec.AT_MOST))
            }
        }.apply { isVerticalScrollBarEnabled = false; overScrollMode = View.OVER_SCROLL_IF_CONTENT_SCROLLS }
        val content = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        scroll.addView(content)
        root.addView(scroll, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(context, 22) })
        val columns = if (context.resources.configuration.screenWidthDp >= 720) 2 else 1
        actions.chunked(columns).forEach { group ->
            val row = LinearLayout(context)
            group.forEachIndexed { index, action ->
                val card = LinearLayout(context).apply {
                    orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL
                    background = ripple(context, raised, 18); isFocusable = true; isClickable = true
                    setPadding(dp(context, 16), dp(context, 15), dp(context, 14), dp(context, 15))
                    contentDescription = action.title + ". " + action.detail
                    setOnClickListener { action.invoke() }; press(this)
                }
                card.addView(ImageView(context).apply {
                    setImageResource(action.icon); imageTintList = ColorStateList.valueOf(accent)
                    importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
                }, LinearLayout.LayoutParams(dp(context, 25), dp(context, 25)))
                val text = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL; setPadding(dp(context, 14), 0, 0, 0) }
                text.addView(label(context, action.title, 15f, ink, true))
                if (action.detail.isNotBlank()) text.addView(label(context, action.detail, 12f, muted).apply { setPadding(0, dp(context, 4), 0, 0) })
                card.addView(text, LinearLayout.LayoutParams(0, -2, 1f))
                row.addView(card, LinearLayout.LayoutParams(0, -1, 1f).apply { if (index > 0) leftMargin = dp(context, 10) })
            }
            if (columns == 2 && group.size == 1) row.addView(View(context), LinearLayout.LayoutParams(0, 1, 1f).apply { leftMargin = dp(context, 10) })
            content.addView(row, LinearLayout.LayoutParams(-1, -2).apply { bottomMargin = dp(context, 10) })
        }
        val dialog = AlertDialog.Builder(context).setView(root).setOnCancelListener { onCancel() }.create()
        close.setOnClickListener { dialog.cancel() }
        dialog.setOnShowListener {
            dialog.window?.apply {
                setBackgroundDrawable(rounded(context, surface, 28, 0xFF29364B.toInt()))
                setLayout(minOf(context.resources.displayMetrics.widthPixels - dp(context, 40), dp(context, 740)), ViewGroup.LayoutParams.WRAP_CONTENT)
                setDimAmount(.65f)
            }
            root.alpha = 0f; root.translationY = dp(context, 16).toFloat()
            root.animate().alpha(1f).translationY(0f).setDuration(duration(context, 220)).setInterpolator(DecelerateInterpolator()).start()
        }
        dialog.setOnDismissListener { root.animate().cancel() }
        return dialog
    }
    private fun label(context: Context, text: String, size: Float, color: Int, medium: Boolean = false) = TextView(context).apply {
        this.text = text; textSize = size; setTextColor(color); setLineSpacing(dp(context, 2).toFloat(), 1f)
        typeface = Typeface.create(if (medium) "sans-serif-medium" else "sans-serif", Typeface.NORMAL)
    }
}
