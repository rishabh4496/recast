package app.recast.phone

import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.nio.charset.StandardCharsets
import java.util.Locale

internal object GitHubUpdatePolicy {
    const val MAX_RELEASE_JSON_BYTES = 2 * 1024 * 1024
    private const val ASSET_URL_PREFIX = "https://api.github.com/repos/rishabh4496/recast/releases/assets/"
    private val SHA256_DIGEST = Regex("^sha256:([0-9a-f]{64})$")
    private val REDIRECT_HOSTS = setOf(
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com"
    )

    fun parseSha256(value: String?): String? = value?.let(SHA256_DIGEST::matchEntire)?.groupValues?.get(1)

    fun isAllowedAssetUrl(url: String, assetId: Long): Boolean =
        assetId > 0 && url == "$ASSET_URL_PREFIX$assetId"

    fun isAllowedRedirectHost(host: String): Boolean = host.lowercase(Locale.ROOT) in REDIRECT_HOSTS

    @Throws(IOException::class)
    fun readReleaseJson(input: InputStream): String {
        val output = ByteArrayOutputStream()
        val buffer = ByteArray(8 * 1024)
        var total = 0
        while (true) {
            val count = input.read(buffer)
            if (count < 0) break
            total += count
            if (total > MAX_RELEASE_JSON_BYTES) throw IOException("GitHub release response is too large.")
            output.write(buffer, 0, count)
        }
        return output.toString(StandardCharsets.UTF_8.name())
    }

    fun isConfinedUpdateFile(cacheDir: File, file: File): Boolean = try {
        val cacheRoot = cacheDir.canonicalFile
        val updatesDirectory = File(cacheRoot, "updates").canonicalFile
        if (updatesDirectory.parentFile != cacheRoot) {
            false
        } else {
            val candidate = file.canonicalFile
            candidate.parentFile == updatesDirectory && candidate.name.endsWith(".apk", ignoreCase = true)
        }
    } catch (_: IOException) {
        false
    }

    fun signerMatches(downloaded: ApkMetadata, installed: ApkMetadata): Boolean =
        downloaded.signerDigests.isNotEmpty() && installed.signerDigests.isNotEmpty() &&
            downloaded.signerDigests == installed.signerDigests
}
