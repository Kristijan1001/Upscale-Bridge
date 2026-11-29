package `is`.xyz.mpv

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL
import java.util.concurrent.Executors

/** A PC bridge error response: HTTP status plus the engine's error code. */
internal class BridgeHttpException(val status: Int, val code: String, message: String) : IllegalStateException(message)

/** Bridge protocol, isolated from upstream mpv-android playback. */
internal object BridgeApi {
    val executor = Executors.newSingleThreadExecutor()
    val subtitleExecutor = Executors.newSingleThreadExecutor()
    // Retiring an old video must not hold the next video's control requests
    // behind a final progress/DELETE network timeout.
    val cleanupExecutor = Executors.newSingleThreadExecutor()
    private val catalogExecutor = Executors.newSingleThreadExecutor()
    @Volatile private var catalogRefreshInFlight=false

    fun refreshCatalogInBackground() {
        synchronized(this) {
            if(catalogRefreshInFlight) return
            catalogRefreshInFlight=true
        }
        val currentServer=server
        catalogExecutor.execute {
            try {
                val items=request("GET","/api/profiles").getJSONArray("profiles")
                if(server==currentServer) { profiles=items; ensureSupportedProfile(items) }
            } catch(_: Exception) { }
            finally { catalogRefreshInFlight=false }
        }
    }
    lateinit var context: Context
    val prefs get() = context.getSharedPreferences("upscale_bridge", Context.MODE_PRIVATE)
    var server: String
        get() = prefs.getString("server", "http://192.168.1.10:8765")!!
        set(value) { prefs.edit().putString("server", normalizeServer(value)).apply() }
    var token: String
        get() = prefs.getString("token", "")!!
        set(value) { prefs.edit().putString("token", value).apply() }
    var profile: String
        get() = prefs.getString("profile", "")!!
        set(value) { prefs.edit().putString("profile", value).apply() }
    var profiles: JSONArray
        get() = try { JSONArray(prefs.getString("profiles", "[]")) } catch (_: Exception) { JSONArray() }
        set(value) { prefs.edit().putString("profiles", value.toString()).apply() }
    var exactRgb: Boolean
        get() = streamQuality=="exact"
        set(value) { streamQuality=if(value) "exact" else "high" }
    var streamQuality: String
        get() = prefs.getString("stream_quality","high")!!
        set(value) { prefs.edit().putString("stream_quality",if(value=="exact") "exact" else "high").apply() }

    data class Addon(val id: String,val enabled: Boolean)

    fun addonBase(id: String,items: JSONArray=profiles): String {
        val item=(0 until items.length()).mapNotNull { items.optJSONObject(it) }.firstOrNull { it.optString("id")==id }
        return item?.optString("baseId")?.takeIf { it.isNotBlank() }
            ?: id.removeSuffix("-rgb").removeSuffix("-hq")
    }
    fun addonVariant(id: String,quality: String=streamQuality,items: JSONArray=profiles): String {
        val all=(0 until items.length()).mapNotNull { items.optJSONObject(it) }
        val base=addonBase(id,items)
        val suffix=if(quality=="exact") "-rgb" else "-hq"
        val direct=id.removeSuffix("-rgb").removeSuffix("-hq")+suffix
        return all.firstOrNull { it.optString("id")==direct }?.optString("id")
            ?: all.firstOrNull {
                it.optString("baseId").ifBlank { it.optString("id").removeSuffix("-rgb").removeSuffix("-hq") }==base && it.optString("id").endsWith(suffix)
            }?.optString("id")
            ?: base+suffix
    }
    fun addonSelections(items: JSONArray=profiles,quality: String=streamQuality): List<Addon> {
        val stored=try { JSONArray(prefs.getString("addon_selection","[]")) } catch(_: Exception) { JSONArray() }
        val seen=mutableSetOf<String>()
        return (0 until stored.length()).mapNotNull { index ->
            val entry=stored.optJSONObject(index) ?: return@mapNotNull null
            val id=entry.optString("id")
            if(id.isBlank() || !seen.add(addonBase(id,items))) null
            else Addon(addonVariant(id,quality,items),entry.optBoolean("enabled",true))
        }
    }
    fun saveAddons(addons: List<Addon>,quality: String=streamQuality,items: JSONArray=profiles) {
        val array=JSONArray(); val enabled=mutableListOf<String>(); val seen=mutableSetOf<String>()
        for(addon in addons) {
            val id=addonVariant(addon.id,quality,items)
            if(id.isBlank() || !seen.add(addonBase(id,items))) continue
            array.put(JSONObject().put("id",id).put("enabled",addon.enabled))
            if(addon.enabled) enabled.add(id)
        }
        prefs.edit().putString("addon_selection",array.toString())
            .putString("stream_quality",if(quality=="exact") "exact" else "high")
            .putString("profile",enabled.firstOrNull().orEmpty()).apply()
    }
    fun enabledProfileIds(addons: List<Addon> = addonSelections()): JSONArray =
        JSONArray().apply { addons.filter { it.enabled }.forEach { put(it.id) } }
    fun compositionRequest(): JSONObject = JSONObject().put("profileIds",enabledProfileIds())
        .put("quality",streamQuality).put("profileId",profile)

