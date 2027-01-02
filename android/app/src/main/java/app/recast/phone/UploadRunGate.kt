package app.recast.phone

import java.util.concurrent.atomic.AtomicBoolean

/**
 * Ensures one upload attempt can publish only one terminal result, and can be stopped once.
 * Stopping is how a foreground-service timeout keeps the old transfer from continuing in the background.
 */
internal class UploadRunGate {
    private val finished = AtomicBoolean(false)
    private val lock = Any()
    private var cancelTransfer: (() -> Unit)? = null
    private var cancelled = false

    fun claimTerminal(): Boolean = finished.compareAndSet(false, true)

    fun isFinished(): Boolean = finished.get()

    /** Registers how to stop this attempt's transfer. Runs it at once if the run was already cancelled. */
    fun attachCancel(action: () -> Unit) {
        val runNow = synchronized(lock) {
            if (cancelled) {
                true
            } else {
                cancelTransfer = action
                false
            }
        }
        if (runNow) action()
    }

    /** Stops the transfer. Only the first call has any effect. */
    fun cancel() {
        val action = synchronized(lock) {
            if (cancelled) return
            cancelled = true
            cancelTransfer.also { cancelTransfer = null }
        }
        action?.invoke()
    }

    fun isCancelled(): Boolean = synchronized(lock) { cancelled }
}
