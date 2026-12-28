package app.recast.phone

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat

object Notifications {
    const val CHANNEL_DOWNLOADS = "recast_downloads"
    const val CHANNEL_UPLOADS = "recast_uploads"
    const val CHANNEL_JOBS = "recast_jobs"

    const val ID_JOB_MONITOR = 1001
    const val ID_JOB_DONE = 1002
    const val ID_UPLOAD = 2001
    const val ID_UPLOAD_DONE = 2002
    private var nextDownloadId = 3000

    @Synchronized
    fun allocDownloadId(): Int = nextDownloadId++

    fun ensureChannels(context: Context) {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

        val downloads = NotificationChannel(
            CHANNEL_DOWNLOADS,
            context.getString(R.string.channel_downloads),
            NotificationManager.IMPORTANCE_LOW
        ).apply {
            description = context.getString(R.string.channel_downloads_desc)
            setShowBadge(false)
        }

        val uploads = NotificationChannel(
            CHANNEL_UPLOADS,
            context.getString(R.string.channel_uploads),
            NotificationManager.IMPORTANCE_LOW
        ).apply {
            description = context.getString(R.string.channel_uploads_desc)
            setShowBadge(false)
        }

        val jobs = NotificationChannel(
            CHANNEL_JOBS,
            context.getString(R.string.channel_jobs),
            NotificationManager.IMPORTANCE_DEFAULT
        ).apply {
            description = context.getString(R.string.channel_jobs_desc)
        }

        manager.createNotificationChannels(listOf(downloads, uploads, jobs))
    }

    fun hasNotificationPermission(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return true
        return ContextCompat.checkSelfPermission(
            context,
            Manifest.permission.POST_NOTIFICATIONS
        ) == PackageManager.PERMISSION_GRANTED
    }

    fun notifyIfAllowed(context: Context, id: Int, builder: NotificationCompat.Builder) {
        if (!hasNotificationPermission(context)) return
        try {
            NotificationManagerCompat.from(context).notify(id, builder.build())
        } catch (_: SecurityException) {
        }
    }

    fun openMainIntent(context: Context, openResults: Boolean = false): PendingIntent {
        val intent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            if (openResults) {
                putExtra(MainActivity.EXTRA_OPEN_RESULTS, true)
            }
        }
        val reqCode = if (openResults) 202 else 201
        return PendingIntent.getActivity(
            context,
            reqCode,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
    }
}
