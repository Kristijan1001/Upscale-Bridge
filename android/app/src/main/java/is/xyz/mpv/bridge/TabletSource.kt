package `is`.xyz.mpv.bridge

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import android.util.Log
import java.io.BufferedReader
import java.io.FileInputStream
import java.io.InputStreamReader
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.SecureRandom

/**
 * Serves one video chosen on this tablet to the paired PC, so the PC can
 * process it like any other source. Byte ranges let the PC probe and seek.
 * Only GET/HEAD of /<random token>/media are answered; nothing else is exposed.
 */
object TabletSource {
    private var server: ServerSocket? = null
    @Volatile private var source: Uri? = null
    @Volatile private var token = ""
    private lateinit var appContext: Context

    fun displayName(context: Context, uri: Uri): String =
        runCatching {
            context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
                if (cursor.moveToFirst()) cursor.getString(0) else null
            }
        }.getOrNull()?.substringBeforeLast('.')?.takeIf { it.isNotBlank() } ?: "Tablet video"

    /** Start serving `uri`; returns the URL the PC uses. Call off the main thread. */
    @Synchronized
    fun start(context: Context, uri: Uri, pcServer: String): String {
        appContext = context.applicationContext
        source = uri
        token = ByteArray(18).also { SecureRandom().nextBytes(it) }
            .joinToString("") { "%02x".format(it) }
        val listening = server ?: ServerSocket(0).also { socket ->
            server = socket
            Thread({ acceptLoop(socket) }, "tablet-source").apply { isDaemon = true }.start()
        }
        // The address of the interface that reaches the PC.
        val pcHost = Uri.parse(pcServer).host ?: throw IllegalStateException("The PC address is invalid")
        val address = DatagramSocket().use { probe ->
            probe.connect(InetAddress.getByName(pcHost), 9)
            probe.localAddress.hostAddress ?: throw IllegalStateException("No network route to the PC")
        }
        return "http://$address:${listening.localPort}/$token/media"
    }

    @Synchronized
    fun stop() {
        source = null; token = ""
        runCatching { server?.close() }
        server = null
    }

    private fun acceptLoop(socket: ServerSocket) {
        while (!socket.isClosed) {
            val client = runCatching { socket.accept() }.getOrNull() ?: break
            Thread({ runCatching { serve(client) }.onFailure { Log.w("TabletSource", "request ended: ${it.javaClass.simpleName}") }; runCatching { client.close() } },
                "tablet-source-client").apply { isDaemon = true }.start()
        }
    }

    private fun serve(client: Socket) {
        client.soTimeout = 30_000
        val reader = BufferedReader(InputStreamReader(client.getInputStream(), Charsets.ISO_8859_1))
        val requestLine = reader.readLine() ?: return
        var range: String? = null
        while (true) {
            val line = reader.readLine() ?: break
            if (line.isEmpty()) break
            if (line.startsWith("Range:", true)) range = line.substringAfter(':').trim()
        }
        val parts = requestLine.split(' ')
        val output = client.getOutputStream()
        fun reply(status: String, headers: List<String> = emptyList()) {
            output.write(("HTTP/1.1 $status\r\n" + (headers + "Connection: close").joinToString("") { "$it\r\n" } + "\r\n").toByteArray(Charsets.ISO_8859_1))
        }
        val uri = source
        if (parts.size < 2 || parts[0] !in listOf("GET", "HEAD") || uri == null || token.isEmpty() || parts[1] != "/$token/media") {
            reply("404 Not Found", listOf("Content-Length: 0")); return
        }
        appContext.contentResolver.openFileDescriptor(uri, "r").use { descriptor ->
            if (descriptor == null) { reply("404 Not Found", listOf("Content-Length: 0")); return }
            FileInputStream(descriptor.fileDescriptor).channel.use { channel ->
                val total = channel.size()
                var start = 0L; var end = total - 1
                val match = range?.let { Regex("bytes=(\\d*)-(\\d*)").matchEntire(it) }
                if (range != null && match == null) { reply("416 Range Not Satisfiable", listOf("Content-Range: bytes */$total", "Content-Length: 0")); return }
                if (match != null) {
                    val (left, right) = match.destructured
                    if (left.isEmpty()) start = (total - (right.toLongOrNull() ?: 0L)).coerceAtLeast(0L)
                    else { start = left.toLong(); if (right.isNotEmpty()) end = minOf(right.toLong(), total - 1) }
                    if (start >= total || end < start) { reply("416 Range Not Satisfiable", listOf("Content-Range: bytes */$total", "Content-Length: 0")); return }
                }
                val headers = mutableListOf("Content-Type: application/octet-stream", "Accept-Ranges: bytes", "Content-Length: ${end - start + 1}", "Cache-Control: no-store")
                if (match != null) headers += "Content-Range: bytes $start-$end/$total"
                reply(if (match != null) "206 Partial Content" else "200 OK", headers)
                if (parts[0] == "HEAD") return
                channel.position(start)
                val buffer = java.nio.ByteBuffer.allocate(256 * 1024)
                var remaining = end - start + 1
                while (remaining > 0) {
                    buffer.clear(); if (remaining < buffer.capacity()) buffer.limit(remaining.toInt())
                    val read = channel.read(buffer)
                    if (read <= 0) break
                    output.write(buffer.array(), 0, read)
                    remaining -= read
                }
                output.flush()
            }
        }
    }
}
