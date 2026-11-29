package `is`.xyz.mpv

import android.app.Dialog
import android.content.Intent
import android.graphics.Typeface
import android.media.MediaCodecList
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import android.view.Gravity
import android.view.View
import android.widget.*
import org.json.JSONArray
import org.json.JSONObject
import java.lang.ref.WeakReference
import java.util.Locale
import kotlin.math.roundToLong

/** Source-clock mapping and PC controls around the unchanged libmpv decoding/rendering path. */
internal object BridgeSession {
    private val main=Handler(Looper.getMainLooper())
    private var owner=WeakReference<MPVActivity>(null)
    @Volatile var active=false; private set
    @Volatile var offset=0.0; private set
    @Volatile var duration=0.0; private set
    @Volatile var actualPosition=0.0; private set
    @Volatile private var loading=false
    @Volatile private var desiredPosition=0.0
    @Volatile private var sessionId=""
    @Volatile private var remoteLease=Pair("","")
    private var request=JSONObject()
    @Volatile private var sourceTitle: String?=null
    private var lastProgress=0L
    private var lastSyncLog=0L
    private var progressInFlight: Int?=null
    private data class ClientBuffer(val position: Double,val paused: Boolean,val buffering: Boolean,val cacheSeconds: Double?)
    @Volatile private var clientBuffer: ClientBuffer?=null
    private data class PcBuffer(
        val receivedAt: Long,val encodedSeconds: Double?,val bufferedSeconds: Double?,
        val reportedPosition: Double?,val fps: Double?,val outputFps: Double?,val rateWindowSeconds: Double?,val updatedUnixSeconds: Double?,
        val processingPaused: Boolean,val videoComplete: Boolean,
    )
    private var pcBuffer: PcBuffer?=null
    @Volatile private var generation=0
    @Volatile private var expectedStreamUrl: String?=null
    private var awaitingFile=true
    private var paused=false
    private var lastSentPause: Boolean?=null
    private var errorVisible=false
    private var completed=false
    var repeatMode=0
        internal set
    private var interruptedStream=false
    private var recoveryAttempts=0
    // Seek watchdog: a replacement stream that never opens is retried instead
    // of leaving the player waiting forever (seen after rapid double seeks).
    private var openingStarted=0L
    private var openingRetries=0
    // In-buffer seek: the target is already in mpv's cache of this stream, so
    // mpv seeks there itself instead of the PC starting a new render.
    private var cacheSeekTarget: Double?=null
    private var cacheSeekStarted=0L
    private const val CACHE_SEEK_MARGIN=1.0
    // A seek on an open AAudio output (pause + flush + start) leaves its
    // playback clock stale: sound plays, the picture (timed to the audio
    // clock) freezes, then resumes out of sync. A new PC stream always got a
    // fresh audio output; seeks inside the stream get one too.
    private var audioReloadedAt=0L
    // PC engine restart recovery: wait for the PC, then re-create the session
    // (the engine forgets sessions when it restarts) at the same position.
    private var reconnectAttempts=0
    private var recreateSession=false
    private var recoveryPosition=0.0
    private var videoFormat=""
    private var transportChecked=false
    @Volatile private var subtitleBaseDelay=0.0
    private var subtitleAdjustment=0.0
    private var secondarySubtitleAdjustment=0.0
    private var subtitleClockInitialized=false
    private var selectedAudio: String?=null
    private var selectedSubtitle: String?=null
    private var selectedSecondarySubtitle: String?=null
    private var statusLabel: TextView?=null
    private var panel: BridgeLoadingPanel?=null
    private var profileChip: Button?=null
    private var rewindControl: ImageButton?=null
    private var forwardControl: ImageButton?=null
    private var sessionDialog: Dialog?=null
    private var pendingSeek: Runnable?=null
    private var queuedSeek: Double?=null
    // Native end/property events from the outgoing stream can arrive while its
    // replacement is opening. This tracks readiness without delaying a seek.
    private var nativeStreamOpening=true
    private var pendingProfile: String?=null
    private var pendingComposition: String?=null
    private var pendingTrackChange: String?=null
    private var sourceTracks=JSONArray()
    private var sourceAudioIndex: Int?=null
    private var sourceSubtitleIndex: Int?=null
    private var inlineSubtitles=false
    private var lastCatalogLog=""
    private var loadingStarted=0L
    private var waitingForFirstFrame=false
    private var firstFrameWaitStarted=0L
    private var pendingSubtitles=JSONArray()
    private var subtitleState="none"
    private var subtitlePreparationSeconds: Double?=null
    private var subtitleStatusLabel: TextView?=null
    private val queuedSubtitleUrls=mutableSetOf<String>()
    private val attachedSubtitleUrls=mutableSetOf<String>()
    private val staleSubtitleUrls=mutableSetOf<String>()
    private var subtitleAttachFailed=false
    private var lastSentBackground=false
    private var lastStatusPoll=0L
    private var statusInFlight: Int?=null
    private val hardwareHevcSizes by lazy {
        runCatching {
            MediaCodecList(MediaCodecList.ALL_CODECS).codecInfos.filter { codec ->
                !codec.isEncoder && codec.supportedTypes.any { it.equals("video/hevc",true) } &&
                    if(Build.VERSION.SDK_INT>=29) codec.isHardwareAccelerated
                    else !codec.name.startsWith("OMX.google.",true) && !codec.name.startsWith("c2.android.",true)
            }.mapNotNull { codec -> runCatching { codec.getCapabilitiesForType("video/hevc").videoCapabilities }.getOrNull() }
        }.getOrNull()
    }
    private val backgroundCleanup=Runnable {
        if(active && lastSentBackground) {
            val activity=owner.get()
            if(activity!=null) activity.bridgeFinish() else detach()
        }
    }

