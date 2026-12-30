package app.recast.phone

import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class UploadTaskRunnerTest {
    @Test
    fun preparationFailureIsReportedAndStillFinishesTheService() {
        val failure = IllegalStateException("shared file provider is unavailable")
        var reported: Exception? = null
        var finished = false
        runUploadTask(
            task = { throw failure },
            onFailure = { reported = it },
            finish = { finished = true }
        )
        assertSame(failure, reported)
        assertTrue("the foreground service must stop after preparation fails", finished)
    }
}
