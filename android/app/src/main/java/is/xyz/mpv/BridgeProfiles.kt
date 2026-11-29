package `is`.xyz.mpv

import android.app.Activity
import android.app.Dialog
import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.os.Build
import android.text.Editable
import android.text.TextUtils
import android.text.TextWatcher
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.Window
import android.view.WindowManager
import android.view.inputmethod.InputMethodManager
import android.widget.*
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.recyclerview.widget.GridLayoutManager
import androidx.recyclerview.widget.RecyclerView
import `is`.xyz.mpv.bridge.BridgePresentation
import org.json.JSONArray
import org.json.JSONObject
import java.util.Locale

/** One recipe per card, with a separate streaming-quality choice. */
internal object BridgeProfiles {
    private val background = BridgePresentation.background
    private val panel = BridgePresentation.panel
    private val card = BridgePresentation.raised
    private val line = BridgePresentation.line
    private val ink = BridgePresentation.ink
    private val muted = BridgePresentation.muted
    private val teal = BridgePresentation.accent
    private val amber = Color.rgb(231, 189, 126)

    private data class Preset(
        val id: String, val baseId: String, val name: String, val rawName: String,
        val category: String, val description: String, val available: Boolean,
        val reason: String, val recommended: Boolean,
    )

    private fun baseId(item: JSONObject): String =
        item.optString("baseId").ifBlank { item.optString("id").removeSuffix("-rgb").removeSuffix("-hq") }

    private fun cleanName(value: String): String = value
        .replace(Regex("\\s*[·•]\\s*((RGB|HEVC) lossless|High quality).*$", RegexOption.IGNORE_CASE), "")
        .replace(Regex("\\s*\\((RGB lossless|RGB|HEVC lossless)\\)\\s*$", RegexOption.IGNORE_CASE), "")
        .replace(Regex("^(Preset:|Toggle (LUMA|CHROMA|MAIN|OUTPUT):)\\s*", RegexOption.IGNORE_CASE), "")
        .replace("AnimeJaNaiV3", "AnimeJaNai v3").replace("AnimeJanaiV3", "AnimeJaNai v3")
        .replace("Anime4K_AIO_optQ", "Anime4K AIO Q")
        .replace("FSR_EASU", "FSR EASU").replace("A4K_Restore", "Anime4K Restore")
        .replace("A4K_Upscale", "Anime4K Upscale").replace("CuGan", "CUGAN")
        .replace("ESERGAN", "ESRGAN").replace("Nvidia RTX", "NVIDIA RTX")
        .replace(Regex("\\s+"), " ").trim()

    private fun categoryName(value: String) = when (value.trim()) {
        "Combined" -> "Combinations"
        "VF Filter" -> "Cleanup & restoration"
        "Frame Interpolation" -> "Motion smoothing"
        "Super Resolution" -> "AI upscaling"
        "Shader" -> "Shaders"
        "NVIDIA" -> "NVIDIA RTX"
        "" -> "Essentials"
        else -> value.trim()
    }

    private fun catalog(items: JSONArray,quality: String=BridgeApi.streamQuality): List<Preset> {
        val groups = linkedMapOf<String, MutableList<JSONObject>>()
        for (index in 0 until items.length()) {
            val item = items.optJSONObject(index) ?: continue
            if (item.optString("id").isBlank()) continue
            groups.getOrPut(baseId(item)) { mutableListOf() }.add(item)
        }
        return groups.map { (base, variants) ->
            val variant = variants.firstOrNull {
                if(quality=="exact") it.optBoolean("rgb",false) || it.optString("id").endsWith("-rgb")
                else it.optString("quality")=="high" || it.optString("id").endsWith("-hq")
            }
            val item = variant ?: variants.first()
            val rawName = item.optString("presetName").ifBlank { item.optString("name", base) }
            val category = categoryName(item.optString("category"))
            val recommended = base.equals("general", true) || item.optBoolean("default", false)
            val description = when {
                base.equals("general", true) -> "Your everyday preset · ESRGAN 2× with Anime4K finishing."
                category == "Combinations" -> "A complete chain from your PlayKit presets."
                category == "Cleanup & restoration" -> "Restore detail and clean up the source picture."
                category == "Motion smoothing" -> "Create smoother motion with frame interpolation."
                category == "AI upscaling" -> "Reconstruct detail with your PC’s AI upscaler."
                category == "Shaders" -> "Apply your selected picture enhancement shader."
                category == "NVIDIA RTX" -> "Process the picture with your NVIDIA GPU."
                else -> cleanName(item.optString("description")).take(160)
            }
            Preset(
                id = variant?.optString("id") ?: "", baseId = base, name = cleanName(rawName), rawName = rawName,
                category = category, description = description,
                available = variant != null && variant.optBoolean("available", true),
                reason = if (variant == null) "Refresh the PC catalog to load this streaming quality."
                    else variant.optString("unavailableReason").ifBlank { "This preset is unavailable on your PC." },
                recommended = recommended,
            )
        }.sortedWith(compareByDescending<Preset> { it.recommended }.thenBy { it.name.lowercase(Locale.ROOT) })
    }

