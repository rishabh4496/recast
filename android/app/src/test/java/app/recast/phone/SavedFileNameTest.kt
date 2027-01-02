package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SavedFileNameTest {
    @Test
    fun aCameraCaptureIsTheOnlyCopyAndASharedFileIsNot() {
        assertTrue(PendingShareFiles.isOnlyCopy("capture_1700000000000_IMG_1.jpg"))
        assertFalse(PendingShareFiles.isOnlyCopy("share_0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0_0_IMG_1.jpg"))
    }

    private val jpegOnly = { mime: String -> if (mime == "image/jpeg") "jpg" else null }

    @Test
    fun saveCopiesAreShownUnderThePhoneFileName() {
        assertEquals(
            "IMG_1234.jpg",
            PendingShareFiles.displayName("share_1b4e28ba-2fa1-41d2-883f-0016d3cca427_0_IMG_1234.jpg")
        )
    }

    @Test
    fun recoveredCameraCapturesAreShownUnderTheCameraFileName() {
        assertEquals("photo_1700000000.jpg", PendingShareFiles.displayName("capture_1712345678_photo_1700000000.jpg"))
    }

    @Test
    fun namesWithoutAnInternalPrefixAreKeptAsTheyAre() {
        assertEquals("holiday.mp4", PendingShareFiles.displayName("holiday.mp4"))
        assertEquals("share_notes.txt", PendingShareFiles.displayName("share_notes.txt"))
    }

    @Test
    fun missingExtensionGetsTheExtensionOfItsType() {
        assertEquals("IMG_0001.jpg", withMediaExtension("IMG_0001", "image/jpeg", jpegOnly))
        assertEquals("shared.jpg", withMediaExtension("shared", "image/jpeg", jpegOnly))
    }

    @Test
    fun nameThatAlreadyHasAnExtensionIsKept() {
        assertEquals("clip.mp4", withMediaExtension("clip.mp4", "image/jpeg", jpegOnly))
        assertEquals("photo.PNG", withMediaExtension("photo.PNG", "image/jpeg", jpegOnly))
    }

    @Test
    fun unknownTypeLeavesTheNameAlone() {
        assertEquals("IMG_0001", withMediaExtension("IMG_0001", null, jpegOnly))
        assertEquals("IMG_0001", withMediaExtension("IMG_0001", "", jpegOnly))
        assertEquals("IMG_0001", withMediaExtension("IMG_0001", "application/octet-stream", jpegOnly))
    }

    @Test
    fun onlyTypesTheComputerTakesAreSentAsPhotosOrVideos() {
        assertTrue(SupportedMedia.accepts("IMG_1234.JPG"))
        assertTrue(SupportedMedia.accepts("clip.mkv"))
        assertTrue(SupportedMedia.accepts("loop.gif"))
        assertFalse(SupportedMedia.accepts("IMG_1234.HEIC"))
        assertFalse(SupportedMedia.accepts("notes.pdf"))
        assertFalse(SupportedMedia.accepts("IMG_1234"))
        assertFalse(SupportedMedia.accepts("photo.jpg.txt"))
    }
}
