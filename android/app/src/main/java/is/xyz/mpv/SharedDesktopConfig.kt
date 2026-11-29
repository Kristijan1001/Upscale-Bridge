package `is`.xyz.mpv

import android.content.Context
import android.preference.PreferenceManager
import android.util.Log

/** Portable PlayKit options, applied before the normal per-device preferences.
 * Windows backends, paths, scripts and PC upscalers are deliberately not copied.
 * Bridge's transport requirements are enforced separately for each stream.
 */
internal object SharedDesktopConfig {
    private const val MIGRATION = "desktop_playkit_defaults_v1"

    fun apply(context: Context) {
        val preferences = PreferenceManager.getDefaultSharedPreferences(context)
        if (!preferences.getBoolean(MIGRATION, false)) {
            // One-time import requested by the owner; later preference changes
            // remain effective instead of being reset whenever a video opens.
            preferences.edit()
                .putString("video_scale", "lanczos")
                .putString("video_downscale", "lanczos")
                .putString("video_sync", "display-resample")
                .putBoolean("video_interpolation", true)
                .putString("default_subtitle_language", "en,eng")
                .putBoolean(MIGRATION, true)
                .apply()
        }
        var count = 0
        context.assets.open("desktop-shared.conf").bufferedReader().useLines { lines ->
            lines.forEach { raw ->
                val line = raw.trim()
                if (line.isNotEmpty() && !line.startsWith("#")) {
                    val separator = line.indexOf('=')
                    if (separator > 0) {
                        val option = line.substring(0, separator).trim()
                        val value = line.substring(separator + 1).trim().removeSurrounding("\"")
                        MPVLib.setOptionString(option, value)
                        count++
                    }
                }
            }
        }
        Log.i("SharedDesktopConfig", "Applied $count portable PlayKit defaults; user mpv.conf can override")
    }
}
