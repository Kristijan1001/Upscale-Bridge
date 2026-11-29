package `is`.xyz.mpv

import android.animation.ValueAnimator
import android.app.Activity
import android.app.Dialog
import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorFilter
import android.graphics.Paint
import android.graphics.Path
import android.graphics.PixelFormat
import android.graphics.RectF
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.os.Build
import android.provider.Settings
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.Window
import android.view.WindowManager
import android.view.animation.PathInterpolator
import android.widget.Button
import android.widget.ImageButton
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView

/** Presentation only. The session owns track selection, buffering and retry decisions. */
internal object BridgePlayerUi {
    val ink = Color.rgb(9, 13, 20)
    val surface = Color.rgb(18, 26, 38)
    val elevated = Color.rgb(26, 37, 53)
    val text = Color.rgb(238, 244, 255)
    val muted = Color.rgb(154, 174, 199)
    val cyan = Color.rgb(125, 211, 252)
    val violet = Color.rgb(169, 154, 255)
    private val motion = PathInterpolator(0.2f, 0f, 0f, 1f)

    fun dp(context: Context, value: Int) = (context.resources.displayMetrics.density * value).toInt()

    fun animationsEnabled(context: Context): Boolean = runCatching {
        if (Build.VERSION.SDK_INT >= 26) ValueAnimator.areAnimatorsEnabled()
        else Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) > 0f
    }.getOrDefault(false)

    fun shape(context: Context, color: Int, radius: Int, stroke: Int = Color.TRANSPARENT) =
        GradientDrawable().apply {
            setColor(color)
            cornerRadius = dp(context, radius).toFloat()
            if (stroke != Color.TRANSPARENT) setStroke(dp(context, 1).coerceAtLeast(1), stroke)
        }

    fun ripple(context: Context, color: Int = elevated, radius: Int = 16, stroke: Int = Color.TRANSPARENT) =
        RippleDrawable(ColorStateList.valueOf(0x267DD3FC), shape(context, color, radius, stroke),
            shape(context, Color.WHITE, radius))

    fun chip(context: Context, title: String) = Button(context).apply {
        text = title
        isAllCaps = false
        textSize = 13f
        typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        setTextColor(BridgePlayerUi.text)
        background = ripple(context, 0xE61A2535.toInt(), 13, 0x244C6483)
        minWidth = 0
        minimumWidth = 0
        minHeight = 0
        minimumHeight = 0
        stateListAnimator = null
        gravity = Gravity.CENTER_VERTICAL
        setPadding(dp(context, 12), 0, dp(context, 12), 0)
        compoundDrawablePadding = dp(context, 9)
        setCompoundDrawablesRelativeWithIntrinsicBounds(
            Glyph(context, Glyph.Kind.PROCESSING, cyan), null,
            Glyph(context, Glyph.Kind.CHEVRON, muted), null)
    }

    fun seekButton(context: Context, forward: Boolean) = ImageButton(context).apply {
        id = View.generateViewId()
        contentDescription = if (forward) "Forward 10 seconds" else "Rewind 10 seconds"
        setImageDrawable(Glyph(context, if (forward) Glyph.Kind.FORWARD else Glyph.Kind.REWIND, text, 28))
        background = ripple(context, Color.TRANSPARENT, 26)
        scaleType = ImageView.ScaleType.CENTER
        minimumWidth = dp(context, 52)
        minimumHeight = dp(context, 52)
        isFocusable = true
    }

    data class TrackChoice(val id: Int, val title: String, val detail: String, val badge: String = "")

    fun showTracks(activity: Activity, audio: Boolean, choices: List<TrackChoice>, current: Int?,
                   onSelect: (Int) -> Unit): Dialog {
        val dialog = Dialog(activity)
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE)
        val root = column(activity).apply {
            background = shape(activity, surface, 28, 0x334C6483)
            clipToOutline = true
        }
        val header = LinearLayout(activity).apply {
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(activity, 24), dp(activity, 22), dp(activity, 16), dp(activity, 18))
        }
        val heading = column(activity)
        heading.addView(label(activity, if (audio) "AUDIO" else "SUBTITLES", 11f, cyan).apply {
            letterSpacing = 0.15f
            typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        })
        heading.addView(label(activity, if (audio) "Audio language" else "Subtitle language", 25f, text).apply {
            typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
            setPadding(0, dp(activity, 5), 0, dp(activity, 5))
        })
        heading.addView(label(activity, "${choices.size - 1} available · current video", 13f, muted))
        header.addView(heading, LinearLayout.LayoutParams(0, -2, 1f))
        header.addView(closeButton(activity) { dialog.dismiss() }, LinearLayout.LayoutParams(dp(activity, 48), dp(activity, 48)))
        root.addView(header)
        root.addView(View(activity).apply { setBackgroundColor(0x1F9AAEC7) }, LinearLayout.LayoutParams(-1, dp(activity, 1).coerceAtLeast(1)))
        val list = column(activity).apply { setPadding(dp(activity, 14), dp(activity, 12), dp(activity, 14), dp(activity, 12)) }
        for (choice in choices) {
            val selected = choice.id == current
            val row = LinearLayout(activity).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                minimumHeight = dp(activity, 78)
                setPadding(dp(activity, 16), dp(activity, 12), dp(activity, 16), dp(activity, 12))
                background = ripple(activity, if (selected) 0xFF1A3044.toInt() else Color.TRANSPARENT,
                    17, if (selected) 0x607DD3FC else Color.TRANSPARENT)
                isFocusable = true
                isSelected = selected
                contentDescription = listOf(choice.title, choice.detail, choice.badge,
                    if (selected) "Selected" else "").filter { it.isNotBlank() }.joinToString(", ")
                setOnClickListener { dialog.dismiss(); onSelect(choice.id) }
            }
            val copy = column(activity)
            val titleRow = LinearLayout(activity).apply { gravity = Gravity.CENTER_VERTICAL }
            titleRow.addView(label(activity, choice.title, 16f, text).apply {
                typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
                maxLines = 2
                ellipsize = TextUtils.TruncateAt.END
            }, LinearLayout.LayoutParams(0, -2, 1f))
            if (choice.badge.isNotBlank()) titleRow.addView(label(activity, choice.badge, 10f, if (choice.badge == "FORCED") violet else cyan).apply {
                typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
                letterSpacing = 0.06f
                setPadding(dp(activity, 7), dp(activity, 4), dp(activity, 7), dp(activity, 4))
                background = shape(activity, 0x1F7DD3FC, 6)
            }, LinearLayout.LayoutParams(-2, -2).apply { marginStart = dp(activity, 10) })
            copy.addView(titleRow)
            if (choice.detail.isNotBlank()) copy.addView(label(activity, choice.detail, 12f, muted).apply {
                maxLines = 3
                ellipsize = TextUtils.TruncateAt.END
                setPadding(0, dp(activity, 5), dp(activity, 8), 0)
                setLineSpacing(dp(activity, 2).toFloat(), 1f)
            })
            row.addView(copy, LinearLayout.LayoutParams(0, -2, 1f))
            row.addView(ImageView(activity).apply {
                setImageDrawable(SelectionGlyph(activity, selected))
                importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
            }, LinearLayout.LayoutParams(dp(activity, 26), dp(activity, 26)).apply { marginStart = dp(activity, 16) })
            list.addView(row, LinearLayout.LayoutParams(-1, -2).apply { bottomMargin = dp(activity, 4) })
        }
        val scroll = ScrollView(activity).apply {
            isVerticalScrollBarEnabled = false
            overScrollMode = View.OVER_SCROLL_IF_CONTENT_SCROLLS
            addView(list)
        }
        root.addView(scroll, LinearLayout.LayoutParams(-1, 0, 1f))
        root.addView(label(activity, "Tap a track to apply", 12f, muted).apply {
            setPadding(dp(activity, 26), dp(activity, 4), dp(activity, 26), dp(activity, 17))
        })
        dialog.setContentView(root)
        val metrics = activity.resources.displayMetrics
        val height = minOf(dp(activity, 620), metrics.heightPixels - dp(activity, 48), dp(activity, 198 + choices.size * 86))
        showDialog(dialog, root, height)
        return dialog
    }

    fun showMessage(activity: Activity, title: String, message: String, primary: String,
                    onPrimary: () -> Unit = {}, secondary: String? = null,
                    onSecondary: () -> Unit = {}, onCancel: () -> Unit = {}): Dialog {
        val dialog = Dialog(activity)
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE)
        val root = column(activity).apply {
            background = shape(activity, surface, 28, 0x334C6483)
            setPadding(dp(activity, 26), dp(activity, 26), dp(activity, 26), dp(activity, 20))
        }
        root.addView(label(activity, "PLAYBACK", 11f, cyan).apply { letterSpacing = 0.15f })
        root.addView(label(activity, title, 24f, text).apply {
            typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
            setPadding(0, dp(activity, 10), 0, dp(activity, 16))
        })
        val body = label(activity, message, 14f, muted).apply {
            setLineSpacing(dp(activity, 4).toFloat(), 1f)
            setTextIsSelectable(true)
        }
        root.addView(object : ScrollView(activity) {
            override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
                super.onMeasure(widthMeasureSpec, View.MeasureSpec.makeMeasureSpec(
                    minOf(dp(context, 240), resources.displayMetrics.heightPixels / 3), View.MeasureSpec.AT_MOST))
            }
        }.apply { addView(body) }, LinearLayout.LayoutParams(-1, -2))
        val actions = LinearLayout(activity).apply {
            gravity = Gravity.END or Gravity.CENTER_VERTICAL
            setPadding(0, dp(activity, 22), 0, 0)
        }
        if (secondary != null) actions.addView(actionButton(activity, secondary, false).apply {
            setOnClickListener { dialog.dismiss(); onSecondary() }
        }, LinearLayout.LayoutParams(-2, dp(activity, 48)).apply { marginEnd = dp(activity, 10) })
        actions.addView(actionButton(activity, primary, true).apply {
            setOnClickListener { dialog.dismiss(); onPrimary() }
        }, LinearLayout.LayoutParams(-2, dp(activity, 48)))
        root.addView(actions)
        dialog.setContentView(root)
        dialog.setOnCancelListener { onCancel() }
        showDialog(dialog, root)
        return dialog
    }

    private fun column(context: Context) = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
    private fun label(context: Context, value: String, size: Float, color: Int) = TextView(context).apply {
        text = value; textSize = size; setTextColor(color); includeFontPadding = false
    }

    private fun actionButton(context: Context, title: String, primary: Boolean) = Button(context).apply {
        text = title
        isAllCaps = false
        textSize = 14f
        typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        setTextColor(if (primary) ink else BridgePlayerUi.text)
        background = ripple(context, if (primary) cyan else elevated, 13)
        setPadding(dp(context, 18), 0, dp(context, 18), 0)
        stateListAnimator = null
    }

    private fun closeButton(context: Context, close: () -> Unit) = ImageButton(context).apply {
        contentDescription = "Close"
        setImageDrawable(Glyph(context, Glyph.Kind.CLOSE, muted))
        background = ripple(context, elevated, 24)
        scaleType = ImageView.ScaleType.CENTER
        setOnClickListener { close() }
    }

    private fun showDialog(dialog: Dialog, root: View, height: Int = ViewGroup.LayoutParams.WRAP_CONTENT) {
        dialog.show()
        dialog.window?.apply {
            setBackgroundDrawableResource(android.R.color.transparent)
            addFlags(WindowManager.LayoutParams.FLAG_DIM_BEHIND)
            setDimAmount(0.65f)
            setLayout(minOf(root.resources.displayMetrics.widthPixels - dp(root.context, 36), dp(root.context, 700)), height)
            setGravity(Gravity.CENTER)
        }
        if (Build.VERSION.SDK_INT >= 28) root.accessibilityPaneTitle =
            if (height == ViewGroup.LayoutParams.WRAP_CONTENT) "Playback message" else "Track selection"
        if (animationsEnabled(root.context)) {
            root.alpha = 0f
            root.translationY = dp(root.context, 14).toFloat()
            root.scaleX = 0.985f
            root.scaleY = 0.985f
            root.animate().alpha(1f).translationY(0f).scaleX(1f).scaleY(1f)
                .setDuration(220).setInterpolator(motion).start()
        }
        dialog.setOnDismissListener { root.animate().cancel() }
    }

    class Glyph(context: Context, private val kind: Kind, color: Int, size: Int = 22) : Drawable() {
        enum class Kind { PROCESSING, CHEVRON, REWIND, FORWARD, CLOSE }
        private val extent = dp(context, size)
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            this.color = color
            strokeWidth = 1.7f
            strokeCap = Paint.Cap.ROUND
            strokeJoin = Paint.Join.ROUND
            style = Paint.Style.STROKE
        }
        override fun getIntrinsicWidth() = extent
        override fun getIntrinsicHeight() = extent
        override fun draw(canvas: Canvas) {
            canvas.save()
            canvas.translate(bounds.left.toFloat(), bounds.top.toFloat())
            canvas.scale(bounds.width() / 24f, bounds.height() / 24f)
            when (kind) {
                Kind.CHEVRON -> { canvas.drawLine(8f, 10f, 12f, 14f, paint); canvas.drawLine(12f, 14f, 16f, 10f, paint) }
                Kind.CLOSE -> { canvas.drawLine(7f, 7f, 17f, 17f, paint); canvas.drawLine(7f, 17f, 17f, 7f, paint) }
                Kind.PROCESSING -> {
                    val spark = Path().apply {
                        moveTo(10f, 3f); lineTo(12f, 9f); lineTo(18f, 11f); lineTo(12f, 13f)
                        lineTo(10f, 19f); lineTo(8f, 13f); lineTo(2f, 11f); lineTo(8f, 9f); close()
                    }
                    canvas.drawPath(spark, paint)
                    canvas.drawLine(19f, 3f, 19f, 7f, paint); canvas.drawLine(17f, 5f, 21f, 5f, paint)
                    canvas.drawCircle(20f, 18f, 0.7f, paint)
                }
                Kind.REWIND, Kind.FORWARD -> {
                    if (kind == Kind.FORWARD) { canvas.save(); canvas.scale(-1f, 1f, 12f, 12f) }
                    canvas.drawArc(RectF(3.5f, 4.5f, 20.5f, 21.5f), -115f, 305f, false, paint)
                    canvas.drawPath(Path().apply { moveTo(4f, 3.5f); lineTo(4f, 9f); lineTo(9.5f, 9f) }, paint)
                    if (kind == Kind.FORWARD) canvas.restore()
                    paint.style = Paint.Style.FILL
                    paint.textSize = 9f
                    paint.textAlign = Paint.Align.CENTER
                    paint.typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
                    canvas.drawText("10", 12.2f, 16.4f, paint)
                    paint.style = Paint.Style.STROKE
                }
            }
            canvas.restore()
        }
        override fun setAlpha(alpha: Int) { paint.alpha = alpha; invalidateSelf() }
        override fun setColorFilter(colorFilter: ColorFilter?) { paint.colorFilter = colorFilter; invalidateSelf() }
        @Deprecated("Drawable opacity is deprecated") override fun getOpacity() = PixelFormat.TRANSLUCENT
    }

    private class SelectionGlyph(context: Context, private val selected: Boolean) : Drawable() {
        private val extent = dp(context, 26)
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        override fun getIntrinsicWidth() = extent
        override fun getIntrinsicHeight() = extent
        override fun draw(canvas: Canvas) {
            canvas.save()
            canvas.translate(bounds.left.toFloat(), bounds.top.toFloat())
            canvas.scale(bounds.width() / 26f, bounds.height() / 26f)
            paint.color = if (selected) cyan else 0xFF465971.toInt()
            paint.style = if (selected) Paint.Style.FILL else Paint.Style.STROKE
            paint.strokeWidth = 1.4f
            canvas.drawCircle(13f, 13f, 10.5f, paint)
            if (selected) {
                paint.color = ink
                paint.strokeWidth = 2f
                paint.strokeCap = Paint.Cap.ROUND
                paint.strokeJoin = Paint.Join.ROUND
                paint.style = Paint.Style.STROKE
                canvas.drawPath(Path().apply { moveTo(8.5f, 13f); lineTo(11.5f, 16f); lineTo(17.5f, 10f) }, paint)
            }
            canvas.restore()
        }
        override fun setAlpha(alpha: Int) { paint.alpha = alpha; invalidateSelf() }
        override fun setColorFilter(colorFilter: ColorFilter?) { paint.colorFilter = colorFilter; invalidateSelf() }
        @Deprecated("Drawable opacity is deprecated") override fun getOpacity() = PixelFormat.TRANSLUCENT
    }
}

