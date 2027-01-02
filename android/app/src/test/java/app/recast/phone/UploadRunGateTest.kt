package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class UploadRunGateTest {
    @Test
    fun onlyFirstTerminalResultCanBePublished() {
        val gate = UploadRunGate()

        assertTrue(gate.claimTerminal())
        assertTrue(gate.isFinished())
        assertFalse(gate.claimTerminal())
    }

    @Test
    fun timeoutWinsWithoutAllowingLaterUploadSuccess() {
        val gate = UploadRunGate()

        assertTrue(gate.claimTerminal()) // foreground-service timeout
        assertFalse(gate.claimTerminal()) // upload returns after timeout
    }

    @Test
    fun timeoutCancelsTheInFlightAttemptExactlyOnce() {
        val gate = UploadRunGate()
        var cancels = 0
        gate.attachCancel { cancels++ }

        gate.cancel() // foreground-service timeout stops the transfer
        gate.cancel() // a second timeout report does nothing

        assertEquals(1, cancels)
        assertTrue(gate.isCancelled())
    }

    @Test
    fun cancelBeforeTheTransferStartsStillStopsIt() {
        val gate = UploadRunGate()
        gate.cancel()
        var cancels = 0

        gate.attachCancel { cancels++ } // the transfer was set up after the timeout

        assertEquals(1, cancels)
    }
}