    fun initialize(ctx: Context) {
        context = ctx.applicationContext
        if(!prefs.contains("stream_quality")) streamQuality="high"
        if(!prefs.contains("addon_selection")) {
            saveAddons(listOf(Addon(profile.ifBlank { defaultProfile(profiles) },true)))
        }
        ensureSupportedProfile()
    }
    fun ensureSupportedProfile(items: JSONArray = profiles) {
        saveAddons(addonSelections(items),streamQuality,items)
    }
    fun normalizeServer(value: String): String {
        var clean = value.trim().trimEnd('/')
        if (!clean.contains("://")) clean = "http://$clean"
        val uri = URI(clean)
        require(uri.scheme in listOf("http", "https") && !uri.host.isNullOrBlank() && uri.userInfo == null && uri.query == null && uri.fragment == null) { "Enter the PC bridge HTTP or HTTPS address." }
        return clean
    }
    fun request(method: String, path: String, body: JSONObject? = null, authorized: Boolean = true): JSONObject {
        val url = URL(server + path)
        val conn = url.openConnection() as HttpURLConnection
        conn.instanceFollowRedirects = false
        conn.requestMethod = method
        conn.connectTimeout = 12_000
        val startsRender = method == "POST" &&
            (path == "/api/sessions" || path.matches(Regex("/api/sessions/[^/]+/seek")))
        conn.readTimeout = if (startsRender) 180_000 else 15_000
        conn.setRequestProperty("Accept", "application/json")
        if (authorized && token.isNotEmpty()) conn.setRequestProperty("Authorization", "Bearer $token")
        try {
            if (body != null) {
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            }
            val status = conn.responseCode
            val text = (if (status in 200..299) conn.inputStream else conn.errorStream)?.bufferedReader()?.use { it.readText() }.orEmpty()
            val json = try { if (text.isBlank()) JSONObject() else JSONObject(text) } catch (_: Exception) { JSONObject().put("error", text.take(300)) }
            if (status !in 200..299) throw BridgeHttpException(status, json.optString("error"),
                json.optString("detail", json.optString("message", json.optString("error", "PC bridge returned HTTP $status"))))
            return json
        } finally { conn.disconnect() }
    }
    fun defaultProfile(items: JSONArray): String {
        val suffix=if(exactRgb) "-rgb" else "-hq"
        for (i in 0 until items.length()) if (items.getJSONObject(i).optString("id")=="general$suffix") return "general$suffix"
        for (i in 0 until items.length()) {
            val p = items.getJSONObject(i)
            if (p.optString("name").contains("General", true) && p.optString("id").endsWith(suffix)) return p.getString("id")
        }
        for (i in 0 until items.length()) if (items.getJSONObject(i).optBoolean("recommended") && items.getJSONObject(i).optString("id").endsWith(suffix)) return items.getJSONObject(i).getString("id")
        return "general$suffix"
    }
    fun profileName(id: String = profile): String {
        val items = profiles
        for (i in 0 until items.length()) if (items.getJSONObject(i).optString("id") == id) return items.getJSONObject(i).optString("name", id)
        return id.ifBlank { "General" }
    }
}
