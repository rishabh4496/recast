package app.recast.phone

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.IOException

class PendingShareFilesTest {
    @get:Rule
    val temporaryFolder = TemporaryFolder()

    @Test
    fun interruptedCopyIsNotUploadableAndCompletedCopyIsVisible() {
        val directory = temporaryFolder.newFolder("pending")
        val interrupted = directory.resolve(".recast-pending-interrupted.part")
        interrupted.writeBytes(byteArrayOf(1, 2, 3))
        assertTrue(PendingShareFiles.readyFiles(directory).isEmpty())

        val copied = PendingShareFiles.copyAtomically(directory, "clip.mp4") { output ->
            output.write(byteArrayOf(4, 5, 6))
        }

        assertEquals("clip.mp4", copied.name)
        assertArrayEquals(byteArrayOf(4, 5, 6), copied.readBytes())
        assertEquals(listOf(copied), PendingShareFiles.readyFiles(directory))
        assertTrue(interrupted.exists())
    }

    @Test
    fun failedCopyCleansItsTemporaryFileAndNeverPublishesPartialContent() {
        val directory = temporaryFolder.newFolder("pending")
        try {
            PendingShareFiles.copyAtomically(directory, "clip.mp4") { output ->
                output.write(byteArrayOf(1, 2, 3))
                throw IOException("simulated interrupted read")
            }
        } catch (_: IOException) {
            // Expected: a failed stream must not publish the partial file.
        }
        assertTrue(PendingShareFiles.readyFiles(directory).isEmpty())
        assertTrue(directory.listFiles().orEmpty().isEmpty())
    }

    @Test
    fun destinationCannotEscapePendingDirectory() {
        val directory = temporaryFolder.newFolder("pending")

        assertThrows(IOException::class.java) {
            PendingShareFiles.copyAtomically(directory, "../outside.bin") { output ->
                output.write(byteArrayOf(1))
            }
        }
        assertTrue(directory.listFiles().orEmpty().isEmpty())
        assertTrue(!temporaryFolder.root.resolve("outside.bin").exists())
    }
}
