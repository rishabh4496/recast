package app.recast.phone

import android.content.ComponentName
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.webkit.JavascriptInterface
import android.webkit.MimeTypeMap
import android.webkit.WebView
import android.widget.Toast
import androidx.core.app.NotificationCompat
import androidx.core.content.FileProvider
import org.json.JSONArray
import org.json.JSONException
import java.io.File
import java.io.FileOutputStream
import java.util.Locale
import java.util.UUID
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.RejectedExecutionException
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit

/**
 * Exposed as `window.RecastApp` inside the WebView.
 * Every call verifies the current page URL and any target URL belong to the paired computer's origin.
 */
class RecastJsBridge(
    private val context: Context,
    private val webView: WebView,
    private val configProvider: () -> ConnectionConfig?,
    private val onWorkingChanged: (Int) -> Unit,
    private val onDisconnected: () -> Unit,
    private val onPageTheme: (Boolean) -> Unit,
    private val onNeedNotificationPermission: () -> Unit,
    private val onManageUpdates: () -> Unit,
    private val onKeepCaptures: (List<String>) -> Unit
) {
    private val appContext = context.applicationContext
    private val mainHandler = Handler(Looper.getMainLooper())
    private val io = ThreadPoolExecutor(2, 2, 0L, TimeUnit.MILLISECONDS, ArrayBlockingQueue(16))

    @JavascriptInterface
    fun save(url: String?, name: String?) {
        runIfPageTrusted { config ->
            val resolved = Pinning.resolveSameOriginUrl(url, config.origin)
            if (resolved == null) {
                Toast.makeText(appContext, R.string.url_blocked, Toast.LENGTH_SHORT).show()
                return@runIfPageTrusted
            }
            onNeedNotificationPermission()
            val safeName = Pinning.sanitizeFileName(name, guessFileNameFromUrl(resolved))
            startSave(config, resolved, safeName)
        }
    }

    @JavascriptInterface
    fun share(url: String?, name: String?) {
        runIfPageTrusted { config ->
            val resolved = Pinning.resolveSameOriginUrl(url, config.origin)
            if (resolved == null) {
                Toast.makeText(appContext, R.string.url_blocked, Toast.LENGTH_SHORT).show()
                return@runIfPageTrusted
            }
            val safeName = Pinning.sanitizeFileName(name, guessFileNameFromUrl(resolved))
            startShare(config, resolved, safeName)
        }
    }

    /**
     * The computer has these files now. A camera capture among them is a copy in the app's cache that nothing
     * on the phone can open again, so it is removed.
     */
    @JavascriptInterface
    fun uploaded(names: String?) {
        runIfPageTrusted { capturesIn(names).forEach { it.delete() } }
    }

    /** These files did not reach the computer. A camera capture among them is kept to be sent again. */
    @JavascriptInterface
    fun notUploaded(names: String?) {
        runIfPageTrusted {
            val captures = capturesIn(names)
            if (captures.isNotEmpty()) onKeepCaptures(captures.map { it.path })
        }
    }

    private fun capturesIn(names: String?): List<File> {
        val list = try {
            val array = JSONArray(names ?: return emptyList())
            List(array.length()) { array.getString(it) }
        } catch (_: JSONException) {
            return emptyList()
        }
        return CaptureRecovery.capturesNamed(File(appContext.cacheDir, "camera"), list)
    }

    @JavascriptInterface
    fun working(count: Int) {
        runIfPageTrusted {
            onWorkingChanged(count)
        }
    }

    /** The page has its own themes, so the clock and battery icons follow it and not the phone. */
    @JavascriptInterface
    fun theme(dark: Boolean) {
        runIfPageTrusted {
            onPageTheme(dark)
        }
    }

    @JavascriptInterface
    fun disconnected() {
        runIfPageTrusted {
            onDisconnected()
        }
    }

    /** Opens native update settings; the GitHub token never crosses into the WebView. */
    @JavascriptInterface
    fun manageUpdates() {
        runIfPageTrusted {
            onManageUpdates()
        }
    }

    /** Also used by the WebView DownloadListener for ordinary downloads from our origin. */
    fun saveFromDownloadListener(url: String?, suggestedName: String?) {
        val config = configProvider() ?: return
        val resolved = Pinning.resolveSameOriginUrl(url, config.origin) ?: return
        onNeedNotificationPermission()
        val safeName = Pinning.sanitizeFileName(suggestedName, guessFileNameFromUrl(resolved))
        startSave(config, resolved, safeName)
    }

    fun shutdown() {
        io.shutdownNow()
    }

    internal fun isCurrentPageTrusted(): Boolean = trustedConfigForCurrentPage() != null

    private fun runIfPageTrusted(action: (ConnectionConfig) -> Unit) {
        mainHandler.post {
            val config = trustedConfigForCurrentPage() ?: return@post
            action(config)
        }
    }

    private fun trustedConfigForCurrentPage(): ConnectionConfig? {
        val config = configProvider() ?: return null
        val currentUrl = webView.url ?: return null
        return config.takeIf { Pinning.isSameOrigin(currentUrl, it.origin) }
    }

    private fun startSave(config: ConnectionConfig, url: String, fileName: String) {
        Notifications.ensureChannels(appContext)
        val notifId = Notifications.allocDownloadId()
        val builder = NotificationCompat.Builder(appContext, Notifications.CHANNEL_DOWNLOADS)
            .setSmallIcon(R.drawable.ic_stat_recast)
            .setContentTitle(appContext.getString(R.string.notif_saving, fileName))
            // Not ongoing: this app does not run a foreground service for a save, so if the process is
            // killed mid-save nothing can ever clear an ongoing notice, and on Android 10-13 the user cannot swipe it away.
            .setOngoing(false)
            .setOnlyAlertOnce(true)
            .setProgress(0, 0, true)
        Notifications.notifyIfAllowed(appContext, notifId, builder)

        executeIo(
            onRejected = {
                val failed = NotificationCompat.Builder(appContext, Notifications.CHANNEL_DOWNLOADS)
                    .setSmallIcon(R.drawable.ic_stat_recast)
                    .setContentTitle(appContext.getString(R.string.notif_save_failed, fileName))
                    .setContentText(appContext.getString(R.string.notif_save_failed_body))
                    .setAutoCancel(true)
                Notifications.notifyIfAllowed(appContext, notifId, failed)
            }
        ) {
            val resolver = appContext.contentResolver
            var insertedUri: android.net.Uri? = null
            var published = false
            try {
                val client = RecastHttpClient(config.origin, config.fingerprintHex, config.token)
                val download = client.openDownload(url)
                try {
                    val mime = resolveMimeType(download.mimeType, fileName)
                    val (collection, relativePath) = mediaTargetFor(mime)
                    val values = ContentValues().apply {
                        put(MediaStore.MediaColumns.DISPLAY_NAME, fileName)
                        put(MediaStore.MediaColumns.MIME_TYPE, mime)
                        put(MediaStore.MediaColumns.RELATIVE_PATH, relativePath)
                        put(MediaStore.MediaColumns.IS_PENDING, 1)
                    }
                    insertedUri = resolver.insert(collection, values)
                        ?: throw IllegalStateException("Could not create MediaStore entry")

                    resolver.openOutputStream(insertedUri)?.use { out ->
                        RecastHttpClient.copyStreamWithProgress(
                            download.inputStream,
                            out,
                            download.totalBytes
                        ) { copied, total ->
                            if (total > 0) {
                                val pct = ((copied * 100L) / total).toInt().coerceIn(0, 100)
                                builder.setProgress(100, pct, false)
                            } else {
                                builder.setProgress(0, 0, true)
                            }
                            Notifications.notifyIfAllowed(appContext, notifId, builder)
                        }
                    } ?: throw IllegalStateException("Could not open MediaStore stream")

                    val doneValues = ContentValues().apply {
                        put(MediaStore.MediaColumns.IS_PENDING, 0)
                    }
                    if (resolver.update(insertedUri, doneValues, null, null) <= 0) {
                        throw IllegalStateException("Could not finish MediaStore entry")
                    }
                    published = true

                    val viewIntent = Intent(Intent.ACTION_VIEW).apply {
                        setDataAndType(insertedUri, mime)
                        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    }
                    val contentIntent = android.app.PendingIntent.getActivity(
                        appContext,
                        notifId,
                        viewIntent,
                        android.app.PendingIntent.FLAG_UPDATE_CURRENT or android.app.PendingIntent.FLAG_IMMUTABLE
                    )
                    val doneBuilder = NotificationCompat.Builder(appContext, Notifications.CHANNEL_DOWNLOADS)
                        .setSmallIcon(R.drawable.ic_stat_recast)
                        .setContentTitle(appContext.getString(R.string.notif_saved, fileName))
                        .setAutoCancel(true)
                        .setOngoing(false)
                        .setContentIntent(contentIntent)
                    Notifications.notifyIfAllowed(appContext, notifId, doneBuilder)
                } finally {
                    download.close()
                }
            } catch (_: Exception) {
                val failBuilder = NotificationCompat.Builder(appContext, Notifications.CHANNEL_DOWNLOADS)
                    .setSmallIcon(R.drawable.ic_stat_recast)
                    .setContentTitle(appContext.getString(R.string.notif_save_failed, fileName))
                    .setContentText(appContext.getString(R.string.notif_save_failed_body))
                    .setAutoCancel(true)
                    .setOngoing(false)
                Notifications.notifyIfAllowed(appContext, notifId, failBuilder)
            } finally {
                if (!published) insertedUri?.let {
                    try {
                        resolver.delete(it, null, null)
                    } catch (_: Exception) {
                    }
                }
            }
        }
    }

    private fun startShare(config: ConnectionConfig, url: String, fileName: String) {
        Toast.makeText(appContext, R.string.share_preparing, Toast.LENGTH_SHORT).show()
        executeIo(onRejected = { Toast.makeText(appContext, R.string.share_failed, Toast.LENGTH_SHORT).show() }) {
            val sharedDir = File(appContext.cacheDir, "shared").apply { mkdirs() }
            cleanupOldSharedFiles(sharedDir)
            val shareDir = File(sharedDir, UUID.randomUUID().toString())
            val targetFile = File(shareDir, fileName)
            try {
                if (!shareDir.mkdirs()) throw IllegalStateException("Could not create share directory")
                val client = RecastHttpClient(config.origin, config.fingerprintHex, config.token)
                val download = client.openDownload(url)
                val mime: String
                try {
                    mime = resolveMimeType(download.mimeType, fileName)
                    if (download.totalBytes > 0L && sharedDir.usableSpace < download.totalBytes + 32L * 1024L * 1024L) {
                        throw IllegalStateException("Not enough free storage to share this file")
                    }
                    FileOutputStream(targetFile).use { out ->
                        RecastHttpClient.copyStreamWithProgress(download.inputStream, out, download.totalBytes) { _, _ -> }
                    }
                } finally {
                    download.close()
                }

                val authority = "${appContext.packageName}.fileprovider"
                val contentUri = FileProvider.getUriForFile(appContext, authority, targetFile)
                mainHandler.post {
                    val shareIntent = Intent(Intent.ACTION_SEND).apply {
                        type = mime
                        putExtra(Intent.EXTRA_STREAM, contentUri)
                        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    }
                    val target = (context as? android.app.Activity)?.takeUnless { it.isFinishing || it.isDestroyed } ?: appContext
                    val chooser = Intent.createChooser(shareIntent, appContext.getString(R.string.share_chooser_title)).apply {
                        // Recast itself would take its own file back, so it is not offered as a target.
                        putExtra(Intent.EXTRA_EXCLUDE_COMPONENTS, arrayOf(ComponentName(appContext, ShareReceiverActivity::class.java)))
                        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                        if (target === appContext) addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    }
                    try {
                        target.startActivity(chooser)
                    } catch (_: Exception) {
                        shareDir.deleteRecursively()
                        Toast.makeText(appContext, R.string.share_failed, Toast.LENGTH_SHORT).show()
                    }
                }
            } catch (_: Exception) {
                shareDir.deleteRecursively()
                mainHandler.post {
                    Toast.makeText(appContext, R.string.share_failed, Toast.LENGTH_SHORT).show()
                }
            }
        }
    }

    private fun mediaTargetFor(mime: String): Pair<android.net.Uri, String> = when {
        mime.startsWith("video/") -> MediaStore.Video.Media.EXTERNAL_CONTENT_URI to "${Environment.DIRECTORY_MOVIES}/Recast"
        mime.startsWith("image/") -> MediaStore.Images.Media.EXTERNAL_CONTENT_URI to "${Environment.DIRECTORY_PICTURES}/Recast"
        else -> MediaStore.Downloads.EXTERNAL_CONTENT_URI to "${Environment.DIRECTORY_DOWNLOADS}/Recast"
    }

    private fun resolveMimeType(serverMime: String, fileName: String): String {
        if (serverMime.isNotBlank() && serverMime != "application/octet-stream") return serverMime
        val ext = fileName.substringAfterLast('.', "").lowercase(Locale.ROOT)
        if (ext.isNotEmpty()) {
            MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext)?.let { return it }
        }
        return when (ext) {
            "mp4" -> "video/mp4"
            "webm" -> "video/webm"
            "mkv" -> "video/x-matroska"
            "mov" -> "video/quicktime"
            "png" -> "image/png"
            "jpg", "jpeg" -> "image/jpeg"
            "webp" -> "image/webp"
            "gif" -> "image/gif"
            else -> "application/octet-stream"
        }
    }

    private fun guessFileNameFromUrl(url: String): String {
        val raw = url.substringBefore('?').substringBefore('#').substringAfterLast('/')
        return Pinning.sanitizeFileName(raw, "recast-file")
    }

    private fun cleanupOldSharedFiles(dir: File) {
        val cutoff = System.currentTimeMillis() - 6 * 60 * 60 * 1000L
        dir.listFiles()?.forEach { file ->
            if (file.lastModified() < cutoff) {
                if (file.isDirectory) file.deleteRecursively() else file.delete()
            }
        }
    }

    private fun executeIo(onRejected: () -> Unit, task: () -> Unit) {
        try {
            io.execute(task)
        } catch (_: RejectedExecutionException) {
            onRejected()
        }
    }
}
