package `is`.xyz.mpv

import android.content.Context
import android.util.AttributeSet
import android.util.Log
import android.view.SurfaceHolder
import android.view.SurfaceView

// Contains only the essential code needed to get a picture on the screen

abstract class BaseMPVView(context: Context, attrs: AttributeSet) : SurfaceView(context, attrs), SurfaceHolder.Callback {
    private var initialized=false
    private var surfaceRevision=0
    /**
     * Initialize libmpv.
     *
     * Call this once before the view is shown.
     */
    fun initialize(configDir: String, cacheDir: String) {
        MPVLib.create(context.applicationContext)
        LocalLsfg.configureBeforeInit(context)

        /* set normal options (user-supplied config can override) */
        MPVLib.setOptionString("config", "yes")
        MPVLib.setOptionString("config-dir", configDir)
        for (opt in arrayOf("gpu-shader-cache-dir", "icc-cache-dir"))
            MPVLib.setOptionString(opt, cacheDir)
        initOptions()
        LocalLsfg.applyRendererOptions()

        MPVLib.init()

        /* set hardcoded options */
        postInitOptions()
        LocalLsfg.applyRendererOptions()
        // could mess up VO init before surfaceCreated() is called
        MPVLib.setOptionString("force-window", "no")
        // A Bridge seek retires the old live stream before its replacement is
        // ready. idle=once exits libmpv if that first open is interrupted; the
        // resulting SHUTDOWN used to close the activity during an early seek.
        // Keep this after user config and postInitOptions, like force-window.
        MPVLib.setOptionString("idle", if (BridgeSession.active) "yes" else "once")

        initialized=true
        holder.addCallback(this)
        observeProperties()
        LocalLsfg.startDiagnostics(context)
    }

    /**
     * Deinitialize libmpv.
     *
     * Call this once before the view is destroyed.
     */
    fun destroy() {
        // Disable surface callbacks to avoid using uninitialized mpv state
        holder.removeCallback(this)
        if(!initialized) return
        initialized=false
        surfaceRevision++
        LocalLsfg.endSession()
        MPVLib.destroy()
    }

    protected abstract fun initOptions()
    protected abstract fun postInitOptions()

    protected abstract fun observeProperties()

    private var filePath: String? = null

    /**
     * Set the first file to be played once the player is ready.
     */
    fun playFile(filePath: String) {
        this.filePath = filePath
    }

    private var voInUse: String = "gpu"

    /**
     * Sets the VO to use.
     * It is automatically disabled/enabled when the surface dis-/appears.
     */
    fun setVo(vo: String) {
        voInUse = if (LocalLsfg.enabled) "libmpv" else vo
        MPVLib.setOptionString("vo", voInUse)
    }

    // Surface callbacks

    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {
        if(!initialized) return
        if (LocalLsfg.enabled) MPVLib.setLocalLsfgSurfaceSize(width, height)
        else MPVLib.setPropertyString("android-surface-size", "${width}x$height")
    }

    override fun surfaceCreated(holder: SurfaceHolder) {
        if(!initialized) return
        Log.w(TAG, "attaching surface")
        if (LocalLsfg.enabled) {
            MPVLib.setPropertyString("vo", "libmpv")
            MPVLib.setLocalLsfgSurfaceSize(holder.surfaceFrame.width(), holder.surfaceFrame.height())
        }
        MPVLib.attachSurface(holder.surface)
        // This forces mpv to render subs/osd/whatever into our surface even if it would ordinarily not
        if(!LocalLsfg.enabled) MPVLib.setOptionString("force-window", "yes")

        val revision=++surfaceRevision
        fun loadWhenReady(attempt: Int=0) {
            if(!initialized || revision!=surfaceRevision) return
            if(LocalLsfg.enabled) {
                val status=try { org.json.JSONObject(MPVLib.localLsfgStatus()) } catch(_: Exception) { null }
                val error=status?.optString("error").orEmpty()
                if(error.isNotBlank() && error!="null") return // diagnostics exposes the actual native error
                if(status?.optBoolean("active")!=true) {
                    if(attempt<600) postDelayed({loadWhenReady(attempt+1)},50)
                    else android.widget.Toast.makeText(context,"Tablet LSFG did not become ready. Choose Off for the next video.",android.widget.Toast.LENGTH_LONG).show()
                    return
                }
            }
            if(LocalLsfg.enabled) MPVLib.setOptionString("force-window","yes")
            if(filePath!=null) {
                MPVLib.command(BridgeSession.loadFileCommand(filePath as String))
                filePath=null
            } else MPVLib.setPropertyString("vo",voInUse)
        }
        loadWhenReady()
    }

    override fun surfaceDestroyed(holder: SurfaceHolder) {
        if(!initialized) return
        surfaceRevision++
        Log.w(TAG, "detaching surface")
        // The local renderer owns its render API context: join its thread
        // before dismantling the VO. The established direct-surface path below
        // retains its original ordering when local generation is disabled.
        if (LocalLsfg.enabled) MPVLib.detachSurface()
        MPVLib.setPropertyString("vo", "null")
        MPVLib.setPropertyString("force-window", "no")
        // Note that before calling detachSurface() we need to be sure that libmpv
        // is done using the surface.
        // FIXME: There could be a race condition here, because I don't think
        // setting a property will wait for VO deinit.
        if (!LocalLsfg.enabled) MPVLib.detachSurface()
    }

    companion object {
        private const val TAG = "mpv"
    }
}
