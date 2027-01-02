package app.recast.phone

import java.io.IOException
import java.io.InputStream
import java.util.Locale

/** Provider metadata is advisory; a missing or revoked URI grant should not abort preparation. */
internal fun safeProviderMimeType(readType: () -> String?): String? = try {
    readType()
} catch (_: Exception) {
    null
}

private val ANY_EXTENSION = Regex("\\.[A-Za-z0-9]{1,12}$")

/**
 * The computer takes a photo or video by its file extension, and a name from the phone often has none.
 * Adds the extension that the file's MIME type names, and keeps a name that already has one.
 */
internal fun withMediaExtension(name: String, mimeType: String?, extensionFor: (String) -> String?): String {
    if (ANY_EXTENSION.containsMatchIn(name)) return name
    val extension = mimeType?.takeIf { it.isNotBlank() }?.let(extensionFor)?.takeIf { it.isNotBlank() }
        ?: return name
    return "$name.$extension"
}

internal fun allSharedFilesCopied(copiedCount: Int, requestedCount: Int): Boolean =
    requestedCount > 0 && copiedCount == requestedCount

internal class SharedFileReadException(cause: IOException) : IOException("Could not read shared file", cause)

internal fun readSharedFileChunk(input: InputStream, buffer: ByteArray): Int = try {
    input.read(buffer)
} catch (e: IOException) {
    throw SharedFileReadException(e)
}

/** The photo and video types the computer takes. Must match `IMAGES` and `VIDEOS` in server/media.py. */
internal object SupportedMedia {
    private val EXTENSIONS = setOf("png", "jpg", "jpeg", "webp", "mp4", "mkv", "mov", "webm", "avi", "gif")

    fun accepts(fileName: String): Boolean =
        fileName.substringAfterLast('.', "").lowercase(Locale.ROOT) in EXTENSIONS
}
