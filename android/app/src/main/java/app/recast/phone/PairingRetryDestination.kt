package app.recast.phone

internal enum class PairingEntryPoint {
    QR_SCAN,
    MANUAL
}

internal enum class PairingRetryDestination {
    SCANNER,
    MANUAL_ENTRY
}

internal fun pairingRetryDestination(entryPoint: PairingEntryPoint): PairingRetryDestination =
    when (entryPoint) {
        PairingEntryPoint.QR_SCAN -> PairingRetryDestination.SCANNER
        PairingEntryPoint.MANUAL -> PairingRetryDestination.MANUAL_ENTRY
    }
