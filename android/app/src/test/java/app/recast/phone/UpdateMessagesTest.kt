package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Test

class UpdateMessagesTest {
    @Test
    fun packageInstallerFailureMessageDoesNotPointToDownloadsForCachedApk() {
        val fallback = "Could not open Android installer. Try the update again from Recast Settings."
        assertEquals(fallback, packageInstallerFailureMessage(null))
        assertEquals(fallback, packageInstallerFailureMessage("  "))
    }

    @Test
    fun packageInstallerFailureMessagePreservesInstallerError() {
        assertEquals("No activity found", packageInstallerFailureMessage("No activity found"))
    }
}
