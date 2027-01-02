package app.recast.phone

/**
 * Says whether a pending-files upload is still running. A run holds the lease from the moment
 * it is requested until its worker has finished. A timeout does not release it, because the
 * transfer may still be finishing, and sending the same files again would upload them twice.
 */
internal class PendingUploadLease {
    private val lock = Any()
    private var reserved = false
    private val runs = HashSet<Int>()

    /** Reserves the lease before a start request is sent. False while another run holds it. */
    fun reserve(): Boolean = synchronized(lock) {
        if (reserved || runs.isNotEmpty()) {
            false
        } else {
            reserved = true
            true
        }
    }

    /** Gives back a reservation whose start request could not be sent. */
    fun release() {
        synchronized(lock) { reserved = false }
    }

    /** The reserved request reached the service as [startId]. */
    fun begin(startId: Int) {
        synchronized(lock) {
            reserved = false
            runs.add(startId)
        }
    }

    /** The worker for [startId] has finished: it succeeded, failed, or was stopped by a timeout. */
    fun end(startId: Int) {
        synchronized(lock) { runs.remove(startId) }
    }

    fun isActive(): Boolean = synchronized(lock) { reserved || runs.isNotEmpty() }
}
