package app.recast.phone

import android.Manifest
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.OpenableColumns
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.util.concurrent.Executors

class ShareReceiverActivity : AppCompatActivity() {
    private companion object {      // for files that wait in the app until it is connected
        const val MAX_SAVED = 50
        const val KEEP_FREE = 1L shl 30
    }

    private lateinit var store: SecureStore
    private lateinit var statusText: TextView
    private val io = Executors.newSingleThreadExecutor()
    private var startedUpload = false
    private var pendingUris: List<Uri> = emptyList()

    private val notificationPermission = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) {
        proceedWithUris(pendingUris)
    }

    private val uploadListener: (success: Boolean, error: String?) -> Unit = { success, error ->
        runOnUiThread {
            if (isFinishing || isDestroyed) return@runOnUiThread
            if (success) {
                startActivity(Intent(this, MainActivity::class.java).apply {
                    // The app has a task of its own. In the one of the share, Android would take the
                    // next share of the same file for this one and only bring the app to the front.
                    flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
                    putExtra(MainActivity.EXTRA_SHARED, true)
                })
            } else {
                Toast.makeText(
                    this,
                    error ?: getString(R.string.notif_upload_failed),
                    Toast.LENGTH_LONG
                ).show()
            }
            finish()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_share_receiver)
        statusText = findViewById(R.id.shareStatusText)
        store = SecureStore(this)
        Notifications.ensureChannels(this)

        val uris = extractSharedUris(intent)
        if (uris.isEmpty()) {
            Toast.makeText(this, R.string.share_no_files, Toast.LENGTH_SHORT).show()
            finish()
            return
        }

        if (!store.isConnected()) {
            saveForLaterAndOpenConnect(uris)
            return
        }

        pendingUris = uris
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU && !Notifications.hasNotificationPermission(this)) {
            notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        } else {
            proceedWithUris(uris)
        }
    }

    override fun onDestroy() {
        UploadService.removeListener(uploadListener)
        io.shutdownNow()
        super.onDestroy()
    }

    private fun proceedWithUris(uris: List<Uri>) {
        if (startedUpload) return
        startedUpload = true
        UploadService.addListener(uploadListener)
        try {
            UploadService.startForUris(this, uris)
        } catch (_: SecurityException) {    // the other app did not let Recast read the file
            Toast.makeText(this, R.string.share_copy_failed, Toast.LENGTH_LONG).show()
            finish()
        }
    }

    private fun saveForLaterAndOpenConnect(uris: List<Uri>) {
        statusText.setText(R.string.share_saved_for_later)
        io.execute {
            val dir = store.pendingShareDir()
            var copiedCount = 0
            for (uri in uris.take(MAX_SAVED - (dir.list()?.size ?: 0).coerceAtMost(MAX_SAVED))) {
                var unfinished: File? = null
                try {
                    val originalName = queryDisplayName(uri) ?: "shared_${System.currentTimeMillis()}"
                    val safeName = Pinning.sanitizeFileName(originalName, "shared_${System.currentTimeMillis()}")
                    val dest = uniqueFile(dir, safeName)
                    unfinished = dest
                    contentResolver.openInputStream(uri)?.use { input ->
                        FileOutputStream(dest).use { output ->
                            val buf = ByteArray(RecastHttpClient.BUFFER_SIZE)
                            while (true) {
                                val read = input.read(buf)
                                if (read <= 0) break
                                if (dir.usableSpace < KEEP_FREE) throw IOException("The phone is almost full")
                                output.write(buf, 0, read)
                            }
                            output.flush()
                        }
                    } ?: continue
                    unfinished = null
                    copiedCount++
                } catch (_: Exception) {
                    unfinished?.delete()
                }
            }
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                val msg = if (copiedCount > 0) {
                    getString(R.string.share_saved_for_later)
                } else {
                    getString(R.string.share_copy_failed)
                }
                Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
                startActivity(Intent(this, ConnectActivity::class.java).apply {
                    flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
                })
                finish()
            }
        }
    }

    private fun extractSharedUris(intent: Intent?): List<Uri> {
        if (intent == null) return emptyList()
        val result = ArrayList<Uri>()
        when (intent.action) {
            Intent.ACTION_SEND -> {
                val uri = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
                } else {
                    @Suppress("DEPRECATION")
                    intent.getParcelableExtra(Intent.EXTRA_STREAM)
                }
                if (uri != null) result.add(uri)
            }
            Intent.ACTION_SEND_MULTIPLE -> {
                val list = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri::class.java)
                } else {
                    @Suppress("DEPRECATION")
                    intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM)
                }
                list?.forEach { if (it != null) result.add(it) }
            }
        }
        return result.filter { it.scheme == "content" }     // never a path, which could point into this app
    }

    private fun queryDisplayName(uri: Uri): String? {
        return try {
            contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
                if (cursor.moveToFirst()) {
                    val idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    if (idx >= 0) cursor.getString(idx) else null
                } else {
                    null
                }
            }
        } catch (_: Exception) {
            null
        }
    }

    private fun uniqueFile(dir: File, name: String): File {
        val candidate = File(dir, name)
        if (!candidate.exists()) return candidate
        val base = name.substringBeforeLast('.', name)
        val ext = name.substringAfterLast('.', "").let { if (it.isNotEmpty() && it != name) ".$it" else "" }
        var n = 2
        while (true) {
            val next = File(dir, "${base}_$n$ext")
            if (!next.exists()) return next
            n++
        }
    }
}
