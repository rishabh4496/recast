package app.recast.phone

internal object UploadTimeoutReport {
    fun send(
        message: String,
        notifyFailure: (String) -> Unit,
        emitDone: (Boolean, String) -> Unit
    ) {
        notifyFailure(message)
        emitDone(false, message)
    }
}
