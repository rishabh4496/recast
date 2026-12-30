package app.recast.phone

/** Runs one upload attempt and keeps service cleanup on every exit path. */
internal fun runUploadTask(
    task: () -> Unit,
    onFailure: (Exception) -> Unit,
    finish: () -> Unit
) {
    try {
        task()
    } catch (exception: Exception) {
        onFailure(exception)
    } finally {
        finish()
    }
}
