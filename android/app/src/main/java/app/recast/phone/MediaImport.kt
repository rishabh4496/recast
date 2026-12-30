package app.recast.phone

import java.io.IOException
import java.io.InputStream

/** Provider metadata is advisory; a missing or revoked URI grant should not abort preparation. */
internal fun safeProviderMimeType(readType: () -> String?): String? = try {
    readType()
} catch (_: Exception) {
    null
}

internal fun allSharedFilesCopied(copiedCount: Int, requestedCount: Int): Boolean =
    requestedCount > 0 && copiedCount == requestedCount

internal class SharedFileReadException(cause: IOException) : IOException("Could not read shared file", cause)

internal fun readSharedFileChunk(input: InputStream, buffer: ByteArray): Int = try {
    input.read(buffer)
} catch (e: IOException) {
    throw SharedFileReadException(e)
}
