package app.recast.phone

/** Runs a share side effect only after one explicit approval. */
internal class ShareApprovalGate(private val onApproved: () -> Unit) {
    private var resolved = false

    fun approve() {
        if (resolved) return
        resolved = true
        onApproved()
    }

    fun cancel() {
        resolved = true
    }
}
