package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Test

class UploadReadTimeoutTest {
    @Test
    fun targetUploadAllowsTenMinutesForServerConversion() {
        assertEquals(600_000, RecastHttpClient.UPLOAD_READ_TIMEOUT_MS)
    }
}
