package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Test

class JobMonitorTitleTest {
    @Test
    fun jobsOnlyWaitingInTheQueueAreNotSaidToBeWorkedOn() {
        val waiting = listOf(job("a", "queued"), job("b", "queued"))

        assertEquals(ProgressTitleKind.ONLY_WAITING, JobMonitorPolicy.progressTitleKind(waiting))
    }

    @Test
    fun oneRunningSwapIsNamedAsOneJobEvenWithOthersWaiting() {
        val active = listOf(job("a", "running"), job("b", "queued"), job("c", "queued"))

        assertEquals(ProgressTitleKind.ONE_RUNNING, JobMonitorPolicy.progressTitleKind(active))
    }

    @Test
    fun severalRunningSwapsAreCountedAsRunning() {
        val active = listOf(job("a", "running"), job("b", "running"), job("c", "queued"))

        assertEquals(ProgressTitleKind.MANY_RUNNING, JobMonitorPolicy.progressTitleKind(active))
    }

    private fun job(id: String, state: String) = JobSummary(id, state, "", 0.0, 0, 0)
}
