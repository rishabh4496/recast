package app.recast.phone

import java.io.File

/**
 * Camera apps leave an empty placeholder behind for the option the user did not use, so only a
 * capture with content is a real photo or video.
 */
internal object CaptureRecovery {
    fun capturesWithContent(paths: List<String>, lengthOf: (String) -> Long): List<String> =
        paths.filter { lengthOf(it) > 0L }

    /** The captures in [directory] that the page knows by these file names. Nothing outside it is named. */
    fun capturesNamed(directory: File, names: List<String>): List<File> =
        names.map { File(directory, it) }.filterIndexed { index, file -> file.name == names[index] && file.isFile }
}
