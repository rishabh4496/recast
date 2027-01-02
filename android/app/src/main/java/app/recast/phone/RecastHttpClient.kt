package app.recast.phone

import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.BufferedOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.nio.charset.StandardCharsets
import java.util.UUID
import javax.net.ssl.HttpsURLConnection

data class PairResult(val token: String, val deviceId: String, val deviceName: String)

data class MeResult(val local: Boolean, val deviceId: String?, val deviceName: String?, val computer: String) {
    fun belongsTo(config: ConnectionConfig): Boolean =
        !local && !deviceId.isNullOrBlank() && deviceId == config.deviceId
}

data class JobSummary(
    val id: String,
    val state: String,
    val message: String,
    val progress: Double,
    val done: Int,
    val total: Int
)

class HttpStatusException(val statusCode: Int, val detail: String?) :
    Exception(detail ?: "HTTP $statusCode")

data class UploadPart(
    val fileName: String,
    val mimeType: String,
    val sizeBytes: Long, // -1 if unknown
    val openStream: () -> InputStream,
    val fixedLength: Boolean = true
)

data class DownloadResult(
    val mimeType: String,
    val totalBytes: Long, // -1 if unknown
    val inputStream: InputStream,
    val close: () -> Unit
)

/**
 * Single pinned HTTPS client for every native request to Recast on the computer.
 * Never logs pairing codes or access tokens.
 */
