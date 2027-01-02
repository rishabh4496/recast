package app.recast.phone

import android.app.Service
import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.Uri
import android.os.Build
import android.os.IBinder
import android.provider.OpenableColumns
import android.webkit.MimeTypeMap
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import java.io.FileInputStream
import java.io.IOException
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.UUID
import javax.net.ssl.SSLException

/**
 * Foreground service (`dataSync`) that streams shared images and videos straight to
 * `POST /api/targets` over the pinned HTTPS client without buffering whole files in memory.
 */
class UploadService : Service() {
    private val worker = Executors.newSingleThreadExecutor()
    private lateinit var store: SecureStore
    private val runGates = ConcurrentHashMap<Int, UploadRunGate>()
    private val requestIds = ConcurrentHashMap<Int, String>()
    private val pendingStartIds = ConcurrentHashMap.newKeySet<Int>()

    override fun onCreate() {
        super.onCreate()
        store = SecureStore(this)
        Notifications.ensureChannels(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val initial = NotificationCompat.Builder(this, Notifications.CHANNEL_UPLOADS)
            .setSmallIcon(R.drawable.ic_stat_recast)
            .setContentTitle(getString(R.string.share_sending_title))
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setProgress(0, 0, true)
            .build()

        startForeground(
            Notifications.ID_UPLOAD,
            initial,
            ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
        )

        val usePendingFiles = intent?.getBooleanExtra(EXTRA_PENDING_FILES, false) == true
        val uris = if (usePendingFiles) emptyList() else extractUris(intent)
        val requestId = intent?.getStringExtra(EXTRA_REQUEST_ID)?.takeIf { it.isNotBlank() }
            ?: UUID.randomUUID().toString()
        val gate = UploadRunGate()
        pendingStartIds.add(startId)
        if (usePendingFiles) pendingLease.begin(startId)
        runGates[startId] = gate
        requestIds[startId] = requestId

        worker.execute {
            runUpload(uris, usePendingFiles, startId, requestId, gate)
        }

        return START_NOT_STICKY
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        val message = getString(R.string.notif_upload_timeout_body)
        var notified = false
        for ((id, gate) in runGates.entries.toList()) {
            val requestId = requestIds.remove(id)
            runGates.remove(id)
            // Stop the transfer itself; otherwise it keeps sending while the user is told it failed.
            // Its worker releases the pending-files lease when it returns, not here.
            gate.cancel()
            if (gate.claimTerminal()) {
                UploadTimeoutReport.send(
                    message = message,
                    notifyFailure = { text ->
                        if (!notified) {
                            notified = true
                            notifyFailure(text)
                        }
                    },
                    emitDone = { success, error -> requestId?.let { emitDone(it, success, error) } }
                )
            }
        }
        pendingStartIds.clear()
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        // Not shutdownNow(): queued runs must still reach finishService, which releases their lease.
        // Every run was cancelled above, so the queued ones return at once without sending anything.
        worker.shutdown()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun runUpload(uris: List<Uri>, usePendingFiles: Boolean, startId: Int, requestId: String, gate: UploadRunGate) {
        runUploadTask(
            task = { runUploadAttempt(uris, usePendingFiles, requestId, gate) },
            onFailure = { e ->
                if (gate.claimTerminal()) {
                    val msg = when (e) {
                        is HttpStatusException -> if (e.statusCode == 401 || e.statusCode == 403) {
                            getString(R.string.err_auth_expired)
                        } else {
                            e.detail ?: getString(R.string.notif_upload_failed)
                        }
                        is SSLException -> getString(R.string.err_pin_mismatch)
                        is SecurityException, is SharedFileReadException -> getString(R.string.share_copy_failed)
                        else -> getString(R.string.err_unreachable)
                    }
                    notifyFailure(msg)
                    emitDone(requestId, false, msg)
                }
            },
            finish = {
                runGates.remove(startId, gate)
                requestIds.remove(startId)
                finishService(startId)
            }
        )
    }

    private fun runUploadAttempt(uris: List<Uri>, usePendingFiles: Boolean, requestId: String, gate: UploadRunGate) {
        // The service already timed this run out and reported it. Never start its transfer now.
        if (gate.isFinished()) return
        val config = store.loadConnection()
        if (config == null) {
            if (gate.claimTerminal()) {
                notifyFailure(getString(R.string.err_auth_expired))
                emitDone(requestId, false, getString(R.string.err_auth_expired))
            }
            return
        }

        if (usePendingFiles) {
            sendSavedFiles(config, requestId, gate)
            return
        }

        val parts: List<UploadPart> = uris.map { uri -> buildUriPart(uri) }
        if (parts.isEmpty()) {
            if (gate.claimTerminal()) emitDone(requestId, false, getString(R.string.share_no_files))
            return
        }

        val client = RecastHttpClient(config.origin, config.fingerprintHex, config.token)
        gate.attachCancel { client.cancelUpload() }
        client.uploadTargets(parts, isCancelled = gate::isCancelled) { index, count, fileName, sent, total ->
            if (gate.isFinished()) return@uploadTargets
            notifyUploadProgress(index + 1, count, fileName, sent, total)
        }

        if (gate.claimTerminal()) {
            notifySent(parts.size)
            emitDone(requestId, true, null)
        }
    }

    /**
     * Sends the files saved for later, one request each. A file the computer refuses is dropped from the
     * phone and named in the failure; it must not keep the other saved files from being sent.
     */
    private fun sendSavedFiles(config: ConnectionConfig, requestId: String, gate: UploadRunGate) {
        val files = store.getPendingSharedFiles()
        if (files.isEmpty()) {
            if (gate.claimTerminal()) emitDone(requestId, false, getString(R.string.share_no_files))
            return
        }

        val client = RecastHttpClient(config.origin, config.fingerprintHex, config.token)
        gate.attachCancel { client.cancelUpload() }
        val refusedNames = ArrayList<String>()
        var sentCount = 0
        PendingSendRun.run(
            items = files,
            accepts = { file -> SupportedMedia.accepts(PendingShareFiles.displayName(file.name)) },
            send = { index, file ->
                val part = UploadPart(
                    fileName = PendingShareFiles.displayName(file.name),
                    mimeType = guessMime(file.name, null),
                    sizeBytes = file.length(),
                    openStream = { FileInputStream(file) }
                )
                client.uploadTargets(listOf(part), isCancelled = gate::isCancelled) { _, _, fileName, sent, total ->
                    if (gate.isFinished()) return@uploadTargets
                    notifyUploadProgress(index + 1, files.size, fileName, sent, total)
                }
            },
            onSent = { file ->
                file.delete()
                sentCount++
            },
            onRefused = { file ->
                if (!PendingShareFiles.isOnlyCopy(file.name)) file.delete()
                refusedNames.add(PendingShareFiles.displayName(file.name))
            }
        )

        if (gate.claimTerminal()) {
            if (refusedNames.isNotEmpty()) {
                val message = getString(R.string.notif_saved_refused, refusedNames.joinToString(", "))
                notifyFailure(message)
                emitDone(requestId, false, message)
            } else {
                notifySent(sentCount)
                emitDone(requestId, true, null)
            }
        }
    }

    private fun notifyUploadProgress(position: Int, count: Int, fileName: String, sent: Long, total: Long) {
        val title = getString(R.string.notif_uploading, position, count)
        val builder = NotificationCompat.Builder(this, Notifications.CHANNEL_UPLOADS)
            .setSmallIcon(R.drawable.ic_stat_recast)
            .setContentTitle(title)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
        if (total > 0) {
            val pct = ((sent * 100L) / total).toInt().coerceIn(0, 100)
            builder.setContentText(getString(R.string.notif_uploading_file, fileName, pct))
            builder.setProgress(100, pct, false)
        } else {
            builder.setContentText(getString(R.string.notif_uploading_file_unknown, fileName))
            builder.setProgress(0, 0, true)
        }
        Notifications.notifyIfAllowed(this, Notifications.ID_UPLOAD, builder)
    }

    private fun notifySent(count: Int) {
        val doneTitle = if (count == 1) {
            getString(R.string.notif_upload_done_one)
        } else {
            getString(R.string.notif_upload_done_many, count)
        }
        val doneBuilder = NotificationCompat.Builder(this, Notifications.CHANNEL_UPLOADS)
            .setSmallIcon(R.drawable.ic_stat_recast)
            .setContentTitle(doneTitle)
            .setContentText(getString(R.string.notif_upload_done_tap))
            .setAutoCancel(true)
            .setContentIntent(Notifications.openMainIntent(this, openResults = false))
        Notifications.notifyIfAllowed(this, Notifications.ID_UPLOAD_DONE, doneBuilder)
    }

    private fun buildUriPart(uri: Uri): UploadPart {
        var name: String? = null
        var size = -1L
        try {
            contentResolver.query(
                uri,
                arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE),
                null,
                null,
                null
            )?.use { cursor ->
                if (cursor.moveToFirst()) {
                    val nameIdx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    if (nameIdx >= 0 && !cursor.isNull(nameIdx)) name = cursor.getString(nameIdx)
                    val sizeIdx = cursor.getColumnIndex(OpenableColumns.SIZE)
                    if (sizeIdx >= 0 && !cursor.isNull(sizeIdx)) size = cursor.getLong(sizeIdx)
                }
            }
        } catch (_: Exception) {
        }

        if (size < 0L) {
            try {
                contentResolver.openAssetFileDescriptor(uri, "r")?.use { afd ->
                    if (afd.length >= 0L) size = afd.length
                }
            } catch (_: Exception) {
            }
        }

        val mime = guessMime(name.orEmpty(), safeProviderMimeType { contentResolver.getType(uri) })
        val finalName = withMediaExtension(
            Pinning.sanitizeFileName(name, "recast_${System.currentTimeMillis()}"),
            mime
        ) { MimeTypeMap.getSingleton().getExtensionFromMimeType(it) }

        return UploadPart(
            fileName = finalName,
            mimeType = mime,
            sizeBytes = size,
            openStream = {
                contentResolver.openInputStream(uri)
                    ?: throw IOException("Could not open shared file")
            },
            fixedLength = false
        )
    }

    private fun guessMime(fileName: String, contentType: String?): String {
        if (!contentType.isNullOrBlank() && contentType != "application/octet-stream") {
            return contentType
        }
        val ext = fileName.substringAfterLast('.', "").lowercase(Locale.ROOT)
        if (ext.isNotEmpty()) {
            MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext)?.let { return it }
        }
        return "application/octet-stream"
    }

