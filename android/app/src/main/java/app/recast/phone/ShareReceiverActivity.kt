package app.recast.phone

import android.Manifest
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.OpenableColumns
import android.webkit.MimeTypeMap
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import java.util.UUID
import java.io.IOException
import java.util.concurrent.Executors

class ShareReceiverActivity : AppCompatActivity() {
    private companion object {      // for files that wait in the app until it is connected
        const val MAX_SAVED = 50
        const val KEEP_FREE = 1L shl 30
        const val STATE_REQUEST_ID = "share_request_id"
        const val STATE_STARTED_UPLOAD = "share_started_upload"
        const val STATE_APPROVED = "share_approved"
        const val STATE_APPROVED_FOR_LATER = "share_approved_for_later"
        const val STATE_AWAITING_NOTIFICATION_PERMISSION = "share_awaiting_notification_permission"
        const val STATE_URIS = "share_uris"
        private const val MAX_COMPLETED_MESSAGES = 32
        private val saveLock = Any()
        private val saveIo = Executors.newSingleThreadExecutor()
        private val activeSaveIds = mutableSetOf<String>()
        private val activeSaveCallbacks = mutableMapOf<String, (String) -> Unit>()
        private val completedSaveMessages = LinkedHashMap<String, String>()
    }

    private lateinit var store: SecureStore
    private lateinit var statusText: TextView
    private var startedUpload = false
    private var approved = false
    private var approvedForLater = false
    private var awaitingNotificationPermission = false
    private var requestId = UUID.randomUUID().toString()
    private var pendingUris: List<Uri> = emptyList()