class RecastHttpClient(
    private val origin: Origin,
    private val fingerprintHex: String,
    private val token: String? = null
) {
    private val tlsConfig = PinnedTls.create(fingerprintHex)

    @Volatile
    private var uploadConnection: HttpsURLConnection? = null

    private fun openConnection(path: String, connectTimeoutMs: Int = 10_000, readTimeoutMs: Int = 20_000): HttpsURLConnection {
        val targetUrl = Pinning.resolveSameOriginUrl(path, origin)
            ?: throw IllegalArgumentException("URL is outside the paired computer's origin")
        val conn = URL(targetUrl).openConnection() as HttpsURLConnection
        PinnedTls.applyTo(conn, tlsConfig)
        conn.instanceFollowRedirects = false
        conn.connectTimeout = connectTimeoutMs
        conn.readTimeout = readTimeoutMs
        conn.useCaches = false
        if (!token.isNullOrBlank()) {
            conn.setRequestProperty("Authorization", "Bearer $token")
        }
        return conn
    }

    fun pair(code: String, deviceName: String): PairResult {
        val conn = openConnection("/api/phone/pair")
        try {
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            val body = JSONObject()
                .put("code", code)
                .put("name", deviceName)
                .toString()
                .toByteArray(StandardCharsets.UTF_8)
            conn.setFixedLengthStreamingMode(body.size)
            conn.outputStream.use { it.write(body) }

            val responseText = readBodyOrThrow(conn)
            val json = JSONObject(responseText)
            val newToken = json.optString("token")
            if (newToken.isBlank()) {
                throw IllegalStateException("Server did not return an access token")
            }
            val device = json.optJSONObject("device")
            return PairResult(
                token = newToken,
                deviceId = device?.optString("id").orEmpty(),
                deviceName = device?.optString("name").orEmpty()
            )
        } finally {
            conn.disconnect()
        }
    }

    fun fetchMe(): MeResult {
        val conn = openConnection("/api/phone/me")
        try {
            conn.requestMethod = "GET"
            val json = JSONObject(readBodyOrThrow(conn))
            val device = json.optJSONObject("device")
            return MeResult(
                local = json.optBoolean("local", false),
                deviceId = device?.optString("id"),
                deviceName = device?.optString("name"),
                computer = json.optString("computer")
            )
        } finally {
            conn.disconnect()
        }
    }

    fun fetchJobs(): List<JobSummary> {
        val conn = openConnection("/api/jobs")
        try {
            conn.requestMethod = "GET"
            val array = JSONArray(readBodyOrThrow(conn))
            val out = ArrayList<JobSummary>(array.length())
            for (i in 0 until array.length()) {
                val obj = array.getJSONObject(i)
                out.add(
                    JobSummary(
                        id = obj.optString("id"),
                        state = obj.optString("state"),
                        message = obj.optString("message"),
                        progress = obj.optDouble("progress", 0.0),
                        done = obj.optInt("done", 0),
                        total = obj.optInt("total", 0)
                    )
                )
            }
            return out
        } finally {
            conn.disconnect()
        }
    }

    fun isQueuePaused(): Boolean {
        val conn = openConnection("/api/queue")
        try {
            conn.requestMethod = "GET"
            return JSONObject(readBodyOrThrow(conn)).optBoolean("paused", false)
        } finally {
            conn.disconnect()
        }
    }

    /**
     * Streams multipart/form-data (`files` field) directly to `/api/targets` without buffering
     * whole videos in memory.
     */
    fun uploadTargets(
        parts: List<UploadPart>,
        isCancelled: () -> Boolean = { false },
        onProgress: (fileIndex: Int, fileCount: Int, fileName: String, bytesSent: Long, totalBytes: Long) -> Unit
    ) {
        if (parts.isEmpty()) return
        if (isCancelled()) throw IOException("Upload cancelled")
        val boundary = "----RecastBoundary${UUID.randomUUID().toString().replace("-", "")}"
        val crlf = "\r\n".toByteArray(StandardCharsets.US_ASCII)

        val headers = parts.map { part ->
            val safeName = Pinning.sanitizeFileName(part.fileName, "upload")
                .replace("\"", "_")
                .replace("\r", "")
                .replace("\n", "")
            val safeMime = part.mimeType
                .replace("\r", "")
                .replace("\n", "")
                .ifBlank { "application/octet-stream" }
            buildString {
                append("--").append(boundary).append("\r\n")
                append("Content-Disposition: form-data; name=\"files\"; filename=\"").append(safeName).append("\"\r\n")
                append("Content-Type: ").append(safeMime).append("\r\n")
                append("\r\n")
            }.toByteArray(StandardCharsets.UTF_8)
        }
        val closing = "--$boundary--\r\n".toByteArray(StandardCharsets.US_ASCII)

        val allSizesKnown = parts.all { it.sizeBytes >= 0L && it.fixedLength }
        val totalLength = if (allSizesKnown) {
            var sum = closing.size.toLong()
            for (i in parts.indices) {
                sum += headers[i].size + parts[i].sizeBytes + crlf.size
            }
            sum
        } else {
            -1L
        }

        val conn = openConnection("/api/targets", connectTimeoutMs = 15_000, readTimeoutMs = UPLOAD_READ_TIMEOUT_MS)
        uploadConnection = conn
        try {
            // Checked after the connection is published, so a cancel that lands first is never missed.
            if (isCancelled()) throw IOException("Upload cancelled")
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "multipart/form-data; boundary=$boundary")
            if (totalLength >= 0L) {
                conn.setFixedLengthStreamingMode(totalLength)
            } else {
                conn.setChunkedStreamingMode(BUFFER_SIZE)
            }

            val buffer = ByteArray(BUFFER_SIZE)
            BufferedOutputStream(conn.outputStream, BUFFER_SIZE).use { out ->
                for (i in parts.indices) {
                    val part = parts[i]
                    out.write(headers[i])
                    var sent = 0L
                    onProgress(i, parts.size, part.fileName, 0L, part.sizeBytes)
                    var lastNotifyMs = 0L
                    val input = try {
                        part.openStream()
                    } catch (e: IOException) {
                        throw SharedFileReadException(e)
                    }
                    input.use { source ->
                        while (true) {
                            val read = readSharedFileChunk(source, buffer)
                            if (read <= 0) break
                            if (isCancelled()) throw IOException("Upload cancelled")
                            out.write(buffer, 0, read)
                            sent += read
                            val now = System.currentTimeMillis()
                            if (now - lastNotifyMs >= 150L) {
                                lastNotifyMs = now
                                onProgress(i, parts.size, part.fileName, sent, part.sizeBytes)
                            }
                        }
                    }
                    onProgress(i, parts.size, part.fileName, sent, part.sizeBytes)
                    out.write(crlf)
                }
                out.write(closing)
                out.flush()
            }

            readBodyOrThrow(conn)
        } finally {
            uploadConnection = null
            conn.disconnect()
        }
    }

    /**
     * Closes the connection of the upload in progress, if any. Closing the socket makes a blocked
     * write or read fail at once; without it, an upload keeps sending after its caller gave up.
     */
    fun cancelUpload() {
        uploadConnection?.disconnect()
    }

    /**
     * Opens a streaming GET response for a same-origin file URL. Caller must invoke `close()`.
     */
    fun openDownload(url: String): DownloadResult {
        val checked = Pinning.resolveSameOriginUrl(url, origin)
            ?: throw IllegalArgumentException("Blocked download from another address")
        val conn = openConnection(checked, connectTimeoutMs = 15_000, readTimeoutMs = 60_000)
        try {
            conn.requestMethod = "GET"
            val code = conn.responseCode
            if (code !in 200..299) {
                val detail = parseErrorDetail(conn.errorStream?.use { readAllUtf8(it) })
                conn.disconnect()
                throw HttpStatusException(code, detail)
            }
            val mime = conn.contentType?.substringBefore(';')?.trim().orEmpty()
            val length = conn.contentLengthLong
            val stream = BufferedInputStream(conn.inputStream, BUFFER_SIZE)
            return DownloadResult(
                mimeType = mime,
                totalBytes = length,
                inputStream = stream,
                close = {
                    try {
                        stream.close()
                    } catch (_: Exception) {
                    }
                    conn.disconnect()
                }
            )
        } catch (e: Exception) {
            conn.disconnect()
            throw e
        }
    }

    private fun readBodyOrThrow(conn: HttpURLConnection): String {
        val code = conn.responseCode
        val stream = if (code in 200..299) conn.inputStream else conn.errorStream
        val text = stream?.use { readAllUtf8(it) }.orEmpty()
        if (code !in 200..299) {
            throw HttpStatusException(code, parseErrorDetail(text))
        }
        return text
    }

    private fun parseErrorDetail(body: String?): String? {
        if (body.isNullOrBlank()) return null
        return try {
            val json = JSONObject(body)
            when (val detail = json.opt("detail")) {
                is String -> detail
                is JSONArray -> detail.optJSONObject(0)?.optString("msg")
                else -> null
            }?.takeIf { it.isNotBlank() }
        } catch (_: Exception) {
            null
        }
    }

    private fun readAllUtf8(stream: InputStream): String =
        stream.bufferedReader(StandardCharsets.UTF_8).use { it.readText() }

    companion object {
        const val BUFFER_SIZE = 64 * 1024
        const val UPLOAD_READ_TIMEOUT_MS = 600_000

        fun copyStreamWithProgress(
            input: InputStream,
            output: OutputStream,
            totalBytes: Long,
            onProgress: (bytesCopied: Long, totalBytes: Long) -> Unit
        ): Long {
            val buffer = ByteArray(BUFFER_SIZE)
            var copied = 0L
            var lastNotifyMs = 0L
            while (true) {
                val read = input.read(buffer)
                if (read <= 0) break
                output.write(buffer, 0, read)
                copied += read
                val now = System.currentTimeMillis()
                if (now - lastNotifyMs >= 200L) {
                    lastNotifyMs = now
                    onProgress(copied, totalBytes)
                }
            }
            onProgress(copied, totalBytes)
            output.flush()
            return copied
        }
    }
}
