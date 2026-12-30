package app.recast.phone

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
}
