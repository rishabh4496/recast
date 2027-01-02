package app.recast.phone

import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.OutputStream

/** Writes deferred shares so a process death never exposes a partial file to the upload service. */
internal object PendingShareFiles {
    private const val TEMP_PREFIX = ".recast-pending-"
    private const val TEMP_SUFFIX = ".part"
    private const val STALE_TEMP_AGE_MS = 24 * 60 * 60 * 1000L

    // Names given to saved files: share_<request id>_<index>_ for shares, capture_<time>_ for recovered camera captures.
    private val SAVED_PREFIX = Regex(
        "^(?:share_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}_\\d+|capture_\\d+)_"
    )

    /**
     * A shared file is a copy of one the phone still has. A recovered camera capture is not: it is the
     * only copy, so it stays saved when the computer will not take it.
     */
    fun isOnlyCopy(savedName: String): Boolean = savedName.startsWith("capture_")

    /** The name the photo or video had on the phone, without the prefix that keeps saved copies apart. */
    fun displayName(savedName: String): String {
        val stripped = savedName.replaceFirst(SAVED_PREFIX, "")
        return stripped.ifEmpty { savedName }
    }

    fun copyAtomically(directory: File, fileName: String, copy: (OutputStream) -> Unit): File {
        if (!directory.exists() && !directory.mkdirs()) {
            throw IOException("Could not create pending share directory")
        }
        val canonicalDir = directory.canonicalFile
        if (File(directory, fileName).canonicalFile.parentFile != canonicalDir) {
            throw IOException("Shared file destination is outside the pending directory")
        }
        val temporary = File.createTempFile(TEMP_PREFIX, TEMP_SUFFIX, directory)
        try {
            FileOutputStream(temporary).use { output ->
                copy(output)
                output.flush()
                output.fd.sync()
            }
            val destination = uniqueFile(directory, fileName)
            if (destination.canonicalFile.parentFile != canonicalDir) {
                throw IOException("Shared file destination is outside the pending directory")
            }
            if (!temporary.renameTo(destination)) throw IOException("Could not save shared file")
            return destination
        } catch (error: Exception) {
            temporary.delete()
            throw error
        }
    }

    fun readyFiles(directory: File): List<File> {
        if (!directory.exists()) return emptyList()
        val now = System.currentTimeMillis()
        val files = directory.listFiles().orEmpty()
        files.filter { it.isFile && it.name.startsWith(TEMP_PREFIX) && now - it.lastModified() > STALE_TEMP_AGE_MS }
            .forEach { it.delete() }
        return files.filter { it.isFile && !it.name.startsWith(TEMP_PREFIX) }.sortedBy { it.name }
    }

    private fun uniqueFile(directory: File, name: String): File {
        val candidate = File(directory, name)
        if (!candidate.exists()) return candidate
        val base = name.substringBeforeLast('.', name)
        val extension = name.substringAfterLast('.', "").let { if (it.isNotEmpty() && it != name) ".$it" else "" }
        var number = 2
        while (true) {
            val next = File(directory, "${base}_$number$extension")
            if (!next.exists()) return next
            number++
        }
    }
}