    /** Available processing recipes, excluding setup-only and diagnostic cards. */
    fun count(items: JSONArray = BridgeApi.profiles): Int = (0 until items.length())
        .mapNotNull { items.optJSONObject(it) }
        .filter { it.optString("id").isNotBlank() && it.optBoolean("available", true) && !it.optBoolean("diagnostic", false) }
        .map { baseId(it) }.distinct().size

    private fun profileBase(id: String, items: JSONArray): String = (0 until items.length())
        .mapNotNull { items.optJSONObject(it) }.firstOrNull { it.optString("id")==id }
        ?.let { baseId(it) } ?: id.removeSuffix("-rgb").removeSuffix("-hq")

    fun displayName(id: String = BridgeApi.profile): String {
        val items=BridgeApi.profiles
        return catalog(items).firstOrNull { it.baseId==profileBase(id,items) }?.name ?: "Choose a preset"
    }
    fun summaryName(ids: JSONArray=BridgeApi.enabledProfileIds()): String {
        if(ids.length()==0) return "Processing off"
        val items=BridgeApi.profiles
        val general=(0 until ids.length()).any { BridgeApi.addonBase(ids.optString(it),items)=="general" }
        return if(general) "General"+(if(ids.length()>1) " +${ids.length()-1}" else "")
            else "${ids.length()} ${if(ids.length()==1) "add-on" else "add-ons"}"
    }

