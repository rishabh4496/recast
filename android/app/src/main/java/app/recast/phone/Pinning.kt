package app.recast.phone

import java.net.URI
import java.net.URLDecoder
import java.nio.charset.StandardCharsets
import java.security.MessageDigest
import java.security.cert.X509Certificate
import java.util.Locale

data class Origin(val host: String, val port: Int) {
    private val normalizedHost: String = host.trim().lowercase(Locale.ROOT).trimStart('[').trimEnd(']')

    val isIpv6: Boolean get() = normalizedHost.contains(':')

    val baseUrl: String
        get() {
            val formattedHost = if (isIpv6) "[$normalizedHost]" else normalizedHost
            return "https://$formattedHost:$port"
        }

    val displayHost: String
        get() {
            val formattedHost = if (isIpv6) "[$normalizedHost]" else normalizedHost
            return if (port == 443) formattedHost else "$formattedHost:$port"
        }

    override fun equals(other: Any?): Boolean =
        other is Origin && normalizedHost == other.normalizedHost && port == other.port

    override fun hashCode(): Int = 31 * normalizedHost.hashCode() + port
}

data class PairingInfo(val origin: Origin, val code: String, val fingerprintHex: String)

object Pinning {
    const val DEFAULT_PORT = 8601
    private val HEX_64 = Regex("^[0-9a-f]{64}$")
    private val CODE_PATTERN = Regex("^[ABCDEFGHJKMNPQRSTUVWXYZ23456789]{8}$")
    private val UNSAFE_FILE_CHARS = Regex("[\\\\/:*?\"<>|\\p{Cntrl}]+")

    fun normalizeHexFingerprint(raw: String?): String? {
        if (raw.isNullOrBlank()) return null
        val cleaned = raw.lowercase(Locale.ROOT)
            .replace(":", "")
            .replace(" ", "")
            .replace("-", "")
        return if (HEX_64.matches(cleaned)) cleaned else null
    }

    fun formatFingerprintFull(hex64: String): String {
        val normalized = normalizeHexFingerprint(hex64) ?: return hex64.uppercase(Locale.ROOT)
        return normalized.uppercase(Locale.ROOT).chunked(2).joinToString(":")
    }

    /** First 4 bytes and last 4 bytes for quick visual comparison against Recast's settings. */
    fun formatFingerprintShort(hex64: String): String {
        val normalized = normalizeHexFingerprint(hex64) ?: return hex64.uppercase(Locale.ROOT)
        val pairs = normalized.uppercase(Locale.ROOT).chunked(2)
        return "${pairs.take(4).joinToString(":")} \u2026 ${pairs.takeLast(4).joinToString(":")}"
    }

    fun sha256Bytes(data: ByteArray): ByteArray =
        MessageDigest.getInstance("SHA-256").digest(data)

    fun sha256Hex(data: ByteArray): String =
        sha256Bytes(data).joinToString("") { "%02x".format(Locale.ROOT, it) }

    fun hexToBytes(hex: String): ByteArray {
        val out = ByteArray(hex.length / 2)
        var i = 0
        while (i < out.size) {
            out[i] = hex.substring(i * 2, i * 2 + 2).toInt(16).toByte()
            i++
        }
        return out
    }

    fun certificateFingerprintHex(cert: X509Certificate): String =
        sha256Hex(cert.encoded)

    /** Constant-time check comparing a certificate's DER SHA-256 against the pinned hex digest. */
    fun verifyPin(cert: X509Certificate?, expectedHex64: String?): Boolean {
        if (cert == null) return false
        val normalized = normalizeHexFingerprint(expectedHex64) ?: return false
        val actual = sha256Bytes(cert.encoded)
        val expected = hexToBytes(normalized)
        return MessageDigest.isEqual(actual, expected)
    }

    fun verifyPinHex(actualHex64: String?, expectedHex64: String?): Boolean {
        val actual = normalizeHexFingerprint(actualHex64) ?: return false
        val expected = normalizeHexFingerprint(expectedHex64) ?: return false
        return MessageDigest.isEqual(hexToBytes(actual), hexToBytes(expected))
    }

    /**
     * Parses the QR payload:
     * `https://192.168.1.5:8601/pair#code=ABCD2345&fp=<64 hex digits>`
     */
    fun parsePairingLink(raw: String?): PairingInfo? {
        if (raw.isNullOrBlank()) return null
        val trimmed = raw.trim()
        val uri = try {
            URI(trimmed)
        } catch (_: Exception) {
            return null
        }
        if (!"https".equals(uri.scheme, ignoreCase = true)) return null
        if (uri.userInfo != null) return null
        val host = uri.host?.takeIf { it.isNotBlank() } ?: return null
        val port = if (uri.port == -1) 443 else uri.port
        if (port !in 1..65535) return null
        val path = uri.rawPath ?: ""
        if (path != "/pair" && path != "/pair/") return null

        val params = parseKeyValues(uri.rawFragment)
        val code = params["code"]?.trim()?.uppercase(Locale.ROOT) ?: return null
        if (!CODE_PATTERN.matches(code)) return null
        val fp = normalizeHexFingerprint(params["fp"]) ?: return null

        return PairingInfo(Origin(host, port), code, fp)
    }

