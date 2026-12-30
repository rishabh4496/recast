package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class JobMonitorPolicyTest {
    @Test
    fun pausedQueueWithOnlyQueuedJobsStopsPolling() {
        val queued = listOf(job("queued", "queued"))

        assertTrue(JobMonitorPolicy.shouldStopForPausedQueue(queued, queuePaused = true))
        assertFalse(JobMonitorPolicy.shouldStopForPausedQueue(queued, queuePaused = false))
        assertFalse(JobMonitorPolicy.shouldStopForPausedQueue(listOf(job("running", "running")), queuePaused = true))
    }

    @Test
    fun cancelledJobsAreNotReportedAsFinished() {
        val tracked = setOf("cancelled", "done", "error")
        val terminal = listOf(
            job("cancelled", "cancelled"),
            job("done", "done"),
            job("error", "error")
        )

        assertEquals(listOf("done", "error"), JobMonitorPolicy.finishedTrackedIds(terminal, tracked))
        assertTrue(JobMonitorPolicy.finishedTrackedIds(listOf(job("cancelled", "cancelled")), setOf("cancelled")).isEmpty())
    }

    private fun job(id: String, state: String) = JobSummary(id, state, "", 0.0, 0, 0)
}
