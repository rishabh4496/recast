package app.recast.phone

/**
 * Camera apps leave an empty placeholder behind for the option the user did not use, so only a
 * capture with content is a real photo or video.
 */
internal object CaptureRecovery {
    fun capturesWithContent(paths: List<String>, lengthOf: (String) -> Long): List<String> =
        paths.filter { lengthOf(it) > 0L }
}