    /**
     * Parses a user-entered computer address such as `192.168.1.5:8601`, `192.168.1.5`,
     * `https://192.168.1.5:8601`, or `[::1]:8601`. Rejects non-HTTPS schemes, userinfo, queries,
     * fragments, and non-root paths.
     */
    fun parseOrigin(raw: String?): Origin? {
        if (raw.isNullOrBlank()) return null
        val trimmed = raw.trim()
        val withScheme = when {
            trimmed.startsWith("https://", ignoreCase = true) -> trimmed
            trimmed.contains("://") -> return null
            else -> "https://$trimmed"
        }
        val uri = try {
            URI(withScheme)
        } catch (_: Exception) {
            return null
        }
        if (!"https".equals(uri.scheme, ignoreCase = true)) return null
        if (uri.userInfo != null) return null
        if (uri.rawQuery != null || uri.rawFragment != null) return null
        val path = uri.rawPath ?: ""
        if (path.isNotEmpty() && path != "/") return null

        val host = uri.host?.takeIf { it.isNotBlank() } ?: return null
        val port = if (uri.port == -1) DEFAULT_PORT else uri.port
        if (port !in 1..65535) return null
        return Origin(host, port)
    }

    fun normalizeCode(raw: String?): String? {
        if (raw.isNullOrBlank()) return null
        val cleaned = raw.trim().replace(" ", "").replace("-", "").uppercase(Locale.ROOT)
        return if (CODE_PATTERN.matches(cleaned)) cleaned else null
    }

    /**
     * Checks that an absolute URL uses HTTPS and matches the paired computer's host and port.
     */
    fun isSameOrigin(url: String?, origin: Origin): Boolean =
        matchesSecureOrigin(url, origin, allowWss = false)

    /**
     * Same as [isSameOrigin], also allowing `wss://` for WebView TLS error checks on live events.
     */
    fun isSameSecureOrigin(url: String?, origin: Origin): Boolean =
        matchesSecureOrigin(url, origin, allowWss = true)

    private fun matchesSecureOrigin(url: String?, origin: Origin, allowWss: Boolean): Boolean {
        if (url.isNullOrBlank()) return false
        val uri = try {
            URI(url.trim())
        } catch (_: Exception) {
            return false
        }
        val scheme = uri.scheme?.lowercase(Locale.ROOT) ?: return false
        if (scheme != "https" && !(allowWss && scheme == "wss")) return false
        if (uri.userInfo != null) return false
        val host = uri.host?.takeIf { it.isNotBlank() } ?: return false
        val port = if (uri.port == -1) 443 else uri.port
        return Origin(host, port) == origin
    }

    /** Resolves a possibly relative URL against our origin and returns it only if same-origin. */
    fun resolveSameOriginUrl(url: String?, origin: Origin): String? {
        if (url.isNullOrBlank()) return null
        val base = try {
            URI("${origin.baseUrl}/")
        } catch (_: Exception) {
            return null
        }
        val resolved = try {
            base.resolve(url.trim())
        } catch (_: Exception) {
            return null
        }
        val result = resolved.toString()
        return if (isSameOrigin(result, origin)) result else null
    }

    fun sanitizeFileName(raw: String?, fallback: String = "recast-file"): String {
        val candidate = raw?.trim().orEmpty()
            .substringAfterLast('/')
            .substringAfterLast('\\')
            .replace(UNSAFE_FILE_CHARS, "_")
            .trim('.', ' ')
        if (candidate.isEmpty()) return fallback
        if (candidate.length <= 120) return candidate
        // Shorten the name, but keep its extension: the server decides the file type from the extension,
        // and a name cut to 120 characters without it is rejected as an unsupported file.
        val dot = candidate.lastIndexOf('.')
        val extension = if (dot > 0 && candidate.length - dot <= 12) candidate.substring(dot) else ""
        return candidate.take(120 - extension.length) + extension
    }

    private fun parseKeyValues(raw: String?): Map<String, String> {
        if (raw.isNullOrBlank()) return emptyMap()
        val result = LinkedHashMap<String, String>()
        for (pair in raw.split('&')) {
            val eq = pair.indexOf('=')
            if (eq <= 0) continue
            val key = decodePart(pair.substring(0, eq)).lowercase(Locale.ROOT)
            val value = decodePart(pair.substring(eq + 1))
            result[key] = value
        }
        return result
    }

    private fun decodePart(value: String): String = try {
        URLDecoder.decode(value, StandardCharsets.UTF_8.name())
    } catch (_: Exception) {
        value
    }
}