/** Animates visibility changes once, rather than restarting on each buffering poll. */
internal class BridgeLoadingPanel(context: Context) : LinearLayout(context) {
    private var targetVisibility = View.VISIBLE
    val status: TextView

    init {
        orientation = HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
        setPadding(dp(22), dp(20), dp(26), dp(20))
        // Same glass card as the player dock: a cyan→violet edge around a
        // deep translucent fill.
        val edge = android.graphics.drawable.GradientDrawable(android.graphics.drawable.GradientDrawable.Orientation.TL_BR,
            intArrayOf(0xB07DD3FC.toInt(), 0x28FFFFFF, 0xB0A99AFF.toInt())).apply { cornerRadius = dp(24).toFloat() }
        val fill = android.graphics.drawable.GradientDrawable(android.graphics.drawable.GradientDrawable.Orientation.TOP_BOTTOM,
            intArrayOf(0xEB101A2B.toInt(), 0xF5070B14.toInt())).apply { cornerRadius = dp(23).toFloat() }
        background = android.graphics.drawable.LayerDrawable(arrayOf(edge, fill)).apply {
            val inset = maxOf(1, (1.5f * context.resources.displayMetrics.density).toInt()); setLayerInset(1, inset, inset, inset, inset)
        }
        elevation = dp(16).toFloat()
        if (android.os.Build.VERSION.SDK_INT >= 28) { outlineSpotShadowColor = BridgePlayerUi.cyan; outlineAmbientShadowColor = 0xFFA99AFF.toInt() }
        addView(ProgressBar(context).apply {
            indeterminateTintList = ColorStateList.valueOf(BridgePlayerUi.cyan)
            importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
        }, LayoutParams(dp(30), dp(30)).apply { marginEnd = dp(18) })
        status = TextView(context).apply {
            text = "Connecting to the PC render…"
            textSize = 15f
            typeface = android.graphics.Typeface.create("sans-serif-medium", android.graphics.Typeface.NORMAL)
            setTextColor(BridgePlayerUi.text)
            includeFontPadding = false
            setLineSpacing(dp(5).toFloat(), 1f)
        }
        addView(status, LayoutParams(0, -2, 1f))
    }

    private fun dp(value: Int) = BridgePlayerUi.dp(context, value)

    override fun setVisibility(visibility: Int) {
        if (targetVisibility == visibility) return
        targetVisibility = visibility
        animate().withEndAction(null).cancel()
        if (!isLaidOut || !BridgePlayerUi.animationsEnabled(context)) {
            super.setVisibility(visibility)
            alpha = 1f
            translationY = 0f
            return
        }
        if (visibility == View.VISIBLE) {
            super.setVisibility(visibility)
            alpha = 0f
            translationY = dp(8).toFloat()
            animate().alpha(1f).translationY(0f).setDuration(200)
                .setInterpolator(PathInterpolator(0.2f, 0f, 0f, 1f)).start()
        } else if (super.getVisibility() == View.VISIBLE) {
            animate().alpha(0f).translationY(-dp(4).toFloat()).setDuration(140).withEndAction {
                if (targetVisibility == visibility) {
                    super.setVisibility(visibility)
                    alpha = 1f
                    translationY = 0f
                }
            }.start()
        } else super.setVisibility(visibility)
    }

    override fun onDetachedFromWindow() {
        animate().withEndAction(null).cancel()
        super.setVisibility(targetVisibility)
        super.onDetachedFromWindow()
    }
}
