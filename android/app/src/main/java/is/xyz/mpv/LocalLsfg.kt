package `is`.xyz.mpv

import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.widget.Toast
import androidx.preference.PreferenceManager
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger

/** Optional tablet GPU stage. Decoder, source pixels and PC recipe stay independent. */
internal object LocalLsfg {
    const val PREFERENCE = "local_lsfg_multiplier"
    private const val MAX_LIBRARY_BYTES = 128L * 1024 * 1024
    private val main = Handler(Looper.getMainLooper())
    private val assets = Executors.newSingleThreadExecutor()
    private val selection = AtomicInteger()
    @Volatile var appliedMode = 1
        private set
    @Volatile private var diagnosticsRunning = false
    @Volatile private var lastStatus = ""
    @Volatile private var lastError: String? = null
    private var announcedError: String? = null
    val enabled get() = appliedMode > 1

    fun requestedMode(context: Context): Int =
        PreferenceManager.getDefaultSharedPreferences(context)
            .getString(PREFERENCE, "1")?.toIntOrNull()?.takeIf { it in 1..4 } ?: 1

    fun modeName(mode: Int): String = if (mode <= 1) "Off · original frame rate" else "LSFG 3.1 ×$mode"
    private fun directory(context: Context) = File(context.filesDir, "local-lsfg")
    private fun library(context: Context) = File(directory(context), "Lossless.dll")
    private fun digest(file: File): String {
        val hash = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(64 * 1024)
            while (true) {
                val count = input.read(buffer)
                if (count < 0) break
                hash.update(buffer, 0, count)
            }
        }
        return hash.digest().joinToString("") { "%02x".format(it.toInt() and 255) }
    }
    private fun ready(context: Context): Boolean {
        val file = library(context)
        val expected = File(directory(context), "sha256").takeIf { it.isFile }
            ?.readText()?.trim()?.takeIf { it.matches(Regex("[a-f0-9]{64}")) } ?: return false
        return file.isFile && file.length() in 64..MAX_LIBRARY_BYTES && digest(file) == expected
    }

    /** Selection is committed only after the owner's private asset is ready. */
    fun selectMode(context: Context, mode: Int, completed: (String?) -> Unit) {
        val app = context.applicationContext
        val revision = selection.incrementAndGet()
        if (mode !in 1..4) { completed("Choose Off, ×2, ×3 or ×4."); return }
        if (mode > 1 && Build.VERSION.SDK_INT < 29) {
            completed("Tablet frame generation requires Android 10 or newer."); return
        }
        assets.execute {
            val error = try {
                if (mode > 1) prepareLibrary(app)
                if (selection.get() == revision) {
                    PreferenceManager.getDefaultSharedPreferences(app).edit()
                        .putString(PREFERENCE, mode.toString()).apply()
                }
                null
            } catch (error: Exception) {
                error.message?.take(240) ?: "Could not prepare the local LSFG library."
            }
            main.post { if (selection.get() == revision) completed(error) }
        }
    }

    @Synchronized private fun prepareLibrary(context: Context) {
        if (ready(context)) return
        // Assigning the application context does not rewrite processing choices.
        BridgeApi.context = context.applicationContext
        require(BridgeApi.token.isNotBlank()) { "Pair this tablet with the PC bridge first." }
        val conn = URL(BridgeApi.normalizeServer(BridgeApi.server) + "/api/lsfg/library")
            .openConnection() as HttpURLConnection
        conn.instanceFollowRedirects = false
        conn.connectTimeout = 12_000
        conn.readTimeout = 20_000
        conn.setRequestProperty("Authorization", "Bearer " + BridgeApi.token)
        conn.setRequestProperty("Accept", "application/octet-stream")
        val folder = directory(context).apply { mkdirs() }
        val temporary = File(folder, "library.download")
        try {
            require(conn.responseCode == 200) {
                "The PC bridge could not supply the owned LSFG library (HTTP ${conn.responseCode})."
            }
            val length = conn.getHeaderField("Content-Length")?.toLongOrNull() ?: -1L
            require(length in 64..MAX_LIBRARY_BYTES) { "The PC returned an invalid LSFG library size." }
            val expected = conn.getHeaderField("X-Content-SHA256")?.lowercase()
            require(expected != null && expected.matches(Regex("[a-f0-9]{64}"))) {
                "Update the PC bridge to enable verified LSFG library transfer."
            }
            var copied = 0L
            conn.inputStream.use { input ->
                temporary.outputStream().use { output ->
                    val buffer = ByteArray(64 * 1024)
                    while (true) {
                        val count = input.read(buffer)
                        if (count < 0) break
                        copied += count
                        require(copied <= length && copied <= MAX_LIBRARY_BYTES) { "The LSFG transfer exceeded its size." }
                        output.write(buffer, 0, count)
                    }
                }
            }
            require(copied == length && digest(temporary) == expected) { "The LSFG library transfer was incomplete or changed." }
            require(temporary.inputStream().use { it.read() == 77 && it.read() == 90 }) { "The PC library is not a valid DLL." }
            check(temporary.renameTo(library(context))) { "Could not save the verified LSFG library." }
            File(folder, "sha256").writeText(expected)
        } finally {
            temporary.delete()
            conn.disconnect()
        }
    }

    /** Called only after MPV create and before its init. Off never loads LSFG. */
    fun configureBeforeInit(context: Context) {
        appliedMode = 1
        BridgeTransport.renderApiFramebuffer = false
        lastStatus = ""
        lastError = null
        announcedError = null
        val mode = requestedMode(context)
        if (mode <= 1) return
        val error = try {
            require(Build.VERSION.SDK_INT >= 29 && ready(context)) {
                "Prepare LSFG in Video settings before opening this video."
            }
            MPVLib.configureLocalLsfg(mode, library(context).absolutePath)
        } catch (error: Exception) {
            error.message ?: "The local LSFG library is unavailable."
        } catch (_: LinkageError) {
            "The local frame-generation runtime is unavailable in this build."
        }
        if (error == null) { appliedMode = mode; BridgeTransport.renderApiFramebuffer = true }
        else {
            lastError = error
            Toast.makeText(context.applicationContext, "Tablet LSFG: $error", Toast.LENGTH_LONG).show()
        }
    }

    /** These presentation requirements never modify hardware decoding. */
    fun applyRendererOptions() {
        if (!enabled) return
        for ((name, value) in listOf("vo" to "libmpv", "gpu-api" to "opengl",
            "opengl-es" to "yes", "fbo-format" to "rgba16f",
            "interpolation" to "no", "video-sync" to "audio", "video-timing-offset" to "0.15", "hwdec" to "mediacodec-copy", "hwdec-software-fallback" to "no")) {
            MPVLib.setOptionString(name, value)
        }
    }

    private var diagnostics: Runnable? = null
    fun startDiagnostics(context: Context) {
        if (!enabled) return
        diagnosticsRunning = true
        val app = context.applicationContext
        val poll = object : Runnable {
            override fun run() {
                if (!diagnosticsRunning) return
                try {
                    lastStatus = MPVLib.localLsfgStatus()
                    val status = JSONObject(lastStatus)
                    val warning=status.optString("warning").takeIf { it.isNotBlank() && it!="null" }
                    if(warning!=null && warning!=announcedError) {
                        announcedError=warning
                        Toast.makeText(app,warning,Toast.LENGTH_LONG).show()
                    }
                    val error = status.optString("error").takeIf { it.isNotBlank() && it != "null" }
                    if (error != null && error != announcedError) {
                        lastError = error
                        announcedError = error
                        Log.e("LocalLsfg", error)
                        Toast.makeText(app, "Tablet LSFG: $error", Toast.LENGTH_LONG).show()
                    }
                } catch (error: Exception) {
                    Log.w("LocalLsfg", "Frame-generation diagnostics unavailable", error)
                }
                if (diagnosticsRunning) main.postDelayed(this, 1000)
            }
        }
        diagnostics = poll
        main.post(poll)
    }

    fun endSession() {
        diagnosticsRunning = false
        diagnostics?.let { main.removeCallbacks(it) }
        diagnostics = null
        BridgeTransport.renderApiFramebuffer = false
        lastStatus = ""
        appliedMode = 1
    }

    fun describe(context: Context): String {
        val current = modeName(appliedMode)
        val next = modeName(requestedMode(context))
        val lines = mutableListOf("Current video: $current", "Next video: $next")
        lastError?.let { lines.add("Last runtime error: $it") }
        try {
            val value = JSONObject(lastStatus)
            if(value.optBoolean("fgSuspended")) {
                lines.add("LSFG suspended: full quality cannot keep up. Playing original frames; picture quality is unchanged.")
                lines.add("Generation ${"%.1f".format(value.optDouble("measuredGenerationMs"))} ms; budget ${"%.1f".format(value.optDouble("sourceBudgetMs"))} ms")
            }
            if (value.optBoolean("active")) {
                lines.add("Tablet GPU · ${value.optString("precision", "RGBA16F")}")
                lines.add("Source frames ${value.optLong("realFrames")}; generated ${value.optLong("generatedFrames")}; generated presented ${value.optLong("presentedGenerated")}; originals presented ${value.optLong("presentedOriginals")}")
                if (value.optLong("skippedFrames") > 0) lines.add("Late generated frames skipped: ${value.optLong("skippedFrames")}")
            }
        } catch (_: Exception) { }
        lines.add("Selections apply when opening the next video. PC upscaling and video quality are unchanged.")
        return lines.joinToString("\n\n")
    }
}
