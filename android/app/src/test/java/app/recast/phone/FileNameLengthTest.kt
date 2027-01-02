package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class FileNameLengthTest {
    @Test
    fun longVideoNameKeepsItsExtensionSoTheServerAcceptsIt() {
        val name = Pinning.sanitizeFileName("holiday-" + "a".repeat(130) + ".mp4")

        assertTrue(name.length <= 120)
        assertTrue("extension lost: $name", name.endsWith(".mp4"))
    }

    @Test
    fun nameWithoutExtensionIsCutToTheLimit() {
        assertEquals(120, Pinning.sanitizeFileName("x".repeat(300)).length)
    }

    @Test
    fun shortNameIsUnchanged() {
        assertEquals("clip.mp4", Pinning.sanitizeFileName("clip.mp4"))
    }
}
