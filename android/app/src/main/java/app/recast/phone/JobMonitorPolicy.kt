package app.recast.phone

internal object JobMonitorPolicy {
    fun shouldStopForPausedQueue(jobs: List<JobSummary>, queuePaused: Boolean): Boolean =
        queuePaused && jobs.any { it.state == "queued" } && jobs.none { it.state == "running" }

    fun finishedTrackedIds(jobs: List<JobSummary>, trackedIds: Set<String>): List<String> =
        jobs.filter { it.id in trackedIds && (it.state == "done" || it.state == "error") }
            .map { it.id }
}
