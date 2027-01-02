package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test
import java.io.IOException

class PendingSendRunTest {
    @Test
    fun everyFileIsSentInOrderWhenTheComputerTakesAll() {
        val sent = ArrayList<String>()
        val refused = ArrayList<String>()

        PendingSendRun.run(
            items = listOf("a.jpg", "b.mp4", "c.png"),
            accepts = { true },
            send = { _, _ -> },
            onSent = { sent.add(it) },
            onRefused = { refused.add(it) }
        )

        assertEquals(listOf("a.jpg", "b.mp4", "c.png"), sent)
        assertEquals(emptyList<String>(), refused)
    }

    @Test
    fun aFileTheComputerRefusesDoesNotHoldBackTheFilesAfterIt() {
        val sent = ArrayList<String>()
        val refused = ArrayList<String>()

        PendingSendRun.run(
            items = listOf("a.jpg", "IMG_0002.heic", "c.jpg"),
            accepts = { true },
            send = { _, name ->
                if (name.endsWith(".heic")) throw HttpStatusException(400, "$name: this file type is not supported")
            },
            onSent = { sent.add(it) },
            onRefused = { refused.add(it) }
        )

        assertEquals(listOf("a.jpg", "c.jpg"), sent)
        assertEquals(listOf("IMG_0002.heic"), refused)
    }

    @Test
    fun aFileThatIsNotSupportedIsRefusedWithoutBeingSent() {
        val sent = ArrayList<String>()
        val refused = ArrayList<String>()
        val attempted = ArrayList<String>()

        PendingSendRun.run(
            items = listOf("IMG_0002.heic", "a.jpg"),
            accepts = { SupportedMedia.accepts(it) },
            send = { _, name ->
                attempted.add(name)
                sent.add(name)
            },
            onSent = {},
            onRefused = { refused.add(it) }
        )

        assertEquals(listOf("a.jpg"), attempted)
        assertEquals(listOf("a.jpg"), sent)
        assertEquals(listOf("IMG_0002.heic"), refused)
    }

    @Test
    fun otherFailuresStopTheRunAndLeaveTheRestUnsent() {
        val sent = ArrayList<String>()
        val attempted = ArrayList<String>()

        val error = assertThrows(IOException::class.java) {
            PendingSendRun.run(
                items = listOf("a.jpg", "b.jpg", "c.jpg"),
                accepts = { true },
                send = { _, name ->
                    attempted.add(name)
                    if (name == "b.jpg") throw IOException("connection reset")
                },
                onSent = { sent.add(it) },
                onRefused = { throw AssertionError("not refused: $it") }
            )
        }

        assertEquals("connection reset", error.message)
        assertEquals(listOf("a.jpg"), sent)
        assertEquals(listOf("a.jpg", "b.jpg"), attempted)
    }

    @Test
    fun serverErrorOtherThanRefusalStopsTheRun() {
        val attempted = ArrayList<String>()

        assertThrows(HttpStatusException::class.java) {
            PendingSendRun.run(
                items = listOf("a.jpg", "b.jpg"),
                accepts = { true },
                send = { _, name ->
                    attempted.add(name)
                    throw HttpStatusException(507, "There is not enough free space")
                },
                onSent = { throw AssertionError("nothing was sent") },
                onRefused = { throw AssertionError("nothing was refused") }
            )
        }

        assertEquals(listOf("a.jpg"), attempted)
    }

    @Test
    fun aFileOverTheLimitDoesNotHoldBackTheOthers() {
        val sent = ArrayList<String>()
        val refused = ArrayList<String>()

        PendingSendRun.run(
            items = listOf("long.mp4", "b.jpg"),
            accepts = { true },
            send = { _, name -> if (name == "long.mp4") throw HttpStatusException(413, "This upload is too large") },
            onSent = { sent.add(it) },
            onRefused = { refused.add(it) }
        )

        assertEquals(listOf("b.jpg"), sent)
        assertEquals(listOf("long.mp4"), refused)
    }

    @Test
    fun sendReceivesThePositionOfEachFile() {
        val positions = ArrayList<Int>()

        PendingSendRun.run(
            items = listOf("a", "b", "c"),
            accepts = { true },
            send = { index, _ -> positions.add(index) },
            onSent = {},
            onRefused = {}
        )

        assertEquals(listOf(0, 1, 2), positions)
    }
}
