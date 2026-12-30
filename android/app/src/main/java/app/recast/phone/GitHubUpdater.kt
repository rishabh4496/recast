package app.recast.phone

import android.content.Context
import android.content.pm.PackageManager
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.util.Locale
import javax.net.ssl.HttpsURLConnection

data class RecastReleaseUpdate(
    val versionName: String,
    val assetName: String,
    val assetId: Long,
    val assetUrl: String,
    val assetSize: Long,
    val sha256: String,
    val releaseUrl: String,
    val releaseNotes: String
)

/** Reads and downloads the Android APK attached to the latest private Recast GitHub release. */
class GitHubUpdater(private val context: Context) {
    fun check(token: String): RecastReleaseUpdate? {
        val connection = apiConnection(LATEST_RELEASE_URL, token, "application/vnd.github+json")
        try {
            val status = connection.responseCode
            if (status == HttpURLConnection.HTTP_NOT_FOUND) {
                throw UpdateException("GitHub could not find a published release. Check that this token can read rishabh4496/recast.")
            }
            if (status !in 200..299) throw httpError(status)
            val body = connection.inputStream.use(GitHubUpdatePolicy::readReleaseJson)
            val release = JSONObject(body)
            val assets = release.optJSONArray("assets")
                ?: throw UpdateException("The latest GitHub release has no assets.")
            var asset: JSONObject? = null
            var version: String? = null
            for (index in 0 until assets.length()) {
                val candidate = assets.optJSONObject(index) ?: continue
                val match = ANDROID_APK.matchEntire(candidate.optString("name")) ?: continue
                val candidateVersion = match.groupValues[1]
                if (version == null || compareVersions(candidateVersion, version) > 0) {
                    asset = candidate
                    version = candidateVersion
                }
            }
            val apk = asset ?: throw UpdateException("The latest release needs an Android APK named Recast-Android-<version>.apk.")
            val releaseVersion = version ?: throw UpdateException("The Android APK version is missing from its filename.")
            if (compareVersions(releaseVersion, BuildConfig.VERSION_NAME) <= 0) return null

            val assetId = apk.optLong("id", -1L)
            val assetUrl = apk.optString("url")
            val assetSize = apk.optLong("size", -1L)
            if (!GitHubUpdatePolicy.isAllowedAssetUrl(assetUrl, assetId)) {
                throw UpdateException("GitHub returned an invalid Android APK asset.")
            }
            if (assetSize !in 1..MAX_APK_BYTES) throw UpdateException("The Android APK size is missing or too large.")

            val digest = GitHubUpdatePolicy.parseSha256(apk.optString("digest"))
                ?: throw UpdateException("GitHub returned an invalid Android APK SHA-256 digest.")
            val releaseUrl = release.optString("html_url", "https://github.com/rishabh4496/recast/releases")
                .takeIf { it.startsWith("https://github.com/rishabh4496/recast/") }
                ?: "https://github.com/rishabh4496/recast/releases"
            return RecastReleaseUpdate(
                versionName = releaseVersion,
                assetName = apk.optString("name"),
                assetId = assetId,
                assetUrl = assetUrl,
                assetSize = assetSize,
                sha256 = digest,
                releaseUrl = releaseUrl,
                releaseNotes = release.optString("body").take(4000)
            )
        } finally {
            connection.disconnect()
        }
    }

    fun download(update: RecastReleaseUpdate, token: String, onProgress: (Long, Long) -> Unit): File {
        if (!GitHubUpdatePolicy.isAllowedAssetUrl(update.assetUrl, update.assetId)) {
            throw UpdateException("GitHub returned an invalid Android APK asset.")
        }
        val directory = File(context.cacheDir, "updates").apply { mkdirs() }
        val output = File(directory, "Recast-Android-${update.versionName}.apk")
        val partial = File(directory, "Recast-Android-${update.versionName}.download")
        if (!GitHubUpdatePolicy.isConfinedUpdateFile(context.cacheDir, output) ||
            partial.canonicalFile.parentFile?.equals(directory.canonicalFile) != true
        ) {
            throw UpdateException("The Android APK path is outside the update cache.")
        }
        if (GitHubUpdatePolicy.parseSha256("sha256:${update.sha256}") != update.sha256) {
            throw UpdateException("The Android APK SHA-256 digest is invalid.")
        }
        val connection = assetConnection(update.assetUrl, token)
        try {
            val status = connection.responseCode
            if (status !in 200..299) throw httpError(status)
            val contentLength = connection.contentLengthLong
            if (contentLength > MAX_APK_BYTES) throw UpdateException("The Android APK is larger than expected.")
            val digest = MessageDigest.getInstance("SHA-256")
            var copied = 0L
            connection.inputStream.use { input ->
                FileOutputStream(partial).use { fileOutput ->
                    val buffer = ByteArray(DEFAULT_BUFFER_SIZE * 4)
                    while (true) {
                        val count = input.read(buffer)
                        if (count < 0) break
                        copied += count
                        if (copied > MAX_APK_BYTES || copied > update.assetSize) {
                            throw UpdateException("The downloaded APK exceeded the size published by GitHub.")
                        }
                        digest.update(buffer, 0, count)
                        fileOutput.write(buffer, 0, count)
                        onProgress(copied, update.assetSize)
                    }
                    fileOutput.fd.sync()
                }
            }
            if (copied != update.assetSize) throw UpdateException("The Android APK download was incomplete. Try again.")
            val actualDigest = digest.digest().joinToString("") { "%02x".format(it) }
            if (actualDigest != update.sha256) {
                throw UpdateException("The downloaded APK failed GitHub's SHA-256 check.")
            }
            if (output.exists() && !output.delete()) throw UpdateException("Could not replace the cached Android APK.")
            if (!partial.renameTo(output)) throw UpdateException("Could not save the downloaded Android APK.")
            return output
        } catch (error: Exception) {
            partial.delete()
            throw error
        } finally {
            connection.disconnect()
        }
    }

