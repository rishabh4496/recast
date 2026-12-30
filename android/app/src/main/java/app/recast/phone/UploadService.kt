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
import java.util.concurrent.CopyOnWriteArraySet
import java.util.concurrent.Executors
import javax.net.ssl.SSLException

/**
 * Foreground service (`dataSync`) that streams shared images and videos straight to
 * `POST /api/targets` over the pinned HTTPS client without buffering whole files in memory.
 */
class UploadService : Service() {
    private val worker = Executors.newSingleThreadExecutor()
    private lateinit var store: SecureStore
    private val runGates = ConcurrentHashMap<Int, UploadRunGate>()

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
        val gate = UploadRunGate()
        runGates[startId] = gate

        worker.execute {
            runUpload(uris, usePendingFiles, startId, gate)
        }

        return START_NOT_STICKY
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        val gate = runGates[startId]
        if (gate?.claimTerminal() == true) {
            val message = getString(R.string.notif_upload_timeout_body)
            UploadTimeoutReport.send(
                message = message,
                notifyFailure = ::notifyFailure,
                emitDone = { success, error -> emitDone(success, error) }
            )
        }
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf(startId)
    }

    override fun onDestroy() {
        worker.shutdownNow()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun runUpload(uris: List<Uri>, usePendingFiles: Boolean, startId: Int, gate: UploadRunGate) {
        runUploadTask(
            task = { runUploadAttempt(uris, usePendingFiles, gate) },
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
                    emitDone(false, msg)
                }
            },
            finish = {
                runGates.remove(startId, gate)
                finishService(startId)
            }
        )
    }

    private fun runUploadAttempt(uris: List<Uri>, usePendingFiles: Boolean, gate: UploadRunGate) {
        val config = store.loadConnection()
        if (config == null) {
            if (gate.claimTerminal()) {
                notifyFailure(getString(R.string.err_auth_expired))
                emitDone(false, getString(R.string.err_auth_expired))
            }
            return
        }

        val pendingFiles = if (usePendingFiles) store.getPendingSharedFiles() else emptyList()
        val parts: List<UploadPart> = if (usePendingFiles) {
            pendingFiles.map { file ->
                val mime = guessMime(file.name, null)
                UploadPart(
                    fileName = file.name,
                    mimeType = mime,
                    sizeBytes = file.length(),
                    openStream = { FileInputStream(file) }
                )
            }
        } else {
            uris.map { uri -> buildUriPart(uri) }
        }

        if (parts.isEmpty()) {
            if (gate.claimTerminal()) emitDone(false, getString(R.string.share_no_files))
            return
        }

        val client = RecastHttpClient(config.origin, config.fingerprintHex, config.token)
        client.uploadTargets(parts) { index, count, fileName, sent, total ->
            if (gate.isFinished()) return@uploadTargets
            val title = getString(R.string.notif_uploading, index + 1, count)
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

        if (gate.claimTerminal()) {
            if (usePendingFiles) {
                store.clearPendingSharedFiles()
            }

            val doneTitle = if (parts.size == 1) {
                getString(R.string.notif_upload_done_one)
            } else {
                getString(R.string.notif_upload_done_many, parts.size)
            }
            val doneBuilder = NotificationCompat.Builder(this, Notifications.CHANNEL_UPLOADS)
                .setSmallIcon(R.drawable.ic_stat_recast)
                .setContentTitle(doneTitle)
                .setContentText(getString(R.string.notif_upload_done_tap))
                .setAutoCancel(true)
                .setContentIntent(Notifications.openMainIntent(this, openResults = false))
            Notifications.notifyIfAllowed(this, Notifications.ID_UPLOAD_DONE, doneBuilder)
            emitDone(true, null)
        }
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
        val ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(mime)?.let { ".$it" }.orEmpty()
        val finalName = Pinning.sanitizeFileName(name, "recast_${System.currentTimeMillis()}$ext")

        return UploadPart(
            fileName = finalName,
            mimeType = mime,
            sizeBytes = size,
            openStream = {
                contentResolver.openInputStream(uri)
                    ?: throw IOException("Could not open shared file")
            }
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
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf(startId)
    }

    private fun extractUris(intent: Intent?): List<Uri> {
        if (intent == null) return emptyList()
        val list = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            intent.getParcelableArrayListExtra(EXTRA_URIS, Uri::class.java)
        } else {
            @Suppress("DEPRECATION")
            intent.getParcelableArrayListExtra(EXTRA_URIS)
        }
        return list.orEmpty()
    }

    companion object {
        private const val EXTRA_URIS = "uris"
        private const val EXTRA_PENDING_FILES = "pending_files"

        private val listeners = CopyOnWriteArraySet<(Boolean, String?) -> Unit>()

        fun addListener(listener: (Boolean, String?) -> Unit) {
            listeners.add(listener)
        }

        fun removeListener(listener: (Boolean, String?) -> Unit) {
            listeners.remove(listener)
        }

        private fun emitDone(success: Boolean, error: String?) {
            listeners.forEach { it(success, error) }
        }

        fun startForUris(context: Context, uris: List<Uri>) {
            val intent = Intent(context, UploadService::class.java).apply {
                putParcelableArrayListExtra(EXTRA_URIS, ArrayList(uris))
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
        }

        fun startForPendingFiles(context: Context) {
            val intent = Intent(context, UploadService::class.java).apply {
                putExtra(EXTRA_PENDING_FILES, true)
            }
            ContextCompat.startForegroundService(context, intent)
        }
    }
}
