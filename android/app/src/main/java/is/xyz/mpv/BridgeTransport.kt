package `is`.xyz.mpv

import android.content.Context
import android.util.Log
import org.json.JSONObject
import java.io.File

/** Stream decoding requirements, kept separate from the user's shader list. */
internal object BridgeTransport {
    const val RGB_ATLAS = "hevc-main10-lossless-rgb-atlas-v1"
    const val RGB_PLANES = "hevc-main10-lossless-rgb-planes-v2"
    const val HIGH_QUALITY = "hevc-main10-high-quality-yuv420"
    const val FORWARD_CACHE_BYTES = 1073741824L
    const val BACK_CACHE_BYTES = 134217728L
    const val FORWARD_CACHE_SECONDS = 160
    const val AUDIO_BACKENDS = "aaudio,audiotrack,opensles"
    var renderApiFramebuffer = false
    private var activeFormat: String? = null
    private var installedShader: String? = null
    var forwardCacheSeconds = FORWARD_CACHE_SECONDS.toDouble()
        private set
    private val requirements = linkedMapOf(
        "hwdec" to "mediacodec-copy",
        "hwdec-codecs" to "hevc",
        "hwdec-software-fallback" to "no",
        "gpu-dumb-mode" to "no",
        "fbo-format" to "rgba16hf",
        "deband" to "no"
    )

    fun initialize() { installedShader = null; activeFormat=null; forwardCacheSeconds=FORWARD_CACHE_SECONDS.toDouble() }
    fun supported(format: String): Boolean = format==RGB_ATLAS || format==RGB_PLANES || format==HIGH_QUALITY

    /** Bridge playback uses the established ten-bit hardware-copy path. */
    fun acceptsDecodedFormat(decoder: String, pixel: String): Boolean {
        return decoder=="mediacodec-copy" && pixel in setOf("p010","p010le","yuv420p10","yuv420p10le")
    }

    fun configurePlaybackCache(session: JSONObject) {
        // Older PCs omit this field. A missing/invalid status must not undo a
        // valid setting received when the current stream was opened.
        val seconds=session.optDouble("playbackCacheSeconds",Double.NaN)
        if(!seconds.isFinite()) return
        val next=seconds.coerceIn(5.0,600.0)
        if(next==forwardCacheSeconds) return
        forwardCacheSeconds=next
        // This adjusts the live demuxer's upper limit. Do not reload, pause or
        // wait for the cache to fill when the PC setting changes.
        if(activeFormat!=null) MPVLib.setPropertyDouble("cache-secs",next)
    }

    fun apply(context: Context, format: String) {
        if (!supported(format)) {
            remove(); activeFormat=null
            return
        }
        activeFormat=format
        // A PC seek is a new zero-based stream, not a gapless next song. Set
        // this before loadfile unloads the old file: mpv then closes AudioTrack
        // and discards its buffered samples/device timestamp for this generation.
        MPVLib.setPropertyString("gapless-audio","no")
        // Prefer the native audio output, avoiding Java AudioTrack's timestamp
        // extrapolation. Keep fallbacks for devices that cannot open AAudio.
        if (MPVLib.getPropertyString("options/ao") != AUDIO_BACKENDS)
            MPVLib.setPropertyString("ao", AUDIO_BACKENDS)
        if(format==HIGH_QUALITY) { remove(); return }
        val name=if(format==RGB_PLANES) "bridge-rgb-planes-v2.glsl" else "bridge-rgb-atlas-v1.glsl"
        val shader = File(context.filesDir, name)
        if (installedShader==shader.path) return
        if (installedShader!=null) remove()
        val bytes = context.assets.open(name).use { it.readBytes() }
        if (!shader.exists() || !shader.readBytes().contentEquals(bytes)) shader.writeBytes(bytes)
        // Install the reconstruction as a per-file option in loadFileCommand.
        // That makes every seek/profile replacement carry its required shader.
        installedShader = shader.path
        Log.i("BridgeTransport", "Configured format=$format shader=${shader.path} vo=${MPVLib.getPropertyString("vo")}")
    }

    fun fileOptions(): List<String> = buildList {
        if(activeFormat==null) return@buildList
        // The PC always supplies a live Matroska stream with video origin 0.
        // Do not hold loadfile open while probing its first cluster or tail.
        add("demuxer-mkv-probe-start-time=no")
        add("demuxer-mkv-probe-video-duration=no")
        add("cache-pause-initial=no")
        add("cache-pause-wait=1")
        // These are upper limits for forward read-ahead, not startup targets.
        // Per-file options also override a smaller user mpv.conf cache.
        add("cache=yes")
        add("cache-secs=$forwardCacheSeconds")
        add("demuxer-max-bytes=$FORWARD_CACHE_BYTES")
        add("demuxer-max-back-bytes=$BACK_CACHE_BYTES")
        add("gapless-audio=no")
        add("initial-audio-sync=yes")
        add("video-sync=audio")
        // The PC already rendered the processing chain. A standalone desktop
        // display-resample/interpolation preference must not run a second
        // temporal renderer over a high-resolution bridge stream.
        add("interpolation=no")
        for ((key,value) in requirements) {
            if(installedShader!=null || key in setOf("hwdec","hwdec-codecs","hwdec-software-fallback")) add("$key=${if(key=="fbo-format" && renderApiFramebuffer) "rgba16f" else value}")
        }
        installedShader?.let { path ->
            add("glsl-shaders-pre=%${path.toByteArray(Charsets.UTF_8).size}%$path")
            // V2's 1:2 SAR describes the packed carrier. Reconstruction restores
            // square RGB pixels; libass must not apply the carrier PAR again.
            if (File(path).name == "bridge-rgb-planes-v2.glsl")
                add("sub-ass-video-aspect-override=1")
        }
    }

    fun verifyLoaded() {
        if(activeFormat==null) return
        Log.i("BridgeTransport", "Loaded shaders=${MPVLib.getPropertyString("glsl-shaders")} vo=${MPVLib.getPropertyString("current-vo")} matrix=${MPVLib.getPropertyString("video-params/colormatrix")} decoder=${MPVLib.getPropertyString("hwdec-current")} format=${MPVLib.getPropertyString("video-params/pixelformat")}")
    }

    private fun remove() {
        installedShader = null
    }
}