    fun validateStream(session: JSONObject) {
        val format=session.optString("videoFormat").lowercase()
        require(BridgeTransport.supported(format)) { "The PC must send a supported HEVC stream. Update the PC bridge and tablet app." }
        val url=android.net.Uri.parse(session.getString("streamUrl"))
        require(url.scheme in listOf("http","https") && !url.host.isNullOrBlank()) { "The PC must return an absolute HTTP playback address reachable from the tablet." }
        validateHardwareExtent(session)
    }
    private fun validateHardwareExtent(session: JSONObject) {
        val processing=session.optJSONObject("processing")
        val width=session.optInt("width",0)
        val height=session.optInt("height",0)
        val format=session.optString("videoFormat")
        val encodedWidth=processing?.optInt("encodedWidth",0)?.takeIf { it>0 }
            ?: if(format==BridgeTransport.RGB_PLANES || format==BridgeTransport.RGB_ATLAS) width*2 else width
        val encodedHeight=processing?.optInt("encodedHeight",0)?.takeIf { it>0 }
            ?: if(format==BridgeTransport.RGB_ATLAS) height*2 else height
        if(encodedWidth<=0 || encodedHeight<=0) return
        val codecs=hardwareHevcSizes ?: return // Native diagnostics handle unavailable driver metadata.
        require(codecs.any { runCatching { it.isSizeSupported(encodedWidth,encodedHeight) }.getOrDefault(false) }) {
            "The PC rendered ${encodedWidth}×$encodedHeight, which this tablet's HEVC hardware decoder does not support. Choose a compatible processing chain."
        }
    }
    fun adopt(activity: MPVActivity,intent: Intent) {
        BridgeApi.initialize(activity)
        val data=intent.getStringExtra("bridge_session") ?: return
        val session=JSONObject(data); validateStream(session)
        active=false; generation++
        request=JSONObject(intent.getStringExtra("bridge_request") ?: "{}")
        sourceTitle=sequenceOf(request.optString("title"),intent.getStringExtra("title"),session.optString("title"))
            .filterNotNull().map { it.trim() }
            .firstOrNull { it.isNotEmpty() && it!="null" && !it.startsWith("http://",true) && !it.startsWith("https://",true) }
            ?.take(512) ?: "Jellyfin video"
        request.put("title",sourceTitle)
        owner=WeakReference(activity); active=true; completed=false; errorVisible=false; repeatMode=0
        interruptedStream=false; recoveryAttempts=0; recoveryPosition=0.0
        paused=false; lastSentBackground=false; lastProgress=0L; lastStatusPoll=0L
        main.removeCallbacks(backgroundCleanup)
        sessionId=session.getString("id"); offset=session.optDouble("startSeconds",0.0)
        rememberRemoteGeneration(session)
        duration=session.optDouble("durationSeconds",0.0); actualPosition=offset; desiredPosition=offset
        loading=true; loadingStarted=System.currentTimeMillis(); lastSentPause=null
        pendingSeek?.let { main.removeCallbacks(it) }; pendingSeek=null; queuedSeek=null
        main.removeCallbacks(tick)
        expectedStreamUrl=null; awaitingFile=true; nativeStreamOpening=true; cacheSeekTarget=null
        waitingForFirstFrame=false; firstFrameWaitStarted=0L
        resetBufferingState()
        sourceTracks=JSONArray(); sourceAudioIndex=null; sourceSubtitleIndex=null; inlineSubtitles=false; lastCatalogLog=""
        updateDesktopPlaylist(session)
        updateSourceTracks(session)
        updateSubtitleState(session,true)
        pendingProfile=null; pendingComposition=null; pendingTrackChange=null
        videoFormat=session.optString("videoFormat").lowercase(); transportChecked=false
        subtitleClockInitialized=false
        selectedAudio=if(request.has("audioStreamIndex") && request.optInt("audioStreamIndex",0)==-1) "no" else null
        selectedSubtitle=if(request.has("subtitleStreamIndex") && request.optInt("subtitleStreamIndex",0)==-1) "no" else null
        selectedSecondarySubtitle=null
        if(inlineSubtitles) resetInlineTrackIds()
        updateSubtitleClock(session)
        BridgeTransport.initialize()
        BridgeTransport.configurePlaybackCache(session)
    }
    fun configureTransport(context: android.content.Context) {
        if(!active) return
        BridgeTransport.apply(context,videoFormat)
        if(!subtitleClockInitialized) {
            subtitleAdjustment=MPVLib.getPropertyDouble("sub-delay") ?: 0.0
            secondarySubtitleAdjustment=MPVLib.getPropertyDouble("secondary-sub-delay") ?: 0.0
            subtitleClockInitialized=true
        }
        applySubtitleClock()
    }
    private fun updateSubtitleClock(session: JSONObject) {
        subtitleBaseDelay=if(session.optString("subtitleTimeBase")=="source")
            session.optDouble("subtitleDelaySeconds",-offset).takeIf { it.isFinite() } ?: -offset
        else 0.0
    }
    private fun applySubtitleClock() {
        if(!active) return
        MPVLib.setPropertyDouble("sub-delay",subtitleBaseDelay+subtitleAdjustment)
        MPVLib.setPropertyDouble("secondary-sub-delay",subtitleBaseDelay+secondarySubtitleAdjustment)
    }
    fun subtitleDelay(raw: Double): Double = if(active) raw-subtitleBaseDelay else raw
    fun setSubtitleDelay(value: Double,secondary: Boolean=false) {
        if(active) {
            if(secondary) secondarySubtitleAdjustment=value else subtitleAdjustment=value
        }
        MPVLib.setPropertyDouble(if(secondary) "secondary-sub-delay" else "sub-delay",value+if(active) subtitleBaseDelay else 0.0)
    }
    private fun updateSubtitleState(session: JSONObject,reset: Boolean=false) {
        if(reset) { queuedSubtitleUrls.clear(); attachedSubtitleUrls.clear(); subtitleAttachFailed=false }
        if(inlineSubtitles) {
            // Inline tracks arrive with video; an old full-source bundle must
            // neither delay playback nor be attached to this generation.
            pendingSubtitles=JSONArray(); subtitleState="none"; subtitlePreparationSeconds=null
            queuedSubtitleUrls.clear(); attachedSubtitleUrls.clear(); subtitleAttachFailed=false
            updateSubtitleStatusLabel()
            return
        }
        val processing=session.optJSONObject("processing")
        val urls=session.optJSONArray("subtitleUrls") ?: JSONArray()
        subtitlePreparationSeconds=metric(session,"subtitlePreparationSeconds")
            ?: processing?.let { metric(it,"subtitlePreparationSeconds") }
        subtitleState=session.optString("subtitleState").ifBlank {
            when {
                processing?.optBoolean("subtitleBundleReady",false)==true || urls.length()>0 -> "ready"
                processing?.optBoolean("subtitleBundleExpected",false)==true -> "preparing"
                else -> "none"
            }
        }
        // A preparing URL must never block opening the video demuxer.
        pendingSubtitles=if(subtitleState=="ready") urls else JSONArray()
        updateSubtitleStatusLabel()
        if(!reset && !loading && !awaitingFile) attachReadySubtitles()
    }
    private fun updateSubtitleStatusLabel() {
        val message=when {
            subtitleState=="error" || subtitleAttachFailed -> "Subtitles unavailable · video continues"
            subtitleState=="preparing" -> subtitlePreparationSeconds?.let {
                val seconds=it.toInt()
                "Preparing subtitles · "+if(seconds<60) "${seconds}s" else "${seconds/60}m ${seconds%60}s"
            } ?: "Preparing subtitles…"
            queuedSubtitleUrls.size>attachedSubtitleUrls.size -> "Loading subtitles…"
            else -> ""
        }
        subtitleStatusLabel?.apply { text=message; visibility=if(message.isBlank()) View.GONE else View.VISIBLE }
    }
    private fun subtitleRequestCurrent(task: Int,id: String,stream: String): Boolean =
        active && task==generation && id==sessionId && stream==expectedStreamUrl && !loading &&
            MPVLib.getPropertyString("path")==stream

