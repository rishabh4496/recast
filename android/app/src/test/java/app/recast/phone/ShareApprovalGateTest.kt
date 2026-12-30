package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Test

class ShareApprovalGateTest {
    @Test
    fun sharedContentIsNotProcessedUntilTheUserApproves() {
        var processed = 0
        val gate = ShareApprovalGate { processed++ }
        assertEquals(0, processed)
        gate.approve()
        assertEquals(1, processed)
        gate.approve()
        assertEquals(1, processed)
    }

    @Test
    fun cancellingApprovalNeverProcessesSharedContent() {
        var processed = 0
        val gate = ShareApprovalGate { processed++ }
        gate.cancel()
        gate.approve()
        assertEquals(0, processed)
    }
}
