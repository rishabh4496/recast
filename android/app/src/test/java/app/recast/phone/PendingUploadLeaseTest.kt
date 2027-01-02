package app.recast.phone

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PendingUploadLeaseTest {
    @Test
    fun secondPendingUploadCannotStartWhileTheFirstWorkerIsRunning() {
        val lease = PendingUploadLease()

        assertTrue(lease.reserve())
        lease.begin(1)

        assertFalse(lease.reserve())
        assertTrue(lease.isActive())
    }

    @Test
    fun leaseStaysHeldAfterTimeoutUntilTheWorkerEnds() {
        val lease = PendingUploadLease()
        assertTrue(lease.reserve())
        lease.begin(1)

        // The foreground-service timeout happens here. The transfer may still be finishing.
        assertTrue(lease.isActive())
        assertFalse(lease.reserve())

        lease.end(1)
        assertFalse(lease.isActive())
        assertTrue(lease.reserve())
    }

    @Test
    fun leaseIsHeldUntilEveryRunHasEnded() {
        val lease = PendingUploadLease()
        lease.begin(1)
        lease.begin(2)

        lease.end(1)

        assertTrue(lease.isActive())
        lease.end(2)
        assertFalse(lease.isActive())
    }

    @Test
    fun aFailedStartReturnsTheReservation() {
        val lease = PendingUploadLease()
        assertTrue(lease.reserve())

        lease.release() // startForegroundService threw

        assertFalse(lease.isActive())
        assertTrue(lease.reserve())
    }
}