    fun show(activity: Activity, onSelected: (String) -> Unit) {
        if (activity.isFinishing || activity.isDestroyed) return
        val initialQuality=BridgeApi.streamQuality
        var quality=initialQuality
        val items=BridgeApi.profiles
        var presets = catalog(items,quality)
        var selections=BridgeApi.addonSelections(items).toMutableList()
        val initialSelections=selections.toList()
        lateinit var refresh: () -> Unit
        val density = activity.resources.displayMetrics.density
        fun dp(value: Int) = (value * density + 0.5f).toInt()
        fun shape(color: Int, radius: Int = 16, stroke: Int? = null) = GradientDrawable().apply {
            setColor(color); cornerRadius = dp(radius).toFloat()
            if (stroke != null) setStroke(dp(1), stroke)
        }
        fun text(value: String, size: Float, color: Int = ink, bold: Boolean = false) = TextView(activity).apply {
            text = value; textSize = size; setTextColor(color)
            if (bold) typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
            includeFontPadding = false
        }
        fun pill(value: String) = text(value, 11f, teal, true).apply {
            background = shape(Color.rgb(24, 45, 62), 8); setPadding(dp(9), dp(6), dp(9), dp(6))
        }
        fun iconButton(symbol: BridgePresentation.Symbol, description: String, enabled: Boolean = true) = ImageButton(activity).apply {
            setImageDrawable(BridgePresentation.icon(symbol, if(enabled) muted else line))
            background=BridgePresentation.surface(activity,Color.TRANSPARENT,12,null)
            setPadding(dp(11),dp(11),dp(11),dp(11)); contentDescription=description
            isFocusable=enabled; isEnabled=enabled
        }
        fun fadeResults(view: View) {
            if (!BridgePresentation.motionAllowed(activity)) return
            view.animate().cancel(); view.alpha=.65f
            view.animate().alpha(1f).setStartDelay(0).setDuration(160).start()
        }
        fun hideKeyboard(view: View) {
            (activity.getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager)
                .hideSoftInputFromWindow(view.windowToken, 0)
            view.clearFocus()
        }
        val dialog = Dialog(activity, android.R.style.Theme_Material_NoActionBar).apply {
            requestWindowFeature(Window.FEATURE_NO_TITLE)
        }
        val wide = activity.resources.configuration.screenWidthDp >= 760
        val compactCards=activity.resources.configuration.orientation==android.content.res.Configuration.ORIENTATION_PORTRAIT
        val outerPadding = dp(if (wide) 30 else 20)
        val root = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL; setBackgroundColor(BridgeProfiles.background); isFocusableInTouchMode = true
            setPadding(outerPadding, dp(20), outerPadding, dp(16))
        }
        val header = LinearLayout(activity).apply { gravity = Gravity.CENTER_VERTICAL }
        val heading = LinearLayout(activity).apply { orientation = LinearLayout.VERTICAL }
        heading.addView(text("PICTURE STUDIO", 11f, teal, true).apply { letterSpacing = 0.16f })
        heading.addView(text("Make the picture yours.", if (wide) 32f else 26f, ink, true),
            LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(8) })
        heading.addView(text("Combine your PC’s add-ons, then fine-tune the chain.", 14f, muted),
            LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(8) })
        header.addView(heading, LinearLayout.LayoutParams(0, -2, 1f))
        val close = iconButton(BridgePresentation.Symbol.CLOSE,"Close add-on editor without applying").apply {
            background=BridgePresentation.surface(activity,panel,24,line)
            setOnClickListener { dialog.dismiss() }
        }
        header.addView(close, LinearLayout.LayoutParams(dp(48), dp(48)).apply { leftMargin = dp(16) })
        root.addView(header, LinearLayout.LayoutParams(-1, -2))
        val modes=LinearLayout(activity).apply { gravity=Gravity.CENTER_VERTICAL }
        val qualityChoices=LinearLayout(activity).apply {
            gravity=Gravity.CENTER_VERTICAL; background=shape(panel,15,line); setPadding(dp(4),dp(4),dp(4),dp(4))
        }
        val highQuality=text("High quality",14f,ink,true).apply {
            gravity=Gravity.CENTER; isFocusable=true; setPadding(dp(16),0,dp(16),0)
        }
        val exactQuality=text("Exact RGB",14f,ink,true).apply {
            gravity=Gravity.CENTER; isFocusable=true; setPadding(dp(16),0,dp(16),0)
        }
        qualityChoices.addView(highQuality,LinearLayout.LayoutParams(dp(142),dp(44)))
        qualityChoices.addView(exactQuality,LinearLayout.LayoutParams(dp(132),dp(44)))
        modes.addView(qualityChoices)
        val qualityDescription=text("",13f,muted).apply { maxLines=2 }
        if(wide) modes.addView(qualityDescription,LinearLayout.LayoutParams(0,-2,1f).apply { leftMargin=dp(18) })
        root.addView(modes,LinearLayout.LayoutParams(-1,-2).apply { topMargin=dp(20) })
        if(!wide) root.addView(qualityDescription,LinearLayout.LayoutParams(-1,-2).apply { topMargin=dp(9) })
        val body = LinearLayout(activity).apply {
            orientation = if (wide) LinearLayout.HORIZONTAL else LinearLayout.VERTICAL
        }
        root.addView(body, LinearLayout.LayoutParams(-1, 0, 1f).apply { topMargin = dp(18) })
        val categories = listOf("All add-ons") + presets.map { it.category }.distinct().sorted()
        var category = "All add-ons"
        val categoryButtons = mutableMapOf<String, TextView>()
        val categoryColumn = LinearLayout(activity).apply {
            orientation = if (wide) LinearLayout.VERTICAL else LinearLayout.HORIZONTAL
            if (wide) setPadding(0, dp(4), dp(20), 0)
        }
        if (wide) {
            val rail = ScrollView(activity).apply { isVerticalScrollBarEnabled = false; addView(categoryColumn) }
            body.addView(rail, LinearLayout.LayoutParams(dp(190), -1))
        } else {
            val rail = HorizontalScrollView(activity).apply { isHorizontalScrollBarEnabled = false; addView(categoryColumn) }
            body.addView(rail, LinearLayout.LayoutParams(-1, dp(58)))
        }
        val content = LinearLayout(activity).apply { orientation = LinearLayout.VERTICAL }
        body.addView(content, if (wide) LinearLayout.LayoutParams(0, -1, 1f) else LinearLayout.LayoutParams(-1, 0, 1f))
        val chainWidth=if(activity.resources.configuration.screenWidthDp>=1200) 300 else 260
        val chainPanel=LinearLayout(activity).apply {
            orientation=LinearLayout.VERTICAL; background=shape(panel,22,line); setPadding(dp(16),dp(20),dp(16),dp(14))
        }
        val chainHeading=text("YOUR CHAIN",11f,BridgePresentation.violet,true).apply { letterSpacing=0.14f }
        chainPanel.addView(chainHeading)
        val chainCount=text("",12f,muted)
        chainPanel.addView(chainCount,LinearLayout.LayoutParams(-1,-2).apply { topMargin=dp(8); bottomMargin=dp(12) })
        val chainColumn=LinearLayout(activity).apply { orientation=LinearLayout.VERTICAL }
        val chainScroll=ScrollView(activity).apply { isVerticalScrollBarEnabled=false; addView(chainColumn) }
        chainPanel.addView(chainScroll,LinearLayout.LayoutParams(-1,0,1f))
        val clearAddons=text("Turn all off",13f,muted,true).apply {
            gravity=Gravity.CENTER; background=BridgePresentation.surface(activity,card,12,line); minHeight=dp(44); isFocusable=true
        }
        chainPanel.addView(clearAddons,LinearLayout.LayoutParams(-1,dp(44)).apply { topMargin=dp(10) })
        if(wide) body.addView(chainPanel,LinearLayout.LayoutParams(dp(chainWidth),-1).apply { leftMargin=dp(16) })
        else content.addView(chainPanel,LinearLayout.LayoutParams(-1,dp(190)).apply { bottomMargin=dp(12) })
        val searchBox = LinearLayout(activity).apply {
            gravity = Gravity.CENTER_VERTICAL; background = shape(panel, 14, line); setPadding(dp(16), 0, dp(6), 0)
        }
        val searchIcon = ImageView(activity).apply {
            setImageDrawable(BridgePresentation.icon(BridgePresentation.Symbol.SEARCH,muted))
            importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
        }
        searchBox.addView(searchIcon, LinearLayout.LayoutParams(dp(23), dp(23)))
        val search = EditText(activity).apply {
            hint = "Search add-ons, models or effects"; setHintTextColor(muted); setTextColor(ink)
            textSize = 16f; isSingleLine = true; background = null; setPadding(dp(12), 0, dp(8), 0)
            inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            imeOptions = android.view.inputmethod.EditorInfo.IME_ACTION_SEARCH
            setOnEditorActionListener { _, _, _ -> hideKeyboard(this); true }
        }
        searchBox.addView(search, LinearLayout.LayoutParams(0, -1, 1f))
        val clear = iconButton(BridgePresentation.Symbol.CLOSE,"Clear search").apply {
            visibility = View.GONE
            setOnClickListener { search.setText("") }
        }
        searchBox.addView(clear, LinearLayout.LayoutParams(dp(44), dp(44)))
        content.addView(searchBox, LinearLayout.LayoutParams(-1, dp(56)))
        val resultsBar = LinearLayout(activity).apply { gravity = Gravity.CENTER_VERTICAL }
        val results = text("", 13f, muted)
        resultsBar.addView(results, LinearLayout.LayoutParams(0, -2, 1f))
        val qualityPill=pill("")
        resultsBar.addView(qualityPill)
        content.addView(resultsBar, LinearLayout.LayoutParams(-1, dp(51)))
        val frame = FrameLayout(activity)
        content.addView(frame, LinearLayout.LayoutParams(-1, 0, 1f))
        val availableWidth = activity.resources.configuration.screenWidthDp - if (wide) 282+chainWidth else 40
        val columns = if (availableWidth>=900) 3 else if(availableWidth>=580) 2 else 1
        val grid = RecyclerView(activity).apply {
            layoutManager = GridLayoutManager(activity, columns); clipToPadding = false; setPadding(0, 0, dp(1), dp(12))
            isVerticalScrollBarEnabled = false; itemAnimator = null
            addItemDecoration(object : RecyclerView.ItemDecoration() {
                override fun getItemOffsets(outRect: android.graphics.Rect, view: View, parent: RecyclerView, state: RecyclerView.State) {
                    val column = parent.getChildAdapterPosition(view).coerceAtLeast(0) % columns
                    outRect.left = column * dp(14) / columns
                    outRect.right = dp(14) - (column + 1) * dp(14) / columns
                    outRect.bottom = dp(14)
                }
            })
        }
        frame.addView(grid, FrameLayout.LayoutParams(-1, -1))
        val empty = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL; gravity = Gravity.CENTER; visibility = View.GONE
            addView(ImageView(activity).apply { setImageDrawable(BridgePresentation.icon(BridgePresentation.Symbol.SEARCH,muted)) },LinearLayout.LayoutParams(dp(32),dp(32)).apply { bottomMargin=dp(18) })
            addView(text("No matching add-ons", 23f, ink, true))
            addView(text("Try another name, model or category.", 15f, muted), LinearLayout.LayoutParams(-2, -2).apply { topMargin = dp(10) })
        }
        frame.addView(empty, FrameLayout.LayoutParams(-1, -1))

        class PresetHolder(val box: LinearLayout, val type: TextView, val status: TextView,
            val title: TextView, val detail: TextView, val action: TextView) : RecyclerView.ViewHolder(box)
        var visible = presets
        val adapter = object : RecyclerView.Adapter<PresetHolder>() {
            override fun getItemCount() = visible.size
            override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): PresetHolder {
                val box = LinearLayout(activity).apply {
                    orientation = LinearLayout.VERTICAL; setPadding(dp(20), dp(20), dp(20), dp(18))
                    layoutParams = RecyclerView.LayoutParams(-1, if(compactCards) -2 else dp(if (wide) 232 else 220))
                    if(compactCards) minimumHeight=dp(184)
                    isFocusable = true
                }
                val top = LinearLayout(activity).apply { gravity = Gravity.CENTER_VERTICAL }
                val type = text("", 10f, muted, true).apply { letterSpacing = 0.04f; maxLines = 1; ellipsize = TextUtils.TruncateAt.END }
                top.addView(type, LinearLayout.LayoutParams(0, -2, 1f))
                val status = text("", 10f, teal, true).apply { setPadding(dp(7),dp(4),dp(7),dp(4)) }
                top.addView(status, LinearLayout.LayoutParams(-2, -2).apply { leftMargin = dp(7) })
                box.addView(top)
                val title = text("", 19f, ink, true).apply { maxLines = 3; ellipsize = TextUtils.TruncateAt.END; setLineSpacing(dp(2).toFloat(), 1f) }
                box.addView(title, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(13) })
                val detail = text("", 13f, muted).apply { maxLines = 2; ellipsize = TextUtils.TruncateAt.END; setLineSpacing(dp(2).toFloat(), 1f) }
                box.addView(detail, (if(compactCards) LinearLayout.LayoutParams(-1,-2) else LinearLayout.LayoutParams(-1, 0, 1f)).apply { topMargin = dp(10) })
                val action = text("", 12f, teal, true).apply { gravity=Gravity.CENTER_VERTICAL; compoundDrawablePadding=dp(7) }
                box.addView(action, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(8) })
                return PresetHolder(box, type, status, title, detail, action)
            }
            override fun onBindViewHolder(holder: PresetHolder, position: Int) {
                val preset = visible[position]
                val selected = selections.any { BridgeApi.addonBase(it.id,items)==preset.baseId && it.enabled }
                holder.box.background = BridgePresentation.surface(activity,
                    if(selected) Color.rgb(24,47,63) else card,20,if(selected) teal else line)
                holder.box.isSelected=selected
                holder.type.text = preset.category.uppercase(Locale.ROOT)
                holder.status.text = when { selected -> "ON"; !preset.available -> "SETUP"; preset.recommended -> "BUNDLE"; else -> "" }
                holder.status.visibility=if(holder.status.text.isEmpty()) View.GONE else View.VISIBLE
                holder.status.background=shape(if(selected) Color.rgb(34,72,91) else if(!preset.available) Color.rgb(59,44,30) else Color.rgb(47,40,70),7)
                holder.status.setTextColor(if (!preset.available) amber else teal)
                holder.title.text = preset.name; holder.title.setTextColor(if (preset.available) ink else muted)
                holder.detail.text = if (preset.available) preset.description else preset.reason
                holder.detail.setTextColor(if (preset.available) muted else amber)
                holder.action.text = when { selected -> "Enabled in your chain"; !preset.available -> "Requires PC setup"; else -> "Add to your chain" }
                holder.action.setTextColor(if (preset.available) teal else muted)
                holder.action.setCompoundDrawablesRelative(BridgePresentation.icon(if(selected) BridgePresentation.Symbol.CHECK else if(preset.available) BridgePresentation.Symbol.PLUS else BridgePresentation.Symbol.SETTINGS,if(preset.available) teal else muted).apply {
                    setBounds(0,0,dp(17),dp(17))
                },null,null,null)
                holder.box.isFocusable = preset.available || selected
                holder.box.contentDescription = "${preset.name}, ${preset.category}. " + when {
                    !preset.available -> "Unavailable. ${preset.reason}"
                    selected -> "Enabled. Tap to switch off. ${preset.description}"
                    else -> "${preset.description} Add to chain."
                }
                holder.box.setOnClickListener(if (!preset.available && !selected) null else View.OnClickListener {
                    hideKeyboard(search)
                    val index=selections.indexOfFirst { BridgeApi.addonBase(it.id,items)==preset.baseId }
                    if(index<0) selections.add(BridgeApi.Addon(preset.id,true))
                    else selections[index]=selections[index].copy(enabled=!selections[index].enabled)
                    refresh()
                })
                holder.box.isClickable = preset.available || selected
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) holder.box.tooltipText =
                    if (preset.available) preset.rawName else preset.reason
            }
        }
        grid.adapter = adapter
        val compactFooter=activity.resources.configuration.screenWidthDp<600
        val footer=LinearLayout(activity).apply {
            orientation=if(compactFooter) LinearLayout.VERTICAL else LinearLayout.HORIZONTAL
            gravity=Gravity.CENTER_VERTICAL; background=shape(panel,18,line); setPadding(dp(16),dp(12),dp(12),dp(12))
        }
        val applyNote=text("Apply saves your chain and quality. Your playback position is kept.",12f,muted).apply { maxLines=3 }
        footer.addView(applyNote,if(compactFooter) LinearLayout.LayoutParams(-1,-2).apply { bottomMargin=dp(12) }
            else LinearLayout.LayoutParams(0,-2,1f).apply { rightMargin=dp(18) })
        val applyButton=Button(activity).apply {
            isAllCaps=false; textSize=15f; typeface=Typeface.create("sans-serif-medium",Typeface.NORMAL)
            setTextColor(Color.rgb(7,24,36)); background=BridgePresentation.surface(activity,teal,13,null)
            setPadding(dp(18),dp(10),dp(18),dp(10)); minHeight=dp(52); stateListAnimator=null
        }
        footer.addView(applyButton,LinearLayout.LayoutParams(if(compactFooter) -1 else dp(if(wide) 236 else 190),dp(52)))
        root.addView(footer,LinearLayout.LayoutParams(-1,-2).apply { topMargin=dp(14) })
        fun rebuildChain() {
            val enabled=selections.count { it.enabled }
            chainCount.text=if(enabled==0) "All processing off" else "$enabled enabled · top to bottom"
            applyButton.text=if(enabled==0) "Apply · processing off" else "Apply $enabled ${if(enabled==1) "add-on" else "add-ons"}"
            chainColumn.removeAllViews()
            if(selections.isEmpty()) chainColumn.addView(text("Add entries from the catalog, or Apply to stream without processing.",14f,muted))
            selections.forEachIndexed { index,entry ->
                val base=BridgeApi.addonBase(entry.id,items)
                val preset=presets.firstOrNull { it.baseId==base }
                val entryName=preset?.name ?: displayName(entry.id)
                val box=LinearLayout(activity).apply {
                    orientation=LinearLayout.VERTICAL; background=shape(if(entry.enabled) Color.rgb(26,43,61) else card,14,if(entry.enabled) Color.rgb(56,77,102) else line)
                    setPadding(dp(12),dp(14),dp(12),dp(8))
                }
                val chainTitle=LinearLayout(activity).apply { gravity=Gravity.TOP }
                chainTitle.addView(text("${index+1}",11f,if(entry.enabled) BridgePresentation.violet else muted,true).apply {
                    gravity=Gravity.CENTER; background=shape(Color.rgb(42,41,65),8)
                },LinearLayout.LayoutParams(dp(26),dp(26)).apply { rightMargin=dp(9) })
                chainTitle.addView(text(entryName,14f,if(entry.enabled) ink else muted,true).apply {
                    maxLines=3; ellipsize=TextUtils.TruncateAt.END; setLineSpacing(dp(2).toFloat(),1f)
                },LinearLayout.LayoutParams(0,-2,1f))
                chainTitle.addView(iconButton(BridgePresentation.Symbol.CLOSE,"Remove $entryName from chain").apply {
                    background=BridgePresentation.surface(activity,Color.TRANSPARENT,20,null)
                    setPadding(dp(11),dp(11),dp(11),dp(11))
                    if(Build.VERSION.SDK_INT>=Build.VERSION_CODES.O) tooltipText="Remove from chain"
                    setOnClickListener {
                        hideKeyboard(search)
                        // This editor owns a draft; only Apply persists the change.
                        if(index in selections.indices && selections[index]==entry) {
                            selections.removeAt(index)
                            refresh()
                        }
                    }
                },LinearLayout.LayoutParams(dp(40),dp(40)).apply { leftMargin=dp(4); topMargin=-dp(7) })
                box.addView(chainTitle)
                if(preset?.available==false) box.addView(text(preset.reason,11f,amber),LinearLayout.LayoutParams(-1,-2).apply { topMargin=dp(6) })
                val row=LinearLayout(activity).apply { gravity=Gravity.CENTER_VERTICAL }
                fun reorder(enabled: Boolean,move: Int): ImageButton = iconButton(
                    if(move<0) BridgePresentation.Symbol.UP else BridgePresentation.Symbol.DOWN,
                    "Move ${preset?.name ?: "add-on"} ${if(move<0) "up" else "down"}",enabled).apply {
                    setOnClickListener {
                        if(enabled) { val item=selections.removeAt(index); selections.add(index+move,item); refresh() }
                    }
                }
                row.addView(reorder(index>0,-1),LinearLayout.LayoutParams(dp(42),dp(44)))
                row.addView(reorder(index<selections.lastIndex,1),LinearLayout.LayoutParams(dp(42),dp(44)))
                val toggle=Switch(activity).apply {
                    text=if(entry.enabled) "On" else "Off"; textSize=12f; setTextColor(if(entry.enabled) teal else muted)
                    isChecked=entry.enabled; isEnabled=preset?.available==true || entry.enabled
                    thumbTintList=ColorStateList.valueOf(if(entry.enabled) teal else muted)
                    trackTintList=ColorStateList.valueOf(if(entry.enabled) Color.rgb(48,89,111) else Color.rgb(53,64,81))
                    switchPadding=dp(8)
                    contentDescription="${preset?.name ?: entry.id}: ${if(entry.enabled) "on" else "off"}"
                    setOnCheckedChangeListener { _,checked -> selections[index]=entry.copy(enabled=checked); refresh() }
                }
                row.addView(toggle,LinearLayout.LayoutParams(0,dp(44),1f).apply { leftMargin=dp(6) })
                box.addView(row,LinearLayout.LayoutParams(-1,-2).apply { topMargin=dp(5) })
                chainColumn.addView(box,LinearLayout.LayoutParams(-1,-2).apply { bottomMargin=dp(10) })
            }
        }
        fun rebuild() {
            highQuality.background=BridgePresentation.surface(activity,if(quality=="high") Color.rgb(31,57,76) else Color.TRANSPARENT,11,if(quality=="high") Color.rgb(61,96,121) else null)
            exactQuality.background=BridgePresentation.surface(activity,if(quality=="exact") Color.rgb(31,57,76) else Color.TRANSPARENT,11,if(quality=="exact") Color.rgb(61,96,121) else null)
            highQuality.setTextColor(if(quality=="high") teal else muted)
            exactQuality.setTextColor(if(quality=="exact") teal else muted)
            highQuality.isSelected=quality=="high"; exactQuality.isSelected=quality=="exact"
            qualityPill.text=if(quality=="high") "HIGH QUALITY" else "EXACT RGB"
            qualityDescription.text=if(quality=="high") "Visually near-lossless quality with a smaller stream."
                else "Every rendered RGB sample. Requires more bandwidth."
            val words = search.text.toString().trim().lowercase(Locale.ROOT).split(Regex("\\s+")).filter { it.isNotBlank() }
            visible = presets.filter { preset ->
                val haystack = "${preset.name} ${preset.rawName} ${preset.category} ${preset.description}".lowercase(Locale.ROOT)
                (category == "All add-ons" || category == preset.category) && words.all { it in haystack }
            }
            @Suppress("NotifyDataSetChanged")
            adapter.notifyDataSetChanged()
            empty.visibility = if (visible.isEmpty()) View.VISIBLE else View.GONE
            results.text = "${visible.size} ${if (visible.size == 1) "add-on" else "add-ons"}" +
                if (category == "All add-ons") " · All categories" else " · $category"
            clear.visibility = if (search.text.isNullOrEmpty()) View.GONE else View.VISIBLE
            categoryButtons.forEach { (name, button) ->
                val active = name == category
                button.setTextColor(if (active) teal else muted)
                button.background = BridgePresentation.surface(activity,if(active) Color.rgb(26,46,64) else Color.TRANSPARENT,13,if(active) Color.rgb(51,81,105) else null)
                button.isSelected = active
            }
            rebuildChain()
        }
        refresh={ rebuild() }
        clearAddons.setOnClickListener { selections=selections.map { it.copy(enabled=false) }.toMutableList(); hideKeyboard(search); rebuild() }
        applyButton.setOnClickListener {
            hideKeyboard(search)
            val mapped=selections.map { it.copy(id=BridgeApi.addonVariant(it.id,quality,items)) }
            val changed=quality!=initialQuality || mapped.filter { it.enabled }!=initialSelections.filter { it.enabled }
            BridgeApi.saveAddons(mapped,quality,items)
            dialog.dismiss()
            if(changed) onSelected(BridgeApi.profile)
        }
        highQuality.setOnClickListener {
            quality="high"; selections=selections.map { it.copy(id=BridgeApi.addonVariant(it.id,quality,items)) }.toMutableList()
            presets=catalog(items,quality); hideKeyboard(search); rebuild(); fadeResults(grid)
        }
        exactQuality.setOnClickListener {
            quality="exact"; selections=selections.map { it.copy(id=BridgeApi.addonVariant(it.id,quality,items)) }.toMutableList()
            presets=catalog(items,quality); hideKeyboard(search); rebuild(); fadeResults(grid)
        }
        categories.forEach { name ->
            val amount = if (name == "All add-ons") presets.size else presets.count { it.category == name }
            val button = text("$name   $amount", 14f, muted, true).apply {
                gravity = Gravity.CENTER_VERTICAL; setPadding(dp(14), 0, dp(12), 0); maxLines = 2; isFocusable = true
                setOnClickListener { category = name; hideKeyboard(search); rebuild(); fadeResults(grid) }
            }
            categoryButtons[name] = button
            categoryColumn.addView(button, LinearLayout.LayoutParams(if (wide) -1 else -2, dp(52)).apply {
                if (wide) bottomMargin = dp(6) else rightMargin = dp(8)
            })
        }
        search.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) = rebuild()
            override fun afterTextChanged(s: Editable?) = Unit
        })
        dialog.setContentView(root)
        dialog.window?.apply {
            setBackgroundDrawableResource(android.R.color.transparent)
            setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE or WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_HIDDEN)
            WindowCompat.setDecorFitsSystemWindows(this, false)
            WindowCompat.getInsetsController(this, root).apply { isAppearanceLightStatusBars = false; isAppearanceLightNavigationBars = false }
        }
        ViewCompat.setOnApplyWindowInsetsListener(root) { view, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            val keyboard = insets.getInsets(WindowInsetsCompat.Type.ime())
            view.setPadding(outerPadding + bars.left, dp(20) + bars.top, outerPadding + bars.right,
                dp(16) + maxOf(bars.bottom, keyboard.bottom))
            insets
        }
        rebuild(); dialog.show()
        dialog.window?.setLayout(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
        root.requestFocus(); ViewCompat.requestApplyInsets(root)
        BridgePresentation.enter(header); BridgePresentation.enter(modes,35); BridgePresentation.enter(body,65)
    }
}
