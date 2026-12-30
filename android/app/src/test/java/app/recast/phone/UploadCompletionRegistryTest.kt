package app.recast.phone

import org.junit.Assert.assertEquals
import org.junit.Test
import java.util.UUID

class UploadCompletionRegistryTest {
    @Test
    fun completionIsDeliveredOnlyToItsRequestAndCanBeReplayedAfterRotation() {
        val firstId = UUID.randomUUID().toString()
        val secondId = UUID.randomUUID().toString()
        val received = mutableListOf<String>()
        val first: (String, Boolean, String?) -> Unit = { id, success, _ -> received.add("$id:$success") }

        UploadCompletionRegistry.addListener(firstId, first)
        UploadCompletionRegistry.complete(secondId, true, null)
        assertEquals(emptyList<String>(), received)

        UploadCompletionRegistry.addListener(secondId) { id, success, _ -> received.add("$id:$success") }
        assertEquals(listOf("$secondId:true"), received)

        UploadCompletionRegistry.complete(firstId, false, "failed")
        assertEquals(listOf("$secondId:true", "$firstId:false"), received)
    }
}
