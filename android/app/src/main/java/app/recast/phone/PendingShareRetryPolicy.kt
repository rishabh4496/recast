package app.recast.phone

/** Decides whether the "Files waiting to send" prompt is offered when the app comes back to the screen. */
internal object PendingShareRetryPolicy {
    fun shouldOffer(
        pendingCount: Int,
        uploadActive: Boolean,
        dialogShowing: Boolean,
        declinedThisSession: Boolean
    ): Boolean = pendingCount > 0 && !uploadActive && !dialogShowing && !declinedThisSession
}