    private fun notifyFailure(message: String) {
        val builder = NotificationCompat.Builder(this, Notifications.CHANNEL_UPLOADS)
            .setSmallIcon(R.drawable.ic_stat_recast)
            .setContentTitle(getString(R.string.notif_upload_failed))
            .setContentText(message)
            .setStyle(NotificationCompat.BigTextStyle().bigText(message))
            .setAutoCancel(true)
            .setContentIntent(Notifications.openMainIntent(this, openResults = false))
        Notifications.notifyIfAllowed(this, Notifications.ID_UPLOAD_DONE, builder)
    }

    private fun finishService(startId: Int) {
        pendingStartIds.remove(startId)
        pendingLease.end(startId)
        if (pendingStartIds.isEmpty()) {
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf(startId)
        }
    }

    private fun extractUris(intent: Intent?): List<Uri> {
        if (intent == null) return emptyList()
        val list = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            intent.getParcelableArrayListExtra(EXTRA_URIS, Uri::class.java)
        } else {
            @Suppress("DEPRECATION")
            intent.getParcelableArrayListExtra(EXTRA_URIS)
        }
        return ShareUriFilter.filter(list.orEmpty(), "$packageName.fileprovider")
    }

    companion object {
        private const val EXTRA_URIS = "uris"
        private const val EXTRA_PENDING_FILES = "pending_files"
        private const val EXTRA_REQUEST_ID = "request_id"
        private val pendingLease = PendingUploadLease()

        fun isPendingFilesUploadActive(): Boolean = pendingLease.isActive()

        fun addListener(requestId: String, listener: (String, Boolean, String?) -> Unit) {
            UploadCompletionRegistry.addListener(requestId, listener)
        }

        fun removeListener(requestId: String, listener: (String, Boolean, String?) -> Unit) {
            UploadCompletionRegistry.removeListener(requestId, listener)
        }

        private fun emitDone(requestId: String, success: Boolean, error: String?) {
            UploadCompletionRegistry.complete(requestId, success, error)
        }

        fun startForUris(context: Context, uris: List<Uri>, requestId: String = UUID.randomUUID().toString()): String {
            val intent = Intent(context, UploadService::class.java).apply {
                putParcelableArrayListExtra(EXTRA_URIS, ArrayList(uris))
                putExtra(EXTRA_REQUEST_ID, requestId)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                if (uris.isNotEmpty()) {
                    val clip = ClipData.newRawUri("recast_upload", uris[0])
                    for (i in 1 until uris.size) {
                        clip.addItem(ClipData.Item(uris[i]))
                    }
                    clipData = clip
                }
            }
            ContextCompat.startForegroundService(context, intent)
            return requestId
        }

        fun startForPendingFiles(context: Context, requestId: String = UUID.randomUUID().toString()): String {
            if (!pendingLease.reserve()) return ""
            val intent = Intent(context, UploadService::class.java).apply {
                putExtra(EXTRA_PENDING_FILES, true)
                putExtra(EXTRA_REQUEST_ID, requestId)
            }
            try {
                ContextCompat.startForegroundService(context, intent)
            } catch (error: Exception) {
                pendingLease.release()
                throw error
            }
            return requestId
        }
    }
}