    private fun subtitleTrackIds(url: String): List<Int> {
        val result=mutableListOf<Int>()
        for(index in 0 until (MPVLib.getPropertyInt("track-list/count") ?: 0)) {
            if(MPVLib.getPropertyString("track-list/$index/type")=="sub" &&
                MPVLib.getPropertyString("track-list/$index/external-filename")==url) {
                MPVLib.getPropertyInt("track-list/$index/id")?.let { result.add(it) }
            }
        }
        return result
    }
    private fun removeStaleSubtitle(url: String) {
        main.post { staleSubtitleUrls.add(url); cleanStaleSubtitles() }
    }
    private fun cleanStaleSubtitles() {
        if(!active) { staleSubtitleUrls.clear(); return }
        if(loading || awaitingFile) return
        val stream=expectedStreamUrl ?: return
        val task=generation
        if(MPVLib.getPropertyString("path")!=stream) return
        // Final filename check and removal share the main thread with loadfile.
        // Wait for FILE_LOADED so native replacement cannot reuse a track ID
        // between these operations. Native sub-add I/O remains off this thread.
        for(url in staleSubtitleUrls.toList()) {
            for(id in subtitleTrackIds(url)) {
                if(subtitleRequestCurrent(task,sessionId,stream) && id in subtitleTrackIds(url))
                    MPVLib.command(arrayOf("sub-remove",id.toString()))
            }
            staleSubtitleUrls.remove(url)
        }
    }
    private fun attachReadySubtitles() {
        if(!active || loading || awaitingFile || subtitleState!="ready") return
        val stream=expectedStreamUrl ?: return
        val task=generation; val id=sessionId
        for(index in 0 until pendingSubtitles.length()) {
            val value=pendingSubtitles.opt(index)
            val url=if(value is JSONObject) value.optString("url") else value?.toString().orEmpty()
            if(url.isBlank() || !queuedSubtitleUrls.add(url)) continue
            updateSubtitleStatusLabel()
            BridgeApi.subtitleExecutor.execute {
                if(!subtitleRequestCurrent(task,id,stream)) return@execute
                try {
                    // Run synchronous native subtitle I/O off the UI thread.
                    // "auto" keeps
                    // an explicit user selection/off choice untouched.
                    MPVLib.command(arrayOf("sub-add",url,"auto"))
                    if(!subtitleRequestCurrent(task,id,stream)) {
                        removeStaleSubtitle(url)
                        return@execute
                    }
                    val found=subtitleTrackIds(url).isNotEmpty()
                    main.post {
                        if(!subtitleRequestCurrent(task,id,stream)) {
                            removeStaleSubtitle(url)
                            return@post
                        }
                        if(found) {
                            attachedSubtitleUrls.add(url)
                            // Read options after loading so choices made while
                            // I/O ran win. sid=auto delegates language/default
                            // selection to mpv; explicit no/numeric IDs survive.
                            val primary=MPVLib.getPropertyString("options/sid") ?: selectedSubtitle ?: "auto"
                            val secondary=MPVLib.getPropertyString("options/secondary-sid") ?: selectedSecondarySubtitle ?: "no"
                            applySubtitleClock()
                            MPVLib.setPropertyString("sid",primary)
                            MPVLib.setPropertyString("secondary-sid",secondary)
                        } else subtitleAttachFailed=true
                        updateSubtitleStatusLabel()
                    }
                } catch(_: Exception) {
                    main.post {
                        if(active && task==generation && id==sessionId && stream==expectedStreamUrl) {
                            subtitleAttachFailed=true; updateSubtitleStatusLabel()
                        }
                    }
                }
            }
        }
    }
    fun loadFileCommand(url: String,mode: String="replace"): Array<String> {
        if(!active) return arrayOf("loadfile",url,mode)
        expectedStreamUrl=url
        nativeStreamOpening=true
        openingStarted=System.currentTimeMillis()
        // Per-file options are installed before subtitle decoding starts, even
        // when stopping the prior stream restores its own file-local options.
        val options=mutableListOf("sub-delay=${subtitleBaseDelay+subtitleAdjustment}","secondary-sub-delay=${subtitleBaseDelay+secondarySubtitleAdjustment}")
        sourceTitle?.let { title ->
            // Stream generations all use media.mkv; keep the Jellyfin title on
            // every load, with UTF-8 length quoting for commas and percent signs.
            options.add("force-media-title=%${title.toByteArray(Charsets.UTF_8).size}%$title")
        }
        options.addAll(BridgeTransport.fileOptions())
        selectedAudio?.let { options.add("aid=$it") }
        selectedSubtitle?.let { options.add("sid=$it") }
        selectedSecondarySubtitle?.let { options.add("secondary-sid=$it") }
        for(i in 0 until pendingSubtitles.length()) {
            val value=pendingSubtitles.opt(i)
            val subtitle=if(value is JSONObject) value.optString("url") else value?.toString().orEmpty()
            if(subtitle.isNotBlank()) {
                // Fixed-length quoting protects commas/percent signs in URLs.
                // File loading handles network subtitle I/O in mpv's playback
                // thread; a synchronous sub-add on Android's UI thread can ANR.
                options.add("sub-files-append=%${subtitle.toByteArray(Charsets.UTF_8).size}%$subtitle")
                queuedSubtitleUrls.add(subtitle)
                attachedSubtitleUrls.add(subtitle)
            }
        }
        return arrayOf("loadfile",url,mode,"-1",options.joinToString(","))
    }
    private fun dp(n: Int): Int = (n*(owner.get()?.resources?.displayMetrics?.density ?: 1f)).toInt()
    fun installControls(controls: LinearLayout,outside: RelativeLayout) {
        if(!active) return
        val activity=owner.get() ?: return
        val toolbar=LinearLayout(activity).apply {
            gravity=Gravity.CENTER_VERTICAL
            setPadding(dp(6),0,dp(6),0)
        }
        val title=TextView(activity).apply {
            text="PROCESSING"; textSize=10f; letterSpacing=0.12f
            setTextColor(BridgePlayerUi.muted)
            typeface=Typeface.create("sans-serif-medium",Typeface.NORMAL)
            importantForAccessibility=View.IMPORTANT_FOR_ACCESSIBILITY_NO
        }
        toolbar.addView(title,LinearLayout.LayoutParams(-2,-2).apply { marginEnd=dp(14) })
        profileChip=BridgePlayerUi.chip(activity,compositionLabel())
        profileChip!!.apply {
            maxLines=1; ellipsize=android.text.TextUtils.TruncateAt.END
            contentDescription="Processing add-ons: ${compositionLabel()}"
        }
        profileChip!!.setOnClickListener { showProfiles() }
        toolbar.addView(profileChip,LinearLayout.LayoutParams(0,dp(40),1f))
        controls.addView(toolbar,0,LinearLayout.LayoutParams(-1,dp(40)).apply { bottomMargin=dp(10) })
        rewindControl=BridgePlayerUi.seekButton(activity,false).apply { setOnClickListener { seekBy(-10.0) } }
        forwardControl=BridgePlayerUi.seekButton(activity,true).apply { setOnClickListener { seekBy(10.0) } }
        controls.findViewById<LinearLayout>(R.id.controls_button_group)?.let { group ->
            group.addView(rewindControl,LinearLayout.LayoutParams(dp(52),dp(52)).apply { marginStart=dp(8); marginEnd=dp(8) })
            group.addView(forwardControl,LinearLayout.LayoutParams(dp(52),dp(52)).apply { marginStart=dp(8); marginEnd=dp(8) })
            reorderTransport(group)
        }
        subtitleStatusLabel=TextView(activity).apply {
            textSize=12f; setTextColor(BridgePlayerUi.muted); setPadding(dp(6),0,dp(6),dp(8))
        }
        controls.addView(subtitleStatusLabel,1)
        updateSubtitleStatusLabel()
        panel=BridgeLoadingPanel(activity)
        statusLabel=panel!!.status
        outside.addView(panel,RelativeLayout.LayoutParams(
            minOf(activity.resources.displayMetrics.widthPixels-dp(48),dp(400)),-2).apply {
            addRule(RelativeLayout.CENTER_IN_PARENT)
        })
        main.post(tick)
    }
    /** The upstream player hides extra controls when switching audio/video layouts. */
    fun reorderTransport(group: LinearLayout) {
        if(!active) return
        val play=group.findViewById<View>(R.id.playBtn) ?: return
        val rewind=rewindControl ?: return
        val forward=forwardControl ?: return
        if(rewind.parent!==group || forward.parent!==group) return
        group.removeView(rewind); group.removeView(forward)
        val position=group.indexOfChild(play)
        if(position<0) return
        rewind.visibility=View.VISIBLE; forward.visibility=View.VISIBLE
        group.addView(rewind,position)
        group.addView(forward,position+2)
    }
    fun position(raw: Double): Double {
        if(!active) return raw
        return if(loading || pendingSeek!=null || queuedSeek!=null) desiredPosition else (raw+offset).coerceAtLeast(0.0)
    }
    fun sourceDuration(raw: Double): Double = if(active && duration>0) duration else raw
    fun fileLoaded() {
        if(!active) return
        val task=generation
        val loadedUrl=MPVLib.getPropertyString("path")
        main.post {
            // An older file can finish opening while a newer PC request is in
            // flight. Its event must not release the newer loading/pause state.
            if(!active || task!=generation || loadedUrl==null || loadedUrl!=expectedStreamUrl) return@post
            awaitingFile=false; openingStarted=0L
            loading=false; loadingStarted=0
            waitingForFirstFrame=true
            firstFrameWaitStarted=if(!paused && !lastSentBackground) SystemClock.elapsedRealtime() else 0L
            panel?.visibility=if(paused || lastSentBackground) View.GONE else View.VISIBLE
            statusLabel?.text="Waiting for processed frames…"
            // The new stream starts at `offset`. time-pos can still hold the
            // previous stream's clock here; adding it put the position past
            // the episode end and closed the player after a seek.
            actualPosition=offset
            applySubtitleClock()
            if(duration>0) owner.get()?.bridgeDurationChanged(duration)
            MPVLib.setPropertyBoolean("pause",paused)
            lastSentPause=null
            pauseChanged(paused)
            cleanStaleSubtitles()
            attachReadySubtitles()
        }
    }
    fun playbackPaused(): Boolean? = if(active && (loading || errorVisible)) paused
        else MPVLib.getPropertyBoolean("pause")
    fun playbackRestarted() {
        if(!active) return
        val task=generation
        val loadedUrl=MPVLib.getPropertyString("path")
        main.post {
            if(!active || task!=generation || loading || awaitingFile || loadedUrl==null || loadedUrl!=expectedStreamUrl) return@post
            cacheSeekTarget=null
            nativeStreamOpening=false
            waitingForFirstFrame=false; firstFrameWaitStarted=0L
            if(pendingSeek==null) dispatchQueuedSeek()
        }
    }
    private fun dispatchQueuedSeek() {
        val target=queuedSeek ?: return
        if(!active || errorVisible) return
        queuedSeek=null
        if(seekInBuffer(target)) return
        restart(target,null)
    }
    /**
     * The PC sends everything it has rendered ahead and mpv keeps it in its
     * demuxer cache (and some already-played video behind). When the target
     * is inside that cached range, seek there in mpv: asking the PC for a new
     * render at the target would discard the whole buffer. The PC keeps
     * rendering ahead from the new position reported by the next progress.
     */
    private fun reloadAudioOutput() {
        audioReloadedAt=SystemClock.elapsedRealtime()
        MPVLib.command(arrayOf("ao-reload"))
    }
    /**
     * mpv seeked inside the current stream by itself (a refresh seek, e.g.
     * after the video output is recreated when the app returns). That reset
     * the open AAudio output; replace it before the stale clock freezes video.
     */
    fun nativeSeek() {
        if(!active) return
        main.post {
            if(!active || loading || awaitingFile || errorVisible) return@post
            // Our own in-buffer seek (and ao-reload's refresh seek) already
            // has a fresh output.
            if(SystemClock.elapsedRealtime()-audioReloadedAt<2_000) return@post
            Log.i("BridgeSession","mpv seeked inside the stream; reopening the audio output")
            reloadAudioOutput()
        }
    }
    private fun seekInBuffer(target: Double): Boolean {
        if(loading || awaitingFile || nativeStreamOpening || waitingForFirstFrame || errorVisible || interruptedStream) return false
        val streamTarget=target-offset
        if(!streamTarget.isFinite() || streamTarget<0) return false
        val ranges=try {
            JSONObject(MPVLib.getPropertyString("demuxer-cache-state") ?: return false).optJSONArray("seekable-ranges")
        } catch(_: Exception) { null } ?: return false
        for(i in 0 until ranges.length()) {
            val range=ranges.optJSONObject(i) ?: continue
            val start=range.optDouble("start",Double.NaN); val end=range.optDouble("end",Double.NaN)
            if(!start.isFinite() || !end.isFinite() || streamTarget<start || streamTarget>end-CACHE_SEEK_MARGIN) continue
            Log.i("BridgeSession","Seek inside the tablet buffer to $target (cached ${start+offset}-${end+offset})")
            cacheSeekTarget=target; cacheSeekStarted=SystemClock.elapsedRealtime()
            desiredPosition=target; actualPosition=target
            // Close the audio output first; the seek then runs without one
            // and mpv opens a fresh AAudio stream when audio restarts.
            reloadAudioOutput()
            MPVLib.command(arrayOf("seek",streamTarget.toString(),"absolute+exact"))
            lastProgress=0L  // tell the PC the new position right away
            return true
        }
        return false
    }
    fun setPaused(value: Boolean) {
        if(!active) { MPVLib.setPropertyBoolean("pause",value); return }
        paused=value
        if(value) firstFrameWaitStarted=0L
        // Preserve the user's choice while the old stream is held for a seek.
        MPVLib.setPropertyBoolean("pause",if(loading || errorVisible) true else value)
        if(!loading && !errorVisible) pauseChanged(value)
    }
    fun pauseChanged(value: Boolean) {
        if(!active || loading || errorVisible) return
        // Native property events are delivered asynchronously; a queued event
        // from the forced seek pause must not overwrite the restored choice.
        if(MPVLib.getPropertyBoolean("pause")?.let { it!=value }==true) return
        paused=value
        if(value) firstFrameWaitStarted=0L
        lastProgress=0L
        if(lastSentPause==value) return
        lastSentPause=value
        val id=sessionId; val task=generation
        val body=withRemoteGeneration(JSONObject().put("paused",value),id)
        BridgeApi.executor.execute {
            if(active && task==generation && id==sessionId && !loading)
                try { BridgeApi.request("POST","/api/sessions/$id/pause",body) } catch(_: Exception) { }
        }
    }
    fun seek(seconds: Double) {
        if(!active || !seconds.isFinite()) return
        recoveryAttempts=0
        val target=if(duration>0) seconds.coerceIn(0.0,(duration-0.1).coerceAtLeast(0.0)) else seconds.coerceAtLeast(0.0)
        desiredPosition=target; queuedSeek=target
        pendingSeek?.let { main.removeCallbacks(it) }
        // Coalesce drag/key gestures without waiting for an obsolete first
        // frame or cache fill. idle=yes keeps libmpv alive across replacement.
        pendingSeek=Runnable { pendingSeek=null; dispatchQueuedSeek() }.also { main.postDelayed(it,150) }
    }
    private fun targetPosition(): Double = if(awaitingFile || pendingSeek!=null || queuedSeek!=null || cacheSeekTarget!=null) desiredPosition else actualPosition
    fun seekBy(seconds: Double) { if(active) seek(targetPosition()+seconds) }
    private fun sourceTrackType(track: JSONObject): String = track.optString("type",track.optString("codec_type")).lowercase().let {
        if(it=="sub") "subtitle" else it
    }
    private fun updateSourceTracks(session: JSONObject) {
        val catalog=session.optJSONArray("sourceTracks")
            ?: session.optJSONObject("processing")?.optJSONArray("streams")
        if(catalog!=null && (catalog.length()>0 || sourceTracks.length()==0)) sourceTracks=JSONArray(catalog.toString())
        if(session.has("subtitleMode")) inlineSubtitles=session.optString("subtitleMode")=="inline"
        for(field in listOf("audioStreamIndex","subtitleStreamIndex")) {
            val index=when {
                session.has(field) && !session.isNull(field) -> session.optInt(field,-1)
                request.has(field) && !request.isNull(field) -> request.optInt(field,-1)
                else -> null
            }
            if(index!=null) {
                if(field=="audioStreamIndex") sourceAudioIndex=index else sourceSubtitleIndex=index
            }
        }
        if(inlineSubtitles) resetInlineTrackIds()
        val catalogTracks=(0 until sourceTracks.length()).mapNotNull { sourceTracks.optJSONObject(it) }
        val audioCount=catalogTracks.count { sourceTrackType(it)=="audio" }
        val subtitleCount=catalogTracks.count { sourceTrackType(it)=="subtitle" }
        val externalCount=catalogTracks.count { sourceTrackType(it)=="subtitle" && it.optInt("index",-1)>=10001 }
        val summary="generation=$generation audio=$audioCount subtitles=$subtitleCount external=$externalCount inline=$inlineSubtitles audio_index=$sourceAudioIndex subtitle_index=$sourceSubtitleIndex"
        if(summary!=lastCatalogLog) { lastCatalogLog=summary; Log.i("BridgeTracks",summary) }
    }
    private fun resetInlineTrackIds() {
        // Source indices are unrelated to IDs in the newly remuxed MKV.
        selectedAudio=if(sourceAudioIndex==-1) "no" else "auto"
        selectedSubtitle=if(sourceSubtitleIndex==-1) "no" else "auto"
        selectedSecondarySubtitle="no"
    }
    fun showTrackPicker(audio: Boolean): Boolean {
        if(!active) return false
        val activity=owner.get() ?: return true
        val type=if(audio) "audio" else "subtitle"
        val tracks=(0 until sourceTracks.length()).mapNotNull { sourceTracks.optJSONObject(it) }
            .filter { sourceTrackType(it)==type && it.optInt("index",-1)>=0 }
        val title=if(audio) "Audio language" else "Subtitles · current video"
        if(tracks.isEmpty()) {
            sessionDialog?.dismiss()
            sessionDialog=BridgePlayerUi.showMessage(activity,title,
                if(sourceTracks.length()==0) "Discovering source tracks. Try again in a moment." else "This source has no ${if(audio) "audio" else "subtitle"} tracks.","Got it")
            return true
        }
        val choices=listOf(BridgePlayerUi.TrackChoice(-1,"Off",if(audio) "Mute the audio track" else "Hide subtitles"))+tracks.map { track ->
            val tags=track.optJSONObject("tags")
            val language=track.optString("language",tags?.optString("language").orEmpty()).takeUnless { it.isBlank() || it=="und" }
            val label=language?.let { Locale.forLanguageTag(it).getDisplayLanguage(Locale.getDefault()).takeIf { name -> name.isNotBlank() } ?: it }
            val name=track.optString("title",tags?.optString("title").orEmpty()).takeUnless { it.isBlank() }
            val codec=track.optString("codec",track.optString("codec_name")).takeUnless { it.isBlank() }?.uppercase(Locale.ROOT)
            val disposition=track.optJSONObject("disposition")
            val default=track.optBoolean("default",track.optInt("default",disposition?.optInt("default",0) ?: 0)==1)
            val forced=track.optBoolean("forced",track.optInt("forced",disposition?.optInt("forced",0) ?: 0)==1)
            val primary=label ?: name ?: "Track ${track.optInt("index")}"
            BridgePlayerUi.TrackChoice(track.optInt("index"),primary,
                listOfNotNull(name?.takeUnless { it.equals(primary,true) },codec).distinct().joinToString(" · "),
                if(forced) "FORCED" else if(default) "DEFAULT" else "")
        }
        val current=if(audio) sourceAudioIndex else sourceSubtitleIndex
        sessionDialog?.dismiss()
        sessionDialog=BridgePlayerUi.showTracks(activity,audio,choices,current) { selected ->
                if(selected==current && !loading) return@showTracks
                val field=if(audio) "audioStreamIndex" else "subtitleStreamIndex"
                request.put(field,selected)
                // Pin the other actual source choice while creating a new PC
                // session, including defaults that were previously implicit.
                val otherField=if(audio) "subtitleStreamIndex" else "audioStreamIndex"
                val other=if(audio) sourceSubtitleIndex else sourceAudioIndex
                if(!request.has(otherField) && other!=null) request.put(otherField,other)
                pendingTrackChange=if(audio) "audio" else "subtitles"
                recoveryAttempts=0
                restart(targetPosition(),null)
        }
        return true
    }
    private fun showProfiles() {
        val activity=owner.get() ?: return
        BridgeProfiles.show(activity) { id -> recoveryAttempts=0; restart(targetPosition(),id) }
    }
    private fun compositionLabel(): String = BridgeProfiles.summaryName(request.optJSONArray("profileIds")
        ?: JSONArray().apply { request.optString("profileId").takeIf { it.isNotBlank() }?.let { put(it) } })
    private fun restart(target: Double,profile: String?,preservePause: Boolean=false) {
        if(!active) return
        interruptedStream=false; cacheSeekTarget=null
        pendingSeek?.let { main.removeCallbacks(it) }; pendingSeek=null; queuedSeek=null
        if(profile!=null) {
            pendingProfile=profile
            pendingComposition=BridgeApi.compositionRequest().toString()
        }
        // A profile-create can replace the old PC session before its response is
        // adopted on the UI thread. Superseding seeks must create from the source
        // request too, rather than seek an ID that the preceding create removed.
        val requestedProfile=pendingProfile
        val requestedComposition=pendingComposition
        val requestedTrackChange=pendingTrackChange
        val createSession=requestedProfile!=null || requestedComposition!=null || requestedTrackChange!=null || recreateSession
        val id=sessionId; val task=++generation
        resetBufferingState()
        val outgoing=JSONObject(request.toString())
        requestedComposition?.let {
            val composition=JSONObject(it)
            outgoing.put("profileIds",composition.getJSONArray("profileIds"))
                .put("quality",composition.getString("quality")).put("profileId",composition.optString("profileId"))
        }
        val sourceRequest=outgoing.toString()
        expectedStreamUrl=null; awaitingFile=true; nativeStreamOpening=false
        waitingForFirstFrame=false; firstFrameWaitStarted=0L
        // A preceding seek pauses libmpv temporarily. Preserve the user's pause
        // choice when rapid gestures replace a seek that is still in flight.
        if(!loading && !errorVisible && !preservePause) {
            paused=MPVLib.getPropertyBoolean("pause") ?: paused
            MPVLib.getPropertyDouble("sub-delay")?.let { subtitleAdjustment=it-subtitleBaseDelay }
            MPVLib.getPropertyDouble("secondary-sub-delay")?.let { secondarySubtitleAdjustment=it-subtitleBaseDelay }
            if(!inlineSubtitles) {
                selectedAudio=MPVLib.getPropertyString("aid") ?: selectedAudio
                selectedSubtitle=MPVLib.getPropertyString("sid") ?: selectedSubtitle
                selectedSecondarySubtitle=MPVLib.getPropertyString("secondary-sid") ?: selectedSecondarySubtitle
            }
        }
        loading=true; desiredPosition=target; loadingStarted=System.currentTimeMillis()
        MPVLib.setPropertyBoolean("pause",true)
        statusLabel?.text=when {
            requestedTrackChange!=null -> "Changing $requestedTrackChange…"
            profile!=null -> "Applying ${BridgeProfiles.summaryName()}…"
            else -> "Seeking to ${Utils.prettyTime(target.toInt())}…"
        }
        panel?.visibility=View.VISIBLE
        BridgeApi.executor.execute {
            // Coalesce queued gestures before starting another expensive render.
            if(!active || task!=generation) return@execute
            try {
                val response=if(!createSession) BridgeApi.request("POST","/api/sessions/$id/seek",withRemoteGeneration(JSONObject().put("seconds",target),id))
                else BridgeApi.request("POST","/api/sessions",JSONObject(sourceRequest).put("startSeconds",target))
                validateStream(response)
                // A superseded seek still changed this PC session. The next
                // queued seek needs its new lease even when its UI is ignored.
                if(!createSession && active && sessionId==id && response.optString("id",id)==id)
                    rememberRemoteGeneration(response)
                main.post {
                    if(!active || task!=generation) {
                        val abandoned=response.optString("id",id)
                        if(abandoned!=sessionId) BridgeApi.cleanupExecutor.execute { try { BridgeApi.request("DELETE","/api/sessions/$abandoned") } catch(_: Exception) { } }
                        return@post
                    }
                    if(createSession) {
                        recreateSession=false
                        request=JSONObject(sourceRequest); pendingProfile=null; pendingComposition=null; pendingTrackChange=null
                        request.remove("playlistIndex")  // the new reference already points at that entry
                        updateDesktopPlaylist(response)
                    }
                    sessionId=response.optString("id",id); offset=response.optDouble("startSeconds",target)
                    rememberRemoteGeneration(response)
                    updateSourceTracks(response)
                    updateSubtitleClock(response)
                    duration=response.optDouble("durationSeconds",duration); desiredPosition=offset
                    updateSubtitleState(response,true)
                    BridgeTransport.configurePlaybackCache(response)
                    videoFormat=response.optString("videoFormat").lowercase(); transportChecked=false
                    profileChip?.apply {
                        text=compositionLabel()
                        contentDescription="Processing add-ons: ${compositionLabel()}"
                    }
                    owner.get()?.intent?.putExtra("bridge_session",response.toString())
                    owner.get()?.intent?.putExtra("bridge_request",request.toString())
                    try {
                        configureTransport(owner.get() ?: return@post)
                        MPVLib.command(loadFileCommand(response.getString("streamUrl")))
                    } catch(e: Exception) { loading=false; showError(e.message ?: "The player cannot configure this stream."); return@post }
                    if(createSession && sessionId!=id) BridgeApi.cleanupExecutor.execute { try { BridgeApi.request("DELETE","/api/sessions/$id") } catch(_: Exception) { } }
                }
            } catch(e: Exception) {
                // PC unreachable: the engine is restarting, the PC is rebooting
                // or Wi-Fi dropped. Session/desktop reference unknown: the engine
                // restarted and forgot them; re-create from the source request.
                val engineLost=e is java.io.IOException
                val sessionLost=e is BridgeHttpException && e.status==404 &&
                    e.code in setOf("session_not_found","desktop_source_not_found","stream_not_found")
                main.post {
                    if(!active || task!=generation) return@post
                    if((engineLost || sessionLost) && reconnectAttempts<60) {
                        reconnectAttempts++
                        if(sessionLost) {
                            recreateSession=true
                            if(e is BridgeHttpException && e.code=="desktop_source_not_found" && request.has("desktopSource")) {
                                // The engine's desktop reference is gone: hand off again from
                                // the PC player, resuming at the tablet's position.
                                request.remove("desktopSource"); request.put("desktopHandoff",true)
                                request.put("resumeSeconds",target); sourceTitle?.let { request.put("expectTitle",it) }
                            }
                        }
                        statusLabel?.text=if(engineLost) "Waiting for the PC… playback continues automatically" else "Reopening on the PC…"
                        panel?.visibility=View.VISIBLE
                        main.postDelayed({ if(active && task==generation && !errorVisible) restart(target,null,true) },if(engineLost) 3000L else 0L)
                        return@post
                    }
                    reconnectAttempts=0
                    loading=false; showError(e.message ?: "The PC could not restart this stream.")
                }
            }
        }
    }
    // Network EOF is not an episode end. A growing stream cannot be range-
    // reopened after sparse eviction: ask the PC for a fresh generation at
    // the displayed source position, retaining tracks, pause and subtitle cache.
    fun streamEnded() {
        val task=generation
        val endedUrl=MPVLib.getPropertyString("path")
        main.post {
            // No early retry while a replacement is opening: when loadfile
            // replaces the old stream, its END_FILE already reports the new
            // path, which looked like a failed open and restarted every PC
            // seek 2 s in (1.0.29-1.0.31). The 12 s opening watchdog covers
            // real failures.
            if(!active || task!=generation || loading || awaitingFile || nativeStreamOpening || errorVisible || queuedSeek!=null ||
                endedUrl==null || endedUrl!=expectedStreamUrl) return@post
            recoverInterruptedStream()
        }
    }
    fun nativeShutdown() {
        val task=generation
        main.post {
            if(!active || task!=generation || errorVisible) return@post
            // Unexpected native shutdown is an error, not an intentional return
            // to Jellyfin. Keep the player visible and do not report completion.
            val activity=owner.get() ?: return@post
            loading=false; errorVisible=true; nativeStreamOpening=false
            pendingSeek?.let { main.removeCallbacks(it) }; pendingSeek=null; queuedSeek=null
            panel?.visibility=View.GONE
            sessionDialog?.dismiss()
            sessionDialog=BridgePlayerUi.showMessage(activity,"Player stopped unexpectedly",
                "The native player stopped while opening the processed stream. Reopen this video from Jellyfin to restart the player.",
                "Back to Jellyfin",onPrimary={ activity.bridgeFinish() },onCancel={ })
        }
    }
    // Desktop MPV handoff: its playlist continues here (next/previous, auto-next).
    var desktopIndex=-1; private set
    var desktopCount=0; private set
    private fun updateDesktopPlaylist(session: JSONObject) {
        val playlist=session.optJSONObject("desktopPlaylist")
        desktopIndex=playlist?.optInt("index",-1) ?: -1
        desktopCount=playlist?.optInt("count",0) ?: 0
        session.optString("desktopSource").takeIf { it.isNotBlank() }?.let {
            request.put("desktopSource",it)
            request.remove("desktopHandoff"); request.remove("resumeSeconds"); request.remove("expectTitle")
        }
        session.optString("title").takeIf { playlist!=null && it.isNotBlank() }?.let { sourceTitle=it; request.put("title",it) }
        // Refresh the buttons once the player has built its views.
        main.post { owner.get()?.let { activity -> runCatching { if(owns(activity)) activity.updatePlaylistButtons() } } }
    }
    /** Open the desktop playlist entry `delta` away; the PC's MPV follows it. */
    fun desktopEntry(delta: Int): Boolean {
        val target=desktopIndex+delta
        if(!active || desktopIndex<0 || target<0 || target>=desktopCount || !request.has("desktopSource")) return false
        request.put("playlistIndex",target)
        // A new episode uses the PC player's track choice, not this one's.
        request.remove("audioStreamIndex"); request.remove("subtitleStreamIndex")
        pendingTrackChange="episode"; recoveryAttempts=0; recoveryPosition=0.0
        restart(0.0,null)
        return true
    }
    private fun recoverInterruptedStream() {
        if(!active || loading || awaitingFile || errorVisible) return
        // If startup itself failed, reconnect at the user's queued seek rather
        // than silently replacing it with the initial source position.
        val recoveryTarget=queuedSeek ?: actualPosition
        // A real episode end: the current stream was playing and its clock sits
        // within the last two seconds. A stream that is still opening (after a
        // seek) or an impossible position is a connection problem, not the end.
        val atEnd=duration>0 && queuedSeek==null && !nativeStreamOpening &&
            actualPosition>=duration-2.0 && actualPosition<=duration+5.0
        if(atEnd) {
            if(repeatMode!=0) {
                // Restart the source episode, including after a seek or preset
                // replacement. Native transport loops would replay its tail.
                paused=false
                recoveryAttempts=0; recoveryPosition=0.0
                restart(0.0,null,true)
                return
            }
            if(desktopEntry(1)) return  // continue the desktop playlist
            completed=true; owner.get()?.bridgeFinish(); return
        }
        interruptedStream=true
        if(lastSentBackground) return
        if(recoveryTarget>recoveryPosition+10.0) recoveryAttempts=0
        if(recoveryAttempts>=3) {
            showError("The video connection keeps ending. Retry from ${Utils.prettyTime(actualPosition.toInt())} or check the PC source.")
            return
        }
        recoveryAttempts++
        recoveryPosition=recoveryTarget
        Log.i("BridgeSession","Recovering interrupted stream generation=$generation position=$recoveryTarget attempt=$recoveryAttempts")
        restart(recoveryTarget,null,true)
        statusLabel?.text="Reconnecting processed video…"
    }
    private fun showError(message: String) {
        val activity=owner.get() ?: return
        panel?.visibility=View.GONE
        if(errorVisible || activity.isFinishing) return
        val retryTarget=targetPosition()
        errorVisible=true
        MPVLib.setPropertyBoolean("pause",true)
        sessionDialog?.dismiss()
        sessionDialog=BridgePlayerUi.showMessage(activity,"Playback needs attention",message,"Retry",
            onPrimary={ errorVisible=false; recoveryAttempts=0; restart(retryTarget,null,true) },
            secondary="Back to Jellyfin",onSecondary={ errorVisible=false; activity.bridgeFinish() },
            onCancel={ errorVisible=false })
    }
    private val tick=object: Runnable {
        override fun run() {
            if(!active) return
            val activity=owner.get() ?: return
            try {
                val raw=MPVLib.getPropertyDouble("time-pos/full")
                val frameNow=SystemClock.elapsedRealtime()
                if(waitingForFirstFrame) {
                    if(raw!=null && raw.isFinite() && raw>0.0) {
                        waitingForFirstFrame=false; firstFrameWaitStarted=0L
                        nativeStreamOpening=false; openingRetries=0; reconnectAttempts=0
                        if(pendingSeek==null && queuedSeek!=null) {
                            dispatchQueuedSeek()
                            main.postDelayed(this,500)
                            return
                        }
                    } else if(paused || lastSentBackground || loading || errorVisible) {
                        firstFrameWaitStarted=0L
                    } else if(firstFrameWaitStarted==0L) {
                        firstFrameWaitStarted=frameNow
                    }
                }
                val waitingFrames=waitingForFirstFrame && !loading && !errorVisible && !paused && !lastSentBackground
                if(waitingFrames && firstFrameWaitStarted>0 && frameNow-firstFrameWaitStarted>=15_000) {
                    Log.i("BridgeSession","First frame wait expired generation=$generation")
                    recoverInterruptedStream()
                    main.postDelayed(this,500)
                    return
                }
                // An in-buffer seek normally ends with PLAYBACK_RESTART. If mpv
                // refused it (target no longer cached), ask the PC instead.
                cacheSeekTarget?.let { target ->
                    if(frameNow-cacheSeekStarted>=4_000) {
                        cacheSeekTarget=null
                        val now=raw?.takeIf { it.isFinite() }?.plus(offset)
                        if(now==null || now<target-1.0 || now>target+6.0) {
                            Log.i("BridgeSession","In-buffer seek to $target did not land (at $now); asking the PC")
                            restart(target,null,true)
                            main.postDelayed(this,500)
                            return
                        }
                    }
                }
                // Only trust the clock once the new stream shows its first frame.
                if(!loading && !errorVisible && !nativeStreamOpening && cacheSeekTarget==null && raw!=null && raw.isFinite()) actualPosition=(raw+offset).coerceAtLeast(0.0)
                if(!transportChecked && BridgeTransport.supported(videoFormat) && !loading && raw!=null && raw>0) {
                    val pixel=MPVLib.getPropertyString("video-params/pixelformat").orEmpty()
                    val decoder=MPVLib.getPropertyString("hwdec-current").orEmpty()
                    if(pixel.isNotBlank() && decoder.isNotBlank()) {
                        transportChecked=true
                        BridgeTransport.verifyLoaded()
                        if(!BridgeTransport.acceptsDecodedFormat(decoder,pixel)) {
                            MPVLib.setPropertyBoolean("pause",true)
                            showError(if(videoFormat==BridgeTransport.HIGH_QUALITY)
                                "This processed stream needs MediaCodec hardware decoding. This decoder cannot provide it. Update the bridge app and check the PC transport settings."
                            else "This exact stream needs ten-bit hardware decoding with accessible video planes. This decoder cannot provide it. Update the bridge app and check the PC transport settings.")
                        }
                    }
                }
                val buffering=(MPVLib.getPropertyBoolean("paused-for-cache")==true || waitingFrames) && !paused
                val cacheSeconds=MPVLib.getPropertyDouble("demuxer-cache-duration")?.takeIf { it.isFinite() && it>=0 }
                if(!errorVisible) {
                    panel?.visibility=if(loading || buffering) View.VISIBLE else View.GONE
                    if(waitingFrames) statusLabel?.text="Waiting for processed frames…"
                    else if(!loading && buffering) statusLabel?.text=bufferingMessage(cacheSeconds,System.currentTimeMillis())
                }
                if(loading && loadingStarted>0 && System.currentTimeMillis()-loadingStarted>180_000) { loading=false; showError("The PC render did not deliver a playable stream in time. Check the worker status on your PC.") }
                // Seek watchdog: the replacement stream was handed to the player
                // but never opened. Ask the PC again at the same position.
                if(awaitingFile && openingStarted>0 && !errorVisible && !lastSentBackground && queuedSeek==null && pendingSeek==null &&
                    System.currentTimeMillis()-openingStarted>12_000) {
                    openingStarted=0L
                    if(openingRetries<3) {
                        openingRetries++
                        Log.i("BridgeSession","Replacement stream did not open; retry $openingRetries at $desiredPosition")
                        statusLabel?.text="Reconnecting processed video…"
                        restart(desiredPosition,null,true)
                    } else {
                        openingRetries=0; loading=false
                        showError("The processed video didn't open after several tries. Retry from ${Utils.prettyTime(desiredPosition.toInt())}.")
                    }
                }
                if(!loading && !nativeStreamOpening && !errorVisible && MPVLib.getPropertyBoolean("eof-reached")==true) {
                    recoverInterruptedStream()
                }
                val now=System.currentTimeMillis()
                pollStatus(now,buffering)
                if(!loading && !errorVisible) {
                    clientBuffer=ClientBuffer(actualPosition,MPVLib.getPropertyBoolean("pause")==true,buffering,cacheSeconds)
                    postProgress(now,buffering)
                    if(now-lastSyncLog>=10_000) {
                        lastSyncLog=now
                        Log.i("BridgeSync","generation=$generation source=$actualPosition offset=$offset audio_pts=${MPVLib.getPropertyDouble("audio-pts")} video_pts=${MPVLib.getPropertyDouble("video-pts")} avsync=${MPVLib.getPropertyDouble("avsync")} audio_delay=${MPVLib.getPropertyDouble("audio-delay")} video_sync=${MPVLib.getPropertyString("video-sync")} gapless=${MPVLib.getPropertyString("gapless-audio")} cache_seconds=$cacheSeconds buffering=$buffering")
                    }
                }
            } catch(_: Exception) { }
            main.postDelayed(this,500)
        }
    }
    private fun resetBufferingState() {
        pcBuffer=null; clientBuffer=null; lastProgress=0L; lastStatusPoll=0L; lastSyncLog=0L
        waitingForFirstFrame=false; firstFrameWaitStarted=0L
    }
    private fun metric(status: JSONObject,key: String): Double? = status.optDouble(key,Double.NaN)
        .takeIf { it.isFinite() && it>=0 }
    private fun rememberPcBuffer(status: JSONObject,processing: JSONObject) {
        pcBuffer=PcBuffer(
            System.currentTimeMillis(),metric(processing,"encodedSeconds"),metric(processing,"bufferedSeconds"),
            metric(status,"playbackPositionSeconds"),
            metric(processing,"recentEncodedFps"),metric(processing,"outputFps"),metric(processing,"outputRateWindowSeconds"),
            metric(processing,"updatedUnixSeconds"),
            processing.optBoolean("processingPaused",status.optBoolean("processingPaused",false)),
            processing.optBoolean("videoComplete",false),
        )
    }
    private fun bufferingMessage(cacheSeconds: Double?,now: Long): String {
        val recent=pcBuffer?.takeIf { now-it.receivedAt in 0L..7_000L }
        val lead=recent?.let {
            if(it.bufferedSeconds!=null && it.reportedPosition!=null)
                (it.bufferedSeconds-(actualPosition-it.reportedPosition).coerceAtLeast(0.0)).coerceAtLeast(0.0)
            else it.encodedSeconds?.let { encoded -> (encoded-(actualPosition-offset).coerceAtLeast(0.0)).coerceAtLeast(0.0) }
                ?: it.bufferedSeconds
        }
        val receiving=recent!=null && (recent.processingPaused || recent.videoComplete ||
            (lead!=null && cacheSeconds!=null && lead>cacheSeconds+2.0))
        val rateFresh=recent?.updatedUnixSeconds?.let { now/1000.0-it in 0.0..2.0 }==true
        val catchingUp=recent!=null && !recent.processingPaused && !recent.videoComplete && rateFresh &&
            now-recent.receivedAt<=2_000 && recent.rateWindowSeconds!=null && recent.rateWindowSeconds>=1.0 &&
            cacheSeconds!=null && cacheSeconds<=0.25 && lead!=null && lead<=2.0 &&
            recent.fps!=null && recent.outputFps!=null && recent.outputFps>0 && recent.fps<recent.outputFps*0.98
        val headline=when {
            receiving -> "Receiving processed video…"
            catchingUp -> "PC processing is catching up (${String.format(Locale.ROOT,"%.1f / %.1f fps",recent!!.fps,recent.outputFps)})…"
            else -> "Buffering playback…"
        }
        val counts=mutableListOf<String>()
        if(cacheSeconds!=null) counts.add(String.format(Locale.ROOT,"Tablet buffer %.1f s",cacheSeconds))
        if(lead!=null) counts.add(String.format(Locale.ROOT,"PC ready %.1f s",lead))
        return headline+if(counts.isEmpty()) "" else "\n"+counts.joinToString(" · ")
    }
    private fun postProgress(now: Long,buffering: Boolean) {
        val interval=if(buffering) 1_000L else 3_000L
        if(progressInFlight==generation || now-lastProgress<interval) return
        lastProgress=now
        val id=sessionId; val task=generation
        progressInFlight=task
        BridgeApi.executor.execute {
            try {
                // Use the newest sample after any earlier HTTP work completes;
                // one queued report per generation prevents a stale-clock backlog.
                val sample=clientBuffer
                if(active && !loading && task==generation && id==sessionId && sample!=null) {
                    val body=JSONObject().put("positionSeconds",sample.position).put("paused",sample.paused)
                        .put("clientBuffering",sample.buffering)
                    sample.cacheSeconds?.let { body.put("cacheSeconds",it) }
                    BridgeApi.request("POST","/api/sessions/$id/progress",withRemoteGeneration(body,id))
                }
            } catch(_: Exception) { }
            finally { main.post { if(progressInFlight==task) progressInFlight=null } }
        }
    }
    private fun pollStatus(now: Long,buffering: Boolean) {
        val interval=if(loading || buffering || subtitleState=="preparing") 1_000L else 5_000L
        if(statusInFlight==generation || now-lastStatusPoll<interval) return
        lastStatusPoll=now
        val id=sessionId; val task=generation
        statusInFlight=task
        BridgeApi.executor.execute {
            try {
                val status=if(active && task==generation) BridgeApi.request("GET","/api/sessions/$id") else null
                val capabilityError=status?.let { runCatching { validateHardwareExtent(it) }.exceptionOrNull() }
                main.post {
                    if(statusInFlight==task) statusInFlight=null
                    if(status==null || !active || task!=generation || id!=sessionId) return@post
                    if(capabilityError!=null) { loading=false; showError(capabilityError.message ?: "The tablet cannot decode the rendered picture size."); return@post }
                    BridgeTransport.configurePlaybackCache(status)
                    updateSourceTracks(status)
                    val oldSubtitleBase=subtitleBaseDelay
                    updateSubtitleClock(status)
                    if(subtitleBaseDelay!=oldSubtitleBase) applySubtitleClock()
                    updateSubtitleState(status)
                    val processing=status.optJSONObject("processing") ?: status
                    rememberPcBuffer(status,processing)
                    val fullDuration=status.optDouble("durationSeconds",processing.optDouble("durationSeconds",0.0))
                    if(fullDuration.isFinite() && fullDuration>0 && fullDuration!=duration) {
                        duration=fullDuration
                        owner.get()?.bridgeDurationChanged(fullDuration)
                    }
                    val state=status.optString("state",processing.optString("state"))
                    val workerError=status.optString("error",processing.optString("error"))
                    if(state=="error" || state=="failed") {
                        loading=false
                        showError(workerError.takeUnless { it.isBlank() || it=="null" } ?: "The PC could not render this video. Check the selected preset.")
                    }
                }
            } catch(e: Exception) {
                main.post {
                    if(statusInFlight==task) statusInFlight=null
                    if(active && task==generation && loading && !errorVisible) {
                        statusLabel?.text="Waiting for the PC bridge…"
                    }
                }
            }
        }
    }
    fun result(result: Intent) {
        if(!active) return
        if(!completed) result.putExtra("position",(actualPosition*1000).roundToLong().coerceIn(1,Int.MAX_VALUE.toLong()).toInt())
        else result.removeExtra("position")
        result.putExtra("duration",(duration*1000).roundToLong().coerceIn(0,Int.MAX_VALUE.toLong()).toInt())
    }
    fun background(value: Boolean) {
        if(!active) return
        lastSentBackground=value
        if(waitingForFirstFrame) firstFrameWaitStarted=0L
        if(!value && interruptedStream) recoverInterruptedStream()
        main.removeCallbacks(backgroundCleanup)
        if(value) main.postDelayed(backgroundCleanup,120_000)
    }
    private fun rememberRemoteGeneration(session: JSONObject) {
        remoteLease=Pair(session.optString("id",sessionId),session.optString("generation"))
    }
    private fun withRemoteGeneration(body: JSONObject,id: String): JSONObject {
        val lease=remoteLease
        if(lease.first==id && lease.second.isNotBlank()) body.put("generation",lease.second)
        return body
    }
    fun owns(activity: MPVActivity): Boolean = active && owner.get()===activity
    fun title(activity: MPVActivity): String? = if(owns(activity)) sourceTitle else null
    fun detach(activity: MPVActivity?=null) {
        if(activity!=null && owner.get()!==activity) return
        if(!active) return
        active=false; generation++; main.removeCallbacks(tick); pendingSeek?.let { main.removeCallbacks(it) }
        pendingSeek=null; queuedSeek=null; nativeStreamOpening=false; expectedStreamUrl=null; staleSubtitleUrls.clear()
        main.removeCallbacks(backgroundCleanup)
        val id=sessionId; val played=actualPosition; val wasPaused=paused
        val progress=withRemoteGeneration(JSONObject().put("positionSeconds",played).put("paused",wasPaused),id)
        BridgeApi.cleanupExecutor.execute {
            try { BridgeApi.request("POST","/api/sessions/$id/progress",progress) } catch(_: Exception) { }
            try { BridgeApi.request("DELETE","/api/sessions/$id") } catch(_: Exception) { }
        }
        sessionDialog?.dismiss(); sessionDialog=null
        owner.clear(); panel=null; statusLabel=null; profileChip=null; subtitleStatusLabel=null
        rewindControl=null; forwardControl=null
    }
}