    private val notificationPermission = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) {
        awaitingNotificationPermission = false
        proceedWithUris(pendingUris)
    }

    private val uploadListener: (String, Boolean, String?) -> Unit = { completedRequestId, success, error ->
        runOnUiThread {
            if (completedRequestId != requestId || isFinishing || isDestroyed) return@runOnUiThread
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

        if (savedInstanceState != null) {
            requestId = savedInstanceState.getString(STATE_REQUEST_ID) ?: requestId
            startedUpload = savedInstanceState.getBoolean(STATE_STARTED_UPLOAD)
            approved = savedInstanceState.getBoolean(STATE_APPROVED)
            approvedForLater = savedInstanceState.getBoolean(STATE_APPROVED_FOR_LATER)
            awaitingNotificationPermission = savedInstanceState.getBoolean(STATE_AWAITING_NOTIFICATION_PERMISSION)
            @Suppress("DEPRECATION")
            val restoredUris = savedInstanceState.getParcelableArrayList<Uri>(STATE_URIS)
            pendingUris = restoredUris.orEmpty()
        } else {
            pendingUris = extractSharedUris(intent)
        }

        val uris = pendingUris
        if (uris.isEmpty()) {
            Toast.makeText(this, R.string.share_no_files, Toast.LENGTH_SHORT).show()
            finish()
            return
        }

        when {
            startedUpload -> {
                statusText.setText(R.string.share_sending_title)
                UploadService.addListener(requestId, uploadListener)
            }
            approvedForLater -> saveForLaterAndOpenConnect(uris)
            approved && !awaitingNotificationPermission -> proceedWithUris(uris)
            awaitingNotificationPermission -> statusText.setText(R.string.share_sending_title)
            else -> requestShareConfirmation(uris)
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putString(STATE_REQUEST_ID, requestId)
        outState.putBoolean(STATE_STARTED_UPLOAD, startedUpload)
        outState.putBoolean(STATE_APPROVED, approved)
        outState.putBoolean(STATE_APPROVED_FOR_LATER, approvedForLater)
        outState.putBoolean(STATE_AWAITING_NOTIFICATION_PERMISSION, awaitingNotificationPermission)
        outState.putParcelableArrayList(STATE_URIS, ArrayList(pendingUris))
    }

    override fun onDestroy() {
        synchronized(saveLock) { activeSaveCallbacks.remove(requestId) }
        UploadService.removeListener(requestId, uploadListener)
        super.onDestroy()
    }

    private fun requestShareConfirmation(uris: List<Uri>) {
        val connected = store.isConnected()
        val gate = ShareApprovalGate {
            approved = true
            if (!connected) {
                approvedForLater = true
                saveForLaterAndOpenConnect(uris)
            } else {
                approvedForLater = false
                pendingUris = uris
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU && !Notifications.hasNotificationPermission(this)) {
                    awaitingNotificationPermission = true
                    notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
                } else {
                    proceedWithUris(uris)
                }
            }
        }
        val message = if (connected) {
            resources.getQuantityString(R.plurals.share_confirm_connected, uris.size, uris.size)
        } else {
            resources.getQuantityString(R.plurals.share_confirm_pending, uris.size, uris.size)
        }
        val positiveLabel = if (connected) R.string.share_send else R.string.share_save_for_later

        val names = uris.map { uri -> Pinning.sanitizeFileName(queryDisplayName(contentResolver, uri), "shared file") }
        val dialogMessage = buildString {
            append(message)
            if (names.isNotEmpty()) append("\n\n").append(names.joinToString("\n") { "• $it" })
        }
        val dialog = AlertDialog.Builder(this)
            .setTitle(if (connected) R.string.share_confirm_title else R.string.share_save_title)
            .setMessage(dialogMessage)
            .setPositiveButton(positiveLabel) { _, _ -> gate.approve() }
            .setNegativeButton(android.R.string.cancel) { _, _ ->
                gate.cancel()
                finish()
            }
            .setOnCancelListener {
                gate.cancel()
                finish()
            }
            .create()
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).filterTouchesWhenObscured = true
        }
        dialog.show()
    }

    private fun proceedWithUris(uris: List<Uri>) {
        if (startedUpload) return
        startedUpload = true
        UploadService.addListener(requestId, uploadListener)
        try {
            UploadService.startForUris(this, uris, requestId)
        } catch (_: SecurityException) {    // the other app did not let Recast read the file
            startedUpload = false
            UploadService.removeListener(requestId, uploadListener)
            Toast.makeText(this, R.string.share_copy_failed, Toast.LENGTH_LONG).show()
            finish()
        } catch (_: IllegalStateException) {
            startedUpload = false
            UploadService.removeListener(requestId, uploadListener)
            Toast.makeText(this, R.string.err_unreachable, Toast.LENGTH_LONG).show()
            finish()
        }
    }

    private fun saveForLaterAndOpenConnect(uris: List<Uri>) {
        statusText.setText(R.string.share_saved_for_later)
        val finishUi: (String) -> Unit = { msg ->
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
                startActivity(Intent(this, ConnectActivity::class.java).apply {
                    flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
                })
                finish()
            }
        }
        val shouldStart = synchronized(saveLock) {
            completedSaveMessages.remove(requestId)?.let { msg ->
                finishUi(msg)
                return
            }
            activeSaveCallbacks[requestId] = finishUi
            activeSaveIds.add(requestId)
        }
        if (!shouldStart) return
        val appCtx = applicationContext
        val saveRequestId = requestId
        val appResolver = appCtx.contentResolver
        val appStore = SecureStore(appCtx)
        saveIo.execute {
            val dir = appStore.pendingShareDir()
            var copiedCount = 0
            val existingNames = appStore.getPendingSharedFiles().map { it.name }.toMutableSet()
            val requestPrefix = "share_${saveRequestId}_"
            val availableSlots = (MAX_SAVED - existingNames.count { !it.startsWith(requestPrefix) }).coerceAtLeast(0)
            uris.take(availableSlots).forEachIndexed { index, uri ->
                try {
                    val originalName = queryDisplayName(appResolver, uri) ?: "shared_${System.currentTimeMillis()}"
                    val sanitized = Pinning.sanitizeFileName(originalName, "shared_${System.currentTimeMillis()}")
                    // The computer takes the file type from the extension, so a name without one gets the type's.
                    val safeName = withMediaExtension(
                        sanitized,
                        safeProviderMimeType { appResolver.getType(uri) }
                    ) { MimeTypeMap.getSingleton().getExtensionFromMimeType(it) }
                    val savedName = "${requestPrefix}${index}_$safeName"
                    if (savedName in existingNames) {
                        copiedCount++
                        return@forEachIndexed
                    }
                    appResolver.openInputStream(uri)?.use { input ->
                        PendingShareFiles.copyAtomically(dir, savedName) { output ->
                            val buf = ByteArray(RecastHttpClient.BUFFER_SIZE)
                            while (true) {
                                val read = input.read(buf)
                                if (read <= 0) break
                                if (dir.usableSpace < KEEP_FREE) throw IOException("The phone is almost full")
                                output.write(buf, 0, read)
                            }
                        }
                    }?.let {
                        copiedCount++
                        existingNames.add(savedName)
                    }
                } catch (_: Exception) {
                    // Atomic copies remove temporary files on ordinary failures. A process-killed
                    // copy remains hidden and is reaped later by PendingShareFiles.
                }
            }
            val msg = when {
                copiedCount == 0 -> appCtx.getString(R.string.share_copy_failed)
                allSharedFilesCopied(copiedCount, uris.size) -> appCtx.getString(R.string.share_saved_for_later)
                else -> appCtx.getString(R.string.share_partially_saved_for_later, copiedCount, uris.size)
            }
            val callback = synchronized(saveLock) {
                activeSaveIds.remove(saveRequestId)
                val listener = activeSaveCallbacks.remove(saveRequestId)
                if (listener == null) {
                    while (completedSaveMessages.size >= MAX_COMPLETED_MESSAGES) {
                        val oldest = completedSaveMessages.keys.firstOrNull() ?: break
                        completedSaveMessages.remove(oldest)
                    }
                    completedSaveMessages[saveRequestId] = msg
                }
                listener
            }
            callback?.invoke(msg)
        }
    }

    private fun extractSharedUris(intent: Intent?): List<Uri> {
        if (intent == null) return emptyList()
        return ShareUriFilter.extractSharedUris(intent, "$packageName.fileprovider")
    }

    private fun queryDisplayName(resolver: android.content.ContentResolver, uri: Uri): String? {
        return try {
            resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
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

}
