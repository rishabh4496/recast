package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Test

class UploadTimeoutReportTest {
    @Test
    fun timeoutReportsNotificationAndCompletesWithFailure() {
        val message = "Android stopped this upload after its background transfer time limit."
        val events = mutableListOf<String>()
        UploadTimeoutReport.send(
            message = message,
            notifyFailure = { events.add("notification:$it") },
            emitDone = { success, error -> events.add("done:$success:$error") }
        )
        assertEquals(listOf("notification:$message", "done:false:$message"), events)
    }
}
