package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.IOException
import java.nio.charset.StandardCharsets
import org.junit.Assert.assertThrows
import org.junit.rules.TemporaryFolder
import org.junit.Rule

class GitHubUpdatePolicyTest {
    @get:Rule
    val temporaryFolder = TemporaryFolder()

    private val digest = "0123456789abcdef".repeat(4)

    @Test
    fun onlyLowercaseSha256DigestsAreAccepted() {
        assertEquals(digest, GitHubUpdatePolicy.parseSha256("sha256:$digest"))
        assertNull(GitHubUpdatePolicy.parseSha256(null))
        assertNull(GitHubUpdatePolicy.parseSha256("sha256:${digest.uppercase()}"))
        assertNull(GitHubUpdatePolicy.parseSha256("sha256:short"))
    }

    @Test
    fun assetAndRedirectUrlsStayOnTheGitHubReleaseEndpoints() {
        assertTrue(GitHubUpdatePolicy.isAllowedAssetUrl("https://api.github.com/repos/rishabh4496/recast/releases/assets/42", 42))
        assertFalse(GitHubUpdatePolicy.isAllowedAssetUrl("https://api.github.com/repos/other/recast/releases/assets/42", 42))
        assertTrue(GitHubUpdatePolicy.isAllowedRedirectHost("objects.githubusercontent.com"))
        assertTrue(GitHubUpdatePolicy.isAllowedRedirectHost("release-assets.githubusercontent.com"))
        assertFalse(GitHubUpdatePolicy.isAllowedRedirectHost("files.amazonaws.com"))
        assertFalse(GitHubUpdatePolicy.isAllowedRedirectHost("evilgithub.com"))
    }

    @Test
    fun releaseJsonIsCappedAndCachedApkMustStayInUpdatesDirectory() {
        val body = "{}"
        assertEquals(body, GitHubUpdatePolicy.readReleaseJson(ByteArrayInputStream(body.toByteArray(StandardCharsets.UTF_8))))
        assertThrows(IOException::class.java) {
            GitHubUpdatePolicy.readReleaseJson(ByteArrayInputStream(ByteArray(2 * 1024 * 1024 + 1)))
        }

        val cache = temporaryFolder.newFolder("cache")
        val updates = cache.resolve("updates").apply { mkdirs() }
        assertTrue(GitHubUpdatePolicy.isConfinedUpdateFile(cache, updates.resolve("release.apk")))
        assertFalse(GitHubUpdatePolicy.isConfinedUpdateFile(cache, cache.resolve("outside.apk")))
    }

    @Test
    fun cachedApkMustMatchInstalledSigner() {
        val installed = ApkMetadata("1.0", 1, setOf(digest))
        assertTrue(GitHubUpdatePolicy.signerMatches(installed, installed))
        assertFalse(GitHubUpdatePolicy.signerMatches(installed, installed.copy(signerDigests = emptySet())))
        assertFalse(GitHubUpdatePolicy.signerMatches(installed, installed.copy(signerDigests = setOf("other"))))
    }
}
