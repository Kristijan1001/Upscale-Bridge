package `is`.xyz.mpv.bridge

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.content.res.ColorStateList
import android.net.Uri
import android.os.Bundle
import android.os.Parcelable
import android.util.Log
import android.view.Gravity
import android.view.View
import android.widget.*
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import `is`.xyz.mpv.BridgeApi
import `is`.xyz.mpv.BridgeSession
import `is`.xyz.mpv.BridgeProfiles
import `is`.xyz.mpv.MPVActivity
import `is`.xyz.mpv.MainActivity
import org.json.JSONArray
import org.json.JSONObject

/** Tablet-first entry point; the original mpv player remains the playback activity. */
class BridgeActivity : Activity() {
    private lateinit var serverField: EditText
    private lateinit var codeField: EditText
    private lateinit var stateText: TextView
    private lateinit var profileButton: Button
    private lateinit var qualityLabel: TextView
    private lateinit var playButton: Button
    private lateinit var pairingButton: Button
    private lateinit var spinner: ProgressBar
    private var incoming: JSONObject? = null
    private var waitingForPlayer = false
    private var busy = false
    private var directPlayback = false
    private var connectionDetailsOpen = false
    private var statusChip: TextView? = null
    // "Continue on tablet": the PC reports what desktop MPV is playing.
    private var desktopCard: LinearLayout? = null
    private lateinit var desktopTitle: TextView
    private lateinit var desktopDetail: TextView
    private lateinit var desktopButton: Button
    private var desktopSupported = false
    private var desktopStarting = false
    private var localStarting = false
    private var desktopPolling = false
    private var desktopRequestInFlight = false
    private val handler = android.os.Handler(android.os.Looper.getMainLooper())
    private val desktopPoll = object : Runnable {
        override fun run() {
            if(!desktopPolling) return
            checkDesktop()
            handler.postDelayed(this,3000)
        }
    }
    private val ink = BridgePresentation.ink
    private val muted = BridgePresentation.muted
    private val teal = BridgePresentation.accent
    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        BridgeApi.initialize(this)
        waitingForPlayer = state?.getBoolean("waiting",false) ?: false
        incoming = state?.getString("request")?.let { JSONObject(it) } ?: readIncoming(intent)
        directPlayback=incoming!=null && BridgeApi.token.isNotBlank()
        if(directPlayback) buildOpeningScreen() else buildScreen()
        if (!waitingForPlayer && incoming != null && BridgeApi.token.isNotBlank()) {
            createSession()
        } else if (!directPlayback && BridgeApi.token.isNotBlank()) refreshProfiles()
    }
    override fun onResume() { super.onResume(); startDesktopPolling() }
    override fun onPause() { stopDesktopPolling(); super.onPause() }
    private fun startDesktopPolling() {
        if(directPlayback || BridgeApi.token.isBlank() || desktopCard==null || desktopPolling) return
        desktopPolling=true; handler.post(desktopPoll)
    }
    private fun stopDesktopPolling() { desktopPolling=false; handler.removeCallbacks(desktopPoll) }
    private fun checkDesktop() {
        if(desktopRequestInFlight || busy) return
        desktopRequestInFlight=true
        desktopExecutor.execute {
            val state=try { BridgeApi.request("GET","/api/desktop/playback") } catch(_: Exception) { null }
            runOnUiThread { desktopRequestInFlight=false; if(!isFinishing && !isDestroyed) showDesktop(state) }
        }
    }
    private fun clock(seconds: Double): String {
        val s=seconds.toLong().coerceAtLeast(0); val h=s/3600; val m=s%3600/60; val r=s%60
        return if(h>0) "%d:%02d:%02d".format(h,m,r) else "%d:%02d".format(m,r)
    }
    private fun showDesktop(state: JSONObject?) {
        val card=desktopCard ?: return
        if(state?.optBoolean("available")!=true) {
            if(card.visibility==View.VISIBLE) BridgePresentation.reveal(card,false)
            return
        }
        desktopTitle.text=state.optString("title")
        val position=state.optDouble("positionSeconds",0.0)
        val duration=state.optDouble("durationSeconds",0.0).takeUnless { it.isNaN() } ?: 0.0
        val time=if(duration>0) "${clock(position)} / ${clock(duration)}" else clock(position)
        desktopSupported=state.optBoolean("supported",true)
        val reason=state.optString("reason").takeUnless { it.isBlank() || it=="null" } ?: "This video can't be continued on the tablet."
        desktopDetail.text=if(desktopSupported) "$time · ${if(state.optBoolean("paused")) "Paused" else "Playing"} in MPV" else reason
        desktopButton.isEnabled=desktopSupported && !busy
        desktopButton.alpha=if(desktopSupported) 1f else .45f
        if(card.visibility!=View.VISIBLE) BridgePresentation.reveal(card,true)
    }
    private fun continueDesktop() {
        if(busy || !desktopSupported) return
        desktopStarting=true
        // The PC picks the file and pauses desktop MPV; the tablet never names a path.
        createSession(JSONObject().put("desktopHandoff",true).put("startSeconds",0).toString())
    }
    override fun onSaveInstanceState(out: Bundle) {
        super.onSaveInstanceState(out)
        out.putBoolean("waiting",waitingForPlayer)
        out.putString("request",incoming?.toString())
    }
    private fun localRequest(uri: Uri): JSONObject =
        // A file on this tablet: served to the PC by TabletSource when the session starts.
        JSONObject().put("tabletUri",uri.toString()).put("title",TabletSource.displayName(this,uri)).put("startSeconds",0)
    private fun linkRequest(link: String, title: String?): JSONObject =
        JSONObject().put("sourceUrl",link).put("title",title?.takeIf { it.isNotBlank() } ?: Uri.parse(link).lastPathSegment ?: "Video link")
            .put("startSeconds",0).put("subtitleUrls",JSONArray())
    private fun readIncoming(intent: Intent): JSONObject? {
        if (intent.action == Intent.ACTION_SEND) {
            @Suppress("DEPRECATION")
            val shared=intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM)
            if (shared!=null) return localRequest(shared)
            val text=intent.getStringExtra(Intent.EXTRA_TEXT) ?: return null
            val link=Regex("https?://\\S+").find(text)?.value ?: return null
            return linkRequest(link,intent.getStringExtra(Intent.EXTRA_SUBJECT))
        }
        if (intent.action != Intent.ACTION_VIEW || intent.data == null) return null
        val uri = intent.data!!
        if (uri.scheme in listOf("content","file")) return localRequest(uri)
        if (uri.scheme !in listOf("http","https")) return null
        val subtitles = JSONArray()
        val subtitleNames = JSONArray()
        val names = intent.getStringArrayExtra("subs.name") ?: emptyArray<String>()
        @Suppress("DEPRECATION")
        (intent.getParcelableArrayExtra("subs") ?: emptyArray<Parcelable>()).forEachIndexed { index, subtitle ->
            subtitles.put(subtitle.toString())
            // Jellyfin's display titles use the same positions as its Uri array.
            // Keep empty names too so catalog indices never shift.
            subtitleNames.put(names.getOrNull(index).orEmpty())
        }
        val selected = JSONArray()
        @Suppress("DEPRECATION")
        (intent.getParcelableArrayExtra("subs.enable") ?: emptyArray<Parcelable>()).forEach { selected.put(it.toString()) }
        @Suppress("DEPRECATION")
        val extraTypes=listOf("subs","subs.name","subs.filename","subs.enable","subtitles_location")
            .joinToString(",") { key -> "$key:${intent.extras?.get(key)?.javaClass?.name ?: "absent"}" }
        // Counts and Java types expose handoff omissions without logging media
        // URLs, credentials, subtitle titles, or other intent values.
        Log.i("BridgeIncoming","subtitle_urls=${subtitles.length()} subtitle_names=${names.size} selected_urls=${selected.length()} extra_types=$extraTypes")
        return JSONObject().put("sourceUrl",uri.toString())
            .put("title",intent.getStringExtra("title") ?: "Jellyfin video")
            .put("startSeconds",intent.getIntExtra("position",0).coerceAtLeast(0) / 1000.0)
            .put("subtitleUrls",subtitles).put("subtitleNames",subtitleNames).put("selectedSubtitleUrls",selected)
    }
    private fun bg(color: Int, radius: Int = 24): GradientDrawable = GradientDrawable().apply {
        setColor(color); cornerRadius=dp(radius).toFloat(); setStroke(dp(1),BridgePresentation.line)
    }
    private fun label(value: String, size: Float, color: Int = ink, bold: Boolean = false) = TextView(this).apply {
        text=value; textSize=size; setTextColor(color); if (bold) typeface=Typeface.create("sans-serif-medium",Typeface.NORMAL)
        setLineSpacing(dp(3).toFloat(),1f); includeFontPadding=false
    }
    private fun button(value: String, accent: Boolean = false) = Button(this).apply {
        text=value; isAllCaps=false; textSize=15f; setTextColor(if(accent) Color.rgb(7,24,36) else ink)
        typeface=Typeface.create("sans-serif-medium",Typeface.NORMAL)
        background=BridgePresentation.surface(this@BridgeActivity,if(accent) teal else BridgePresentation.raised,16,if(accent) null else BridgePresentation.line)
        minHeight=dp(54); stateListAnimator=null; setPadding(dp(18),dp(10),dp(18),dp(10))
    }
    private fun space(column: LinearLayout, h: Int) { column.addView(View(this),LinearLayout.LayoutParams(1,dp(h))) }
    private fun field(hintText: String, value: String="") = EditText(this).apply {
        hint=hintText; setText(value); textSize=17f; setTextColor(ink); setHintTextColor(muted)
        isSingleLine=true; background=bg(BridgePresentation.background,14); setPadding(dp(16),dp(12),dp(16),dp(12))
        inputType=android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
    }
    private fun iconButton(value: String, symbol: BridgePresentation.Symbol, accent: Boolean=false) = button(value,accent).apply {
        setCompoundDrawablesRelative(BridgePresentation.icon(symbol,if(accent) Color.rgb(7,24,36) else muted).apply { setBounds(0,0,dp(21),dp(21)) },null,null,null)
        compoundDrawablePadding=dp(10)
    }
    private fun eyebrow(value: String, color: Int=teal) = label(value,11f,color,true).apply { letterSpacing=.14f }
    private fun installContent(content: View, padding: Int) {
        val scene=FrameLayout(this)
        scene.addView(BridgeAtmosphere(this),FrameLayout.LayoutParams(-1,-1))
        scene.addView(content,FrameLayout.LayoutParams(-1,-1))
        WindowCompat.setDecorFitsSystemWindows(window,false)
        ViewCompat.setOnApplyWindowInsetsListener(content) { view,insets ->
            val bars=insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            val keyboard=insets.getInsets(WindowInsetsCompat.Type.ime())
            view.setPadding(dp(padding)+bars.left,dp(24)+bars.top,dp(padding)+bars.right,dp(24)+maxOf(bars.bottom,keyboard.bottom))
            insets
        }
        setContentView(scene)
        WindowCompat.getInsetsController(window,window.decorView).apply {
            isAppearanceLightStatusBars=false; isAppearanceLightNavigationBars=false
        }
        ViewCompat.requestApplyInsets(content)
    }
    private fun buildOpeningScreen() {
        // Paired external playback is a player handoff, not a settings visit.
        val frame=FrameLayout(this)
        val center=LinearLayout(this).apply {
            orientation=LinearLayout.VERTICAL; gravity=Gravity.CENTER
            setPadding(dp(32),dp(32),dp(32),dp(32))
        }
        center.addView(ImageView(this).apply {
            setImageResource(`is`.xyz.mpv.R.drawable.bridge_icon); background=bg(BridgePresentation.panel,24); setPadding(dp(14),dp(14),dp(14),dp(14))
        },LinearLayout.LayoutParams(dp(82),dp(82)))
        space(center,28)
        center.addView(eyebrow("UPSCALE BRIDGE")); space(center,14)
        center.addView(label(incoming?.optString("title").orEmpty(),if(resources.configuration.screenWidthDp>=760) 30f else 24f,ink,true).apply {
            gravity=Gravity.CENTER; maxLines=3; ellipsize=android.text.TextUtils.TruncateAt.END
        },LinearLayout.LayoutParams(-1,-2))
        space(center,24)
        spinner=ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply {
            isIndeterminate=true; indeterminateTintList=ColorStateList.valueOf(teal)
            progressTintList=ColorStateList.valueOf(teal)
        }
        center.addView(spinner,LinearLayout.LayoutParams(dp(180),dp(4)))
        space(center,20)
        stateText=label("Opening processed video…",14f,muted).apply { gravity=Gravity.CENTER }
        center.addView(stateText)
        frame.addView(center,FrameLayout.LayoutParams(dp(minOf(resources.configuration.screenWidthDp-48,760)),-2,Gravity.CENTER))
        frame.addView(button("Back to Jellyfin").apply { background=BridgePresentation.surface(this@BridgeActivity,Color.TRANSPARENT,16); setOnClickListener { finish() } },
            FrameLayout.LayoutParams(-2,dp(52),Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL).apply { bottomMargin=dp(10) })
        installContent(frame,24); BridgePresentation.enter(center)
    }
    private fun buildScreen() {
        val wide=resources.configuration.screenWidthDp>=840
        val paired=BridgeApi.token.isNotBlank()
        val scroll=ScrollView(this).apply { isFillViewport=true; isVerticalScrollBarEnabled=false; clipToPadding=false }
        val outer=LinearLayout(this).apply {
            orientation=LinearLayout.VERTICAL; isFocusableInTouchMode=true
            setPadding(0,dp(8),0,dp(12))
        }
        scroll.addView(outer)
        val header=LinearLayout(this).apply { gravity=Gravity.CENTER_VERTICAL }
        header.addView(ImageView(this).apply { setImageResource(`is`.xyz.mpv.R.drawable.bridge_icon) },LinearLayout.LayoutParams(dp(42),dp(42)))
        val brand=LinearLayout(this).apply { orientation=LinearLayout.VERTICAL }
        brand.addView(label("Upscale Bridge",21f,ink,true))
        brand.addView(label("TABLET COMPANION",10f,muted,true).apply { letterSpacing=.14f },LinearLayout.LayoutParams(-2,-2).apply { topMargin=dp(5) })
        header.addView(brand,LinearLayout.LayoutParams(0,-2,1f).apply { leftMargin=dp(14) })
        statusChip=label(if(paired) "Paired" else "Setup",12f,teal,true).apply {
            gravity=Gravity.CENTER; background=bg(BridgePresentation.panel,20); setPadding(dp(15),dp(9),dp(15),dp(9))
            setCompoundDrawablesRelative(BridgePresentation.icon(if(paired) BridgePresentation.Symbol.CHECK else BridgePresentation.Symbol.LINK,teal).apply { setBounds(0,0,dp(15),dp(15)) },null,null,null)
            compoundDrawablePadding=dp(7)
        }
        header.addView(statusChip)
        outer.addView(header); space(outer,if(wide) 40 else 30)
        val desktop=LinearLayout(this).apply {
            orientation=LinearLayout.VERTICAL; background=bg(BridgePresentation.panel,26); visibility=View.GONE
            setPadding(dp(if(wide) 28 else 22),dp(22),dp(if(wide) 28 else 22),dp(22))
        }
        val desktopRow=LinearLayout(this).apply { gravity=Gravity.CENTER_VERTICAL; orientation=if(wide) LinearLayout.HORIZONTAL else LinearLayout.VERTICAL }
        val desktopText=LinearLayout(this).apply { orientation=LinearLayout.VERTICAL }
        desktopText.addView(eyebrow("PLAYING ON YOUR PC",BridgePresentation.violet))
        desktopTitle=label("",20f,ink,true).apply { maxLines=2; ellipsize=android.text.TextUtils.TruncateAt.END }
        desktopText.addView(desktopTitle,LinearLayout.LayoutParams(-1,-2).apply { topMargin=dp(10) })
        desktopDetail=label("",13f,muted)
        desktopText.addView(desktopDetail,LinearLayout.LayoutParams(-1,-2).apply { topMargin=dp(6) })
        desktopRow.addView(desktopText,if(wide) LinearLayout.LayoutParams(0,-2,1f) else LinearLayout.LayoutParams(-1,-2))
        desktopButton=iconButton("Continue on tablet",BridgePresentation.Symbol.TABLET,true).apply {
            contentDescription="Pause the PC and continue this video on the tablet"
            setOnClickListener { continueDesktop() }
        }
        desktopRow.addView(desktopButton,if(wide) LinearLayout.LayoutParams(-2,dp(56)).apply { leftMargin=dp(24) }
            else LinearLayout.LayoutParams(-1,dp(56)).apply { topMargin=dp(18) })
        desktop.addView(desktopRow)
        outer.addView(desktop,LinearLayout.LayoutParams(-1,-2).apply { bottomMargin=dp(if(wide) 28 else 22) })
        desktopCard=desktop
        val columns=LinearLayout(this).apply { orientation=if(wide) LinearLayout.HORIZONTAL else LinearLayout.VERTICAL }
        outer.addView(columns,LinearLayout.LayoutParams(-1,-2))
        val intro=LinearLayout(this).apply { orientation=LinearLayout.VERTICAL; setPadding(0,dp(6),if(wide) dp(40) else 0,dp(28)) }
        columns.addView(intro,if(wide) LinearLayout.LayoutParams(0,-2,1f) else LinearLayout.LayoutParams(-1,-2))
        intro.addView(eyebrow(if(paired) "YOUR CINEMA, CONNECTED" else "A BETTER PICTURE AWAITS")); space(intro,18)
        intro.addView(label(if(incoming==null) "Made for the\nbigger picture." else "Ready for\nyour next scene.",if(wide) 43f else 34f,ink,true).apply {
            setLineSpacing(dp(2).toFloat(),1f); typeface=Typeface.create("sans-serif",Typeface.NORMAL)
        }); space(intro,18)
        intro.addView(label("Your PC does the rendering. Your tablet brings it to life. Play from Jellyfin, continue what mpv is playing on your PC, or send any video from this tablet through your own processing chain.",16f,muted).apply { maxWidth=dp(430) }); space(intro,30)
        val pipeline=LinearLayout(this).apply {
            gravity=Gravity.CENTER_VERTICAL; background=bg(BridgePresentation.panel,22)
            setPadding(dp(18),dp(22),dp(18),dp(22))
        }
        fun stage(name: String, caption: String, symbol: BridgePresentation.Symbol, color: Int): LinearLayout = LinearLayout(this).apply {
            orientation=LinearLayout.VERTICAL; gravity=Gravity.CENTER
            addView(ImageView(this@BridgeActivity).apply { setImageDrawable(BridgePresentation.icon(symbol,color)) },LinearLayout.LayoutParams(dp(29),dp(29)))
            addView(label(name,13f,ink,true),LinearLayout.LayoutParams(-2,-2).apply { topMargin=dp(12) })
            addView(label(caption,10f,muted),LinearLayout.LayoutParams(-2,-2).apply { topMargin=dp(5) })
        }
        pipeline.addView(stage("Any video","Jellyfin · PC · tablet",BridgePresentation.Symbol.PLAY,muted),LinearLayout.LayoutParams(0,-2,1f))
        pipeline.addView(ImageView(this).apply { setImageDrawable(BridgePresentation.icon(BridgePresentation.Symbol.CHEVRON,BridgePresentation.line)) },LinearLayout.LayoutParams(dp(18),dp(18)))
        pipeline.addView(stage("PC engine","Render & upscale",BridgePresentation.Symbol.PC,BridgePresentation.violet),LinearLayout.LayoutParams(0,-2,1f))
        pipeline.addView(ImageView(this).apply { setImageDrawable(BridgePresentation.icon(BridgePresentation.Symbol.CHEVRON,BridgePresentation.line)) },LinearLayout.LayoutParams(dp(18),dp(18)))
        pipeline.addView(stage("Your tablet","Enjoy the detail",BridgePresentation.Symbol.TABLET,teal),LinearLayout.LayoutParams(0,-2,1f))
        intro.addView(pipeline,LinearLayout.LayoutParams(-1,-2)); space(intro,20)
        intro.addView(label("Full rendered resolution · Hardware playback\nStyled subtitles · Multiple audio tracks",12f,muted).apply { setLineSpacing(dp(6).toFloat(),1f) })
        val card=LinearLayout(this).apply {
            orientation=LinearLayout.VERTICAL; background=bg(BridgePresentation.panel,26)
            setPadding(dp(if(wide) 28 else 22),dp(28),dp(if(wide) 28 else 22),dp(24))
        }
        columns.addView(card,if(wide) LinearLayout.LayoutParams(0,-2,1f) else LinearLayout.LayoutParams(-1,-2))
        card.addView(eyebrow("CONNECTION & PLAYBACK",muted)); space(card,12)
        card.addView(label(if(incoming!=null) "Continue to your video" else if(paired) "Your viewing setup" else "Connect your PC",25f,ink,true)); space(card,10)
        card.addView(label(incoming?.optString("title") ?: if(paired) "Your pairing is saved. Videos open straight into the player." else "Enter the local address and pairing code shown by the PC app.",14f,muted)); space(card,24)
        val addressHeading=LinearLayout(this).apply { gravity=Gravity.CENTER_VERTICAL }
        addressHeading.addView(eyebrow("PC BRIDGE",muted),LinearLayout.LayoutParams(0,-2,1f))
        val manage=label(if(connectionDetailsOpen) "Hide pairing" else "Pair a PC",12f,teal,true).apply {
            gravity=Gravity.CENTER; background=BridgePresentation.surface(this@BridgeActivity,Color.TRANSPARENT,10,null)
            setPadding(dp(10),0,dp(10),0); isFocusable=true
        }
        if(paired) addressHeading.addView(manage,LinearLayout.LayoutParams(-2,dp(40)))
        card.addView(addressHeading); space(card,8)
        serverField=field("http://192.168.1.10:8765",BridgeApi.server).apply {
            inputType=android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_VARIATION_URI
            contentDescription="PC bridge address"
        }
        card.addView(serverField,LinearLayout.LayoutParams(-1,dp(58)))
        val pairingDetails=LinearLayout(this).apply {
            orientation=LinearLayout.VERTICAL; visibility=if(!paired || connectionDetailsOpen) View.VISIBLE else View.GONE
        }
        space(pairingDetails,16); pairingDetails.addView(eyebrow("PAIRING CODE",muted)); space(pairingDetails,8)
        codeField=field("Code shown on your PC").apply { contentDescription="PC pairing code" }
        pairingDetails.addView(codeField,LinearLayout.LayoutParams(-1,dp(58))); space(pairingDetails,12)
        pairingButton=iconButton("Pair with PC",BridgePresentation.Symbol.LINK)
        pairingButton.setOnClickListener { pair() }; pairingDetails.addView(pairingButton,LinearLayout.LayoutParams(-1,dp(54)))
        card.addView(pairingDetails)
        manage.setOnClickListener {
            connectionDetailsOpen=!connectionDetailsOpen
            manage.text=if(connectionDetailsOpen) "Hide pairing" else "Pair a PC"
            BridgePresentation.reveal(pairingDetails,connectionDetailsOpen)
        }
        space(card,26)
        card.addView(View(this).apply { setBackgroundColor(BridgePresentation.line) },LinearLayout.LayoutParams(-1,dp(1))); space(card,22)
        val profileHeading=LinearLayout(this).apply { gravity=Gravity.CENTER_VERTICAL }
        profileHeading.addView(eyebrow("PROCESSING CHAIN",muted),LinearLayout.LayoutParams(0,-2,1f))
        qualityLabel=label(if(BridgeApi.exactRgb) "EXACT RGB" else "HIGH QUALITY",10f,teal,true).apply {
            background=BridgePresentation.shape(this@BridgeActivity,Color.rgb(25,48,63),7); setPadding(dp(8),dp(5),dp(8),dp(5)); letterSpacing=.04f
        }
        profileHeading.addView(qualityLabel); card.addView(profileHeading); space(card,12)
        profileButton=iconButton(BridgeProfiles.summaryName(),BridgePresentation.Symbol.LAYERS).apply {
            gravity=Gravity.CENTER_VERTICAL or Gravity.START; maxLines=2; ellipsize=android.text.TextUtils.TruncateAt.END
            setCompoundDrawablesRelative(BridgePresentation.icon(BridgePresentation.Symbol.LAYERS,BridgePresentation.violet).apply { setBounds(0,0,dp(23),dp(23)) },null,BridgePresentation.icon(BridgePresentation.Symbol.CHEVRON,muted).apply { setBounds(0,0,dp(18),dp(18)) },null)
            contentDescription="Manage processing add-ons. Current: ${BridgeProfiles.summaryName()}"
        }
        profileButton.setOnClickListener { pickProfile() }; card.addView(profileButton,LinearLayout.LayoutParams(-1,dp(74))); space(card,8)
        card.addView(label("Combine add-ons, adjust their order, and make it yours.",12f,muted)); space(card,24)
        playButton=iconButton(if(incoming==null) "Check connection" else "Play on this tablet",if(incoming==null) BridgePresentation.Symbol.LINK else BridgePresentation.Symbol.PLAY,true)
        playButton.setOnClickListener { if(incoming==null) refreshProfiles() else createSession() }
        card.addView(playButton,LinearLayout.LayoutParams(-1,dp(56))); space(card,12)
        if(incoming==null) {
            // A video stored on this tablet, processed by the PC like any other.
            val local=iconButton("Play a video from this tablet",BridgePresentation.Symbol.TABLET)
            local.setOnClickListener {
                if(busy) return@setOnClickListener
                if(BridgeApi.token.isBlank()) { loading(false,"Pair with your PC first."); return@setOnClickListener }
                try {
                    @Suppress("DEPRECATION")
                    startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT).apply { addCategory(Intent.CATEGORY_OPENABLE); type="video/*" },705)
                } catch(_: Exception) { loading(false,"No file picker is available on this tablet.") }
            }
            card.addView(local,LinearLayout.LayoutParams(-1,dp(56))); space(card,16)
        }
        val statusRow=LinearLayout(this).apply { gravity=Gravity.CENTER_VERTICAL }
        spinner=ProgressBar(this).apply { visibility=View.GONE; indeterminateTintList=ColorStateList.valueOf(teal) }
        statusRow.addView(spinner,LinearLayout.LayoutParams(dp(20),dp(20)).apply { rightMargin=dp(10) })
        stateText=label(if(!paired) "Pair once, then choose Upscale Bridge in Jellyfin." else "Paired. Ready when you press Play in Jellyfin.",12f,muted)
        statusRow.addView(stateText,LinearLayout.LayoutParams(0,-2,1f)); card.addView(statusRow)
        space(outer,24)
        val foot=LinearLayout(this).apply { gravity=Gravity.CENTER_VERTICAL; orientation=if(resources.configuration.screenWidthDp<540) LinearLayout.VERTICAL else LinearLayout.HORIZONTAL }
        val help=iconButton("How to play",BridgePresentation.Symbol.HELP).apply { background=BridgePresentation.surface(this@BridgeActivity,Color.TRANSPARENT,14,null) }
        help.setOnClickListener { AlertDialog.Builder(this).setTitle("Three ways to play").setMessage(
            "From Jellyfin\n" +
            "In Jellyfin settings choose Client settings, Video player type, External player. Then pick Upscale Bridge when you play a video. Your position returns to Jellyfin when you exit.\n\n" +
            "From mpv on your PC\n" +
            "Start a video in mpv with the Upscale Bridge script (included in HyperMPV). Tap Continue on tablet here. When you leave the player, mpv jumps to the episode and time you stopped at.\n\n" +
            "From this tablet\n" +
            "Tap Play a video from this tablet, or use Open with or Share from any app. The PC processes the video and streams it back.\n\n" +
            "Keep the PC bridge running.").setPositiveButton("Got it",null).show() }
        foot.addView(help,LinearLayout.LayoutParams(if(foot.orientation==LinearLayout.VERTICAL) -1 else -2,dp(50)))
        val local=iconButton("Player settings",BridgePresentation.Symbol.SETTINGS).apply { background=BridgePresentation.surface(this@BridgeActivity,Color.TRANSPARENT,14,null) }
        local.setOnClickListener { startActivity(Intent(this,`is`.xyz.mpv.preferences.PreferenceActivity::class.java)) }
        foot.addView(local,LinearLayout.LayoutParams(if(foot.orientation==LinearLayout.VERTICAL) -1 else -2,dp(50)).apply { if(foot.orientation==LinearLayout.HORIZONTAL) leftMargin=dp(10) })
        outer.addView(foot)
        installContent(scroll,if(wide) 40 else 22)
        BridgePresentation.enter(header); BridgePresentation.enter(intro,45); BridgePresentation.enter(card,90)
        outer.requestFocus()
    }
    private fun loading(active: Boolean, message: String) {
        busy=active; stateText.text=message; spinner.visibility=if(active) View.VISIBLE else View.GONE
        statusChip?.apply {
            text=if(active) "Connecting" else if(BridgeApi.token.isBlank()) "Setup" else "Paired"
            setCompoundDrawablesRelative(BridgePresentation.icon(if(!active && BridgeApi.token.isNotBlank()) BridgePresentation.Symbol.CHECK else BridgePresentation.Symbol.LINK,teal).apply {
                setBounds(0,0,dp(15),dp(15))
            },null,null,null)
        }
        if(::pairingButton.isInitialized) pairingButton.isEnabled=!active
        if(::playButton.isInitialized) playButton.isEnabled=!active
        if(::profileButton.isInitialized) profileButton.isEnabled=!active
        if(::serverField.isInitialized) serverField.isEnabled=!active
        if(::codeField.isInitialized) codeField.isEnabled=!active
        if(::desktopButton.isInitialized) desktopButton.isEnabled=!active && desktopSupported
    }
    private fun work(message: String, task: () -> Unit) {
        if(busy) return
        loading(true,message)
        BridgeApi.executor.execute { try { task() } catch(e: Exception) { runOnUiThread {
            if(!isFinishing && !isDestroyed) {
                val message=e.message ?: "Cannot reach the PC bridge."
                loading(false,message)
                if(directPlayback) AlertDialog.Builder(this).setTitle("Unable to open video").setMessage(message)
                    .setPositiveButton("Retry") { _,_ -> createSession() }
                    .setNeutralButton("Connection settings") { _,_ -> directPlayback=false; buildScreen(); loading(false,message) }
                    .setNegativeButton("Back to Jellyfin") { _,_ -> finish() }.show()
                else if(desktopStarting || localStarting) {
                    val title=if(localStarting) "Couldn't play this video" else "Couldn't continue on the tablet"
                    desktopStarting=false; localStarting=false
                    TabletSource.stop()
                    AlertDialog.Builder(this).setTitle(title).setMessage(message)
                        .setPositiveButton("OK",null).show()
                }
            }
        } } }
    }
    private fun pair() {
        val address=serverField.text.toString(); val code=codeField.text.toString().trim()
        work("Connecting to your PC…") {
            BridgeApi.server=address
            val response=BridgeApi.request("POST","/api/pair",JSONObject().put("code",code).put("deviceName",android.os.Build.MODEL),false)
            BridgeApi.token=response.getString("token")
            val items=response.optJSONArray("profiles") ?: BridgeApi.request("GET","/api/profiles").getJSONArray("profiles")
            BridgeApi.profiles=items
            BridgeApi.ensureSupportedProfile(items)
            runOnUiThread { codeField.setText(""); updateProfileButton(); loading(false,"Paired with your PC. ${BridgeProfiles.count(items)} presets available.") }
        }
    }
    private fun refreshProfiles() {
        val address=serverField.text.toString()
        work("Checking connection & profiles…") {
            BridgeApi.server=address
            val health=BridgeApi.request("GET","/api/health",authorized=false)
            if(BridgeApi.token.isBlank() && health.optBoolean("requiresPairing",true)) throw IllegalStateException("PC is online. Enter its pairing code to connect.")
            val items=BridgeApi.request("GET","/api/profiles").getJSONArray("profiles")
            BridgeApi.profiles=items
            BridgeApi.ensureSupportedProfile(items)
            runOnUiThread { updateProfileButton(); loading(false,"PC online · ${BridgeProfiles.count(items)} presets · ${health.optString("version")}") }
        }
    }
    private fun updateProfileButton() {
        if(!::profileButton.isInitialized) return
        profileButton.text=BridgeProfiles.summaryName()
        profileButton.contentDescription="Manage processing add-ons. Current: ${BridgeProfiles.summaryName()}"
        qualityLabel.text=if(BridgeApi.exactRgb) "EXACT RGB" else "HIGH QUALITY"
    }
    private fun pickProfile() {
        val items=BridgeApi.profiles
        if(items.length()==0) { refreshProfiles(); return }
        BridgeProfiles.show(this) { _ -> updateProfileButton() }
    }
    private fun createSession(sourceOverride: String? = null) {
        val address=if(::serverField.isInitialized) serverField.text.toString() else BridgeApi.server
        val sourceRequest=sourceOverride ?: incoming?.toString()
        val addons=BridgeApi.addonSelections(); val quality=BridgeApi.streamQuality
        work("Starting ${BridgeProfiles.summaryName()} on your PC…") {
            BridgeApi.server=address
            if(isFinishing || isDestroyed) return@work
            // A saved catalog is enough to start. Refresh it independently after
            // opening so a metadata timeout cannot hold up the next video.
            val cached=BridgeApi.profiles
            val items=if(cached.length()>0) cached else BridgeApi.request("GET","/api/profiles").getJSONArray("profiles")
            BridgeApi.profiles=items
            BridgeApi.saveAddons(addons,quality,items)
            val req=JSONObject(sourceRequest ?: throw IllegalStateException("Start a video from Jellyfin first."))
            if(req.has("tabletUri")) {
                // Serve the chosen tablet file to the PC; re-created sessions
                // (seeks, tracks, presets) reuse this same address.
                val uri=Uri.parse(req.getString("tabletUri")); req.remove("tabletUri")
                req.put("tabletSource",TabletSource.start(this,uri,address))
            }
            req.put("profileId",BridgeApi.profile)
                .put("profileIds",BridgeApi.enabledProfileIds()).put("quality",BridgeApi.streamQuality)
            runOnUiThread { if(!isFinishing && !isDestroyed) updateProfileButton() }
            if(isFinishing || isDestroyed) return@work
            val session=BridgeApi.request("POST","/api/sessions",req)
            if(req.optBoolean("desktopHandoff")) {
                // Seeks and track/preset changes re-create the session from this
                // opaque reference, at the tablet's position, not the PC's.
                req.remove("desktopHandoff")
                req.put("desktopSource",session.getString("desktopSource")).put("title",session.optString("title"))
            }
            try { BridgeSession.validateStream(session) }
            catch(e: Exception) {
                try { BridgeApi.request("DELETE","/api/sessions/${session.optString("id")}") } catch(_: Exception) { }
                throw e
            }
            runOnUiThread {
                if(isFinishing || isDestroyed) {
                    BridgeApi.cleanupExecutor.execute { try { BridgeApi.request("DELETE","/api/sessions/${session.optString("id")}") } catch(_: Exception) { } }
                    return@runOnUiThread
                }
                desktopStarting=false; localStarting=false
                loading(false,"Opening mpv…"); waitingForPlayer=true
                startActivityForResult(Intent(this,MPVActivity::class.java).apply {
                    action=Intent.ACTION_VIEW; setDataAndType(Uri.parse(session.getString("streamUrl")),"video/*")
                    putExtra("title",req.optString("title")); putExtra("bridge_session",session.toString()); putExtra("bridge_request",req.toString())
                },704)
                BridgeApi.refreshCatalogInBackground()
            }
        }
    }
    @Deprecated("Activity result compatibility with Jellyfin")
    override fun onActivityResult(requestCode: Int,resultCode: Int,data: Intent?) {
        super.onActivityResult(requestCode,resultCode,data)
        if(requestCode==704) {
            waitingForPlayer=false
            TabletSource.stop()  // the player closed; stop serving any tablet file
            if(incoming!=null) { setResult(resultCode,data); finish() }
        }
        if(requestCode==705 && resultCode==RESULT_OK) {
            val uri=data?.data ?: return
            runCatching { contentResolver.takePersistableUriPermission(uri,Intent.FLAG_GRANT_READ_URI_PERMISSION) }
            localStarting=true
            createSession(JSONObject().put("tabletUri",uri.toString()).put("title",TabletSource.displayName(this,uri)).put("startSeconds",0).toString())
        }
    }
    companion object {
        private val desktopExecutor=java.util.concurrent.Executors.newSingleThreadExecutor()
    }
}
