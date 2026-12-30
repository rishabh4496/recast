package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.assertThrows
import org.junit.Test
import java.io.IOException
import java.io.InputStream

class MediaImportTest {
    @Test
    fun providerMimeLookupFailureReturnsUnknownType() {
        assertNull(safeProviderMimeType { throw SecurityException("URI grant was revoked") })
    }

    @Test
    fun providerMimeLookupReturnsAvailableType() {
        assertEquals("video/mp4", safeProviderMimeType { "video/mp4" })
    }

    @Test
    fun partialPendingShareCopyIsNotReportedAsComplete() {
        assertFalse(allSharedFilesCopied(1, 2))
        assertTrue(allSharedFilesCopied(2, 2))
        assertFalse(allSharedFilesCopied(0, 0))
    }

    @Test
    fun providerReadFailureIsDistinguishedFromNetworkWriteFailure() {
        val input = object : InputStream() {
            override fun read(): Int = throw IOException("provider read failed")
            override fun read(buffer: ByteArray, offset: Int, length: Int): Int =
                throw IOException("provider read failed")
        }
        val error = assertThrows(SharedFileReadException::class.java) {
            readSharedFileChunk(input, ByteArray(8))
        }
        assertEquals("provider read failed", error.cause?.message)
    }
}
