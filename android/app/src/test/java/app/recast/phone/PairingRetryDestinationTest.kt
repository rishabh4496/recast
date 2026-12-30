package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Test

class PairingRetryDestinationTest {
    @Test
    fun failedManualPairingReturnsToManualEntry() {
        assertEquals(
            PairingRetryDestination.MANUAL_ENTRY,
            pairingRetryDestination(PairingEntryPoint.MANUAL)
        )
    }

    @Test
    fun failedQrPairingReturnsToScanner() {
        assertEquals(
            PairingRetryDestination.SCANNER,
            pairingRetryDestination(PairingEntryPoint.QR_SCAN)
        )
    }
}
