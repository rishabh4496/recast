package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

class CaptureRecoveryTest {
    @get:Rule
    val folder = TemporaryFolder()

    @Test
    fun onlyCapturesInTheCameraFolderAreNamed() {
        val camera = folder.newFolder("camera")
        val photo = File(camera, "photo_1.jpg").apply { writeText("x") }
        folder.newFile("outside.jpg")

        val named = CaptureRecovery.capturesNamed(camera, listOf("photo_1.jpg", "holiday.jpg", "../outside.jpg", "..", ""))

        assertEquals(listOf(photo), named)
    }

    @Test
    fun placeholderForTheUnusedCameraOptionIsNotRecovered() {
        val sizes = mapOf(
            "/cache/camera/photo_1.jpg" to 2_400_000L,   // the photo the user took
            "/cache/camera/video_1.mp4" to 0L            // empty placeholder from the other option
        )

        val recovered = CaptureRecovery.capturesWithContent(sizes.keys.toList()) { sizes.getValue(it) }

        assertEquals(listOf("/cache/camera/photo_1.jpg"), recovered)
    }

    @Test
    fun missingCaptureFileIsNotRecovered() {
        val recovered = CaptureRecovery.capturesWithContent(listOf("/cache/camera/gone.mp4")) { -1L }

        assertEquals(emptyList<String>(), recovered)
    }
}
