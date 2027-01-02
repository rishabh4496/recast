package app.recast.phone

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PendingShareRetryPolicyTest {
    @Test
    fun offersWaitingFilesWhenNothingElseIsOpen() {
        assertTrue(PendingShareRetryPolicy.shouldOffer(2, uploadActive = false, dialogShowing = false, declinedThisSession = false))
    }

    @Test
    fun laterStaysDeclinedWhenTheAppComesBackToTheScreen() {
        // "Later" was chosen earlier: returning from the camera, the file chooser or Settings must not ask again.
        assertFalse(PendingShareRetryPolicy.shouldOffer(2, uploadActive = false, dialogShowing = false, declinedThisSession = true))
    }

    @Test
    fun doesNotOfferWhileAnUploadOfTheSameFilesIsRunning() {
        assertFalse(PendingShareRetryPolicy.shouldOffer(2, uploadActive = true, dialogShowing = false, declinedThisSession = false))
    }

    @Test
    fun doesNotOfferWithoutWaitingFilesOrOverAnOpenDialog() {
        assertFalse(PendingShareRetryPolicy.shouldOffer(0, uploadActive = false, dialogShowing = false, declinedThisSession = false))
        assertFalse(PendingShareRetryPolicy.shouldOffer(2, uploadActive = false, dialogShowing = true, declinedThisSession = false))
    }
}