    @Suppress("DEPRECATION")
    fun inspectApk(file: File): ApkMetadata {
        val info = context.packageManager.getPackageArchiveInfo(file.absolutePath, PackageManager.GET_SIGNING_CERTIFICATES)
            ?: throw UpdateException("Android could not read the downloaded APK.")
        if (info.packageName != context.packageName) throw UpdateException("This release is not a Recast Android app.")
        return ApkMetadata(info.versionName.orEmpty(), info.longVersionCode, signerDigests(info))
    }

    @Suppress("DEPRECATION")
    fun installedMetadata(): ApkMetadata {
        val info = context.packageManager.getPackageInfo(context.packageName, PackageManager.GET_SIGNING_CERTIFICATES)
        return ApkMetadata(info.versionName.orEmpty(), info.longVersionCode, signerDigests(info))
    }

    private fun signerDigests(info: android.content.pm.PackageInfo): Set<String> =
        info.signingInfo?.apkContentsSigners?.map { signature ->
            MessageDigest.getInstance("SHA-256").digest(signature.toByteArray())
                .joinToString("") { "%02x".format(it) }
        }?.toSet().orEmpty()

    private fun apiConnection(address: String, token: String, accept: String): HttpsURLConnection =
        (URL(address).openConnection() as HttpsURLConnection).apply {
            connectTimeout = CONNECT_TIMEOUT_MS
            readTimeout = READ_TIMEOUT_MS
            requestMethod = "GET"
            setRequestProperty("Accept", accept)
            setRequestProperty("Authorization", "Bearer $token")
            setRequestProperty("X-GitHub-Api-Version", GITHUB_API_VERSION)
            setRequestProperty("User-Agent", "Recast-Android/${BuildConfig.VERSION_NAME}")
            instanceFollowRedirects = false
        }

    private fun assetConnection(address: String, token: String): HttpsURLConnection {
        val api = apiConnection(address, token, "application/octet-stream")
        val status = api.responseCode
        if (status in 200..299) return api
        if (status !in REDIRECT_CODES) {
            api.disconnect()
            throw httpError(status)
        }
        val location = api.getHeaderField("Location")
        api.disconnect()
        if (location.isNullOrBlank()) throw UpdateException("GitHub did not provide the APK download location.")
        val redirected = URL(URL(address), location)
        val host = redirected.host.lowercase(Locale.ROOT)
        val allowed = GitHubUpdatePolicy.isAllowedRedirectHost(host)
        if (redirected.protocol != "https" || redirected.userInfo != null || redirected.port !in listOf(-1, 443) || !allowed) {
            throw UpdateException("GitHub returned an unsafe APK download address.")
        }
        return (redirected.openConnection() as HttpsURLConnection).apply {
            connectTimeout = CONNECT_TIMEOUT_MS
            readTimeout = READ_TIMEOUT_MS
            requestMethod = "GET"
            setRequestProperty("Accept", "application/octet-stream")
            setRequestProperty("User-Agent", "Recast-Android/${BuildConfig.VERSION_NAME}")
            instanceFollowRedirects = false
        }
    }

    private fun httpError(status: Int): UpdateException = when (status) {
        401 -> UpdateException("GitHub rejected the saved token. Check it or save a new token with Contents: read-only access.")
        403 -> UpdateException("GitHub denied release access. Check that this token can read rishabh4496/recast and has not expired.")
        404 -> UpdateException("GitHub could not find the Android release asset. Check the release and APK filename.")
        else -> UpdateException("GitHub update check failed (HTTP $status). Try again later.")
    }

    private fun compareVersions(left: String, right: String): Int {
        val leftParts = parseVersion(left)
        val rightParts = parseVersion(right)
        for (index in 0 until maxOf(leftParts.size, rightParts.size)) {
            val a = leftParts.getOrElse(index) { 0 }
            val b = rightParts.getOrElse(index) { 0 }
            if (a != b) return a.compareTo(b)
        }
        return 0
    }

    private fun parseVersion(value: String): List<Int> = value.split('.').map { part ->
        part.toIntOrNull() ?: throw UpdateException("The Android APK release version is not numeric.")
    }

    private class UpdateException(message: String) : IOException(message)

    companion object {
        private const val OWNER = "rishabh4496"
        private const val REPO = "recast"
        private const val LATEST_RELEASE_URL = "https://api.github.com/repos/$OWNER/$REPO/releases/latest"
        private const val GITHUB_API_VERSION = "2026-03-10"
        private const val CONNECT_TIMEOUT_MS = 20_000
        private const val READ_TIMEOUT_MS = 30_000
        private const val MAX_APK_BYTES = 100L * 1024 * 1024
        private val REDIRECT_CODES = setOf(301, 302, 303, 307, 308)
        private val ANDROID_APK = Regex("(?i)^Recast-Android-(\\d+(?:\\.\\d+){1,3})\\.apk$")
    }
}

data class ApkMetadata(val versionName: String, val versionCode: Long, val signerDigests: Set<String>)
