package app.recast.phone

import java.util.concurrent.atomic.AtomicBoolean

/** Ensures one upload attempt can publish only one terminal result. */
internal class UploadRunGate {
    private val finished = AtomicBoolean(false)

    fun claimTerminal(): Boolean = finished.compareAndSet(false, true)

    fun isFinished(): Boolean = finished.get()
}
