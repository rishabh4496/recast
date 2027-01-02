package app.recast.phone

internal object JobMonitorPolicy {
    /**
     * The progress notification counts only the swaps that are running. Jobs still waiting in the queue
     * are not being worked on, so they must not be counted as "working on".
     */
    fun progressTitleKind(activeJobs: List<JobSummary>): ProgressTitleKind = when (activeJobs.count { it.state == "running" }) {
        0 -> ProgressTitleKind.ONLY_WAITING
        1 -> ProgressTitleKind.ONE_RUNNING
        else -> ProgressTitleKind.MANY_RUNNING
    }

    fun shouldStopForPausedQueue(jobs: List<JobSummary>, queuePaused: Boolean): Boolean =
        queuePaused && jobs.any { it.state == "queued" } && jobs.none { it.state == "running" }

    fun finishedTrackedIds(jobs: List<JobSummary>, trackedIds: Set<String>): List<String> =
        jobs.filter { it.id in trackedIds && (it.state == "done" || it.state == "error") }
            .map { it.id }
}

internal enum class ProgressTitleKind { ONE_RUNNING, MANY_RUNNING, ONLY_WAITING }
