package app.recast.phone

import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Polls `/api/jobs` every 10 seconds while swaps are queued or running on the computer.
 * Shows live progress, notifies when finished (opening Results), respects the Android 15+
 * `dataSync` foreground service time limit, and stops automatically once idle.
 */
class JobMonitorService : Service() {
    private val mainHandler = Handler(Looper.getMainLooper())
    private val worker = Executors.newSingleThreadExecutor()
    private val running = AtomicBoolean(false)
    private val trackedActiveIds = java.util.concurrent.ConcurrentHashMap.newKeySet<String>()
    private var consecutiveErrors = 0
    private lateinit var store: SecureStore

    private val pollRunnable = object : Runnable {
        override fun run() {
            if (!running.get()) return
            worker.execute { pollOnce() }
        }
    }

    override fun onCreate() {
        super.onCreate()
        store = SecureStore(this)
        Notifications.ensureChannels(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopCleanly()
            return START_NOT_STICKY
        }

        val initial = NotificationCompat.Builder(this, Notifications.CHANNEL_JOBS)
            .setSmallIcon(R.drawable.ic_stat_recast)
            .setContentTitle(getString(R.string.notif_job_running_one))
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setProgress(0, 0, true)
            .setContentIntent(Notifications.openMainIntent(this, openResults = false))
            .build()

        startForeground(
            Notifications.ID_JOB_MONITOR,
            initial,
            ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
        )

        if (running.compareAndSet(false, true)) {
            consecutiveErrors = 0
            mainHandler.post(pollRunnable)
        } else if (intent?.action == ACTION_CHECK) {
            mainHandler.removeCallbacks(pollRunnable)
            mainHandler.post(pollRunnable)
        }
        return START_NOT_STICKY
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        if (trackedActiveIds.isNotEmpty()) {
            val builder = NotificationCompat.Builder(this, Notifications.CHANNEL_JOBS)
                .setSmallIcon(R.drawable.ic_stat_recast)
                .setContentTitle(getString(R.string.notif_job_timeout_title))
                .setContentText(getString(R.string.notif_job_timeout_body))
                .setAutoCancel(true)
                .setContentIntent(Notifications.openMainIntent(this, openResults = false))
            Notifications.notifyIfAllowed(this, Notifications.ID_JOB_DONE, builder)
        }
        stopCleanly()
    }

    override fun onDestroy() {
        running.set(false)
        mainHandler.removeCallbacksAndMessages(null)
        worker.shutdownNow()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun pollOnce() {
        if (!running.get()) return
        val config = store.loadConnection()
        if (config == null) {
            mainHandler.post { stopCleanly() }
            return
        }

        try {
            val client = RecastHttpClient(config.origin, config.fingerprintHex, config.token)
            val jobs = client.fetchJobs()
            val queuePaused = client.isQueuePaused()
            consecutiveErrors = 0

            if (JobMonitorPolicy.shouldStopForPausedQueue(jobs, queuePaused)) {
                val finishedIds = JobMonitorPolicy.finishedTrackedIds(jobs, trackedActiveIds)
                if (finishedIds.isNotEmpty()) {
                    val hadError = jobs.any { it.id in finishedIds && it.state == "error" }
                    postFinishedNotification(finishedIds.size, hadError)
                }
                mainHandler.post { stopCleanly() }
                return
            }

            val active = jobs.filter { it.state == "running" || it.state == "queued" }
            if (active.isNotEmpty()) {
                active.forEach { trackedActiveIds.add(it.id) }
                // On the main thread, where stopCleanly runs: a poll that ends after a stop must not post the notification again.
                mainHandler.post { if (running.get()) updateProgressNotification(active) }
                scheduleNextPoll()
            } else {
                val finishedIds = JobMonitorPolicy.finishedTrackedIds(jobs, trackedActiveIds)
                val hadError = jobs.any { it.id in finishedIds && it.state == "error" }
                if (finishedIds.isNotEmpty()) {
                    postFinishedNotification(finishedIds.size, hadError)
                }
                mainHandler.post { stopCleanly() }
            }
        } catch (e: HttpStatusException) {
            if (e.statusCode == 401 || e.statusCode == 403) {
                mainHandler.post { stopCleanly() }
                return
            }
            handleTransientError()
        } catch (_: Exception) {
            handleTransientError()
        }
    }

    private fun handleTransientError() {
        consecutiveErrors++
        if (consecutiveErrors >= MAX_CONSECUTIVE_ERRORS) {
            if (trackedActiveIds.isNotEmpty()) {
                val builder = NotificationCompat.Builder(this, Notifications.CHANNEL_JOBS)
                    .setSmallIcon(R.drawable.ic_stat_recast)
                    .setContentTitle(getString(R.string.notif_job_lost_title))
                    .setContentText(getString(R.string.notif_job_lost_body))
                    .setAutoCancel(true)
                    .setContentIntent(Notifications.openMainIntent(this, openResults = false))
                Notifications.notifyIfAllowed(this, Notifications.ID_JOB_DONE, builder)
            }
            mainHandler.post { stopCleanly() }
        } else {
            scheduleNextPoll()
        }
    }

    private fun updateProgressNotification(active: List<JobSummary>) {
        val runningJob = active.firstOrNull { it.state == "running" }
        val runningCount = active.count { it.state == "running" }
        val title = when (JobMonitorPolicy.progressTitleKind(active)) {
            ProgressTitleKind.ONE_RUNNING -> getString(R.string.notif_job_running_one)
            ProgressTitleKind.MANY_RUNNING -> getString(R.string.notif_job_running_many, runningCount)
            ProgressTitleKind.ONLY_WAITING -> getString(R.string.notif_job_queued)
        }
        val builder = NotificationCompat.Builder(this, Notifications.CHANNEL_JOBS)
            .setSmallIcon(R.drawable.ic_stat_recast)
            .setContentTitle(title)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setContentIntent(Notifications.openMainIntent(this, openResults = false))

        if (runningJob != null) {
            val pct = (runningJob.progress * 100.0).toInt().coerceIn(0, 100)
            builder.setProgress(100, pct, false)
            builder.setContentText(getString(R.string.notif_job_progress, pct))
        } else {
            builder.setProgress(0, 0, true)
        }

        Notifications.notifyIfAllowed(this, Notifications.ID_JOB_MONITOR, builder)
    }

    private fun postFinishedNotification(count: Int, hadError: Boolean) {
        val title: String
        val body: String
        when {
            hadError -> {
                title = getString(R.string.notif_job_done_error_title)
                body = getString(R.string.notif_job_done_error_body)
            }
            count > 1 -> {
                title = getString(R.string.notif_job_done_many_title, count)
                body = getString(R.string.notif_job_done_body)
            }
            else -> {
                title = getString(R.string.notif_job_done_title)
                body = getString(R.string.notif_job_done_body)
            }
        }
        val builder = NotificationCompat.Builder(this, Notifications.CHANNEL_JOBS)
            .setSmallIcon(R.drawable.ic_stat_recast)
            .setContentTitle(title)
            .setContentText(body)
            .setAutoCancel(true)
            .setPriority(NotificationCompat.PRIORITY_DEFAULT)
            .setContentIntent(Notifications.openMainIntent(this, openResults = true))
        Notifications.notifyIfAllowed(this, Notifications.ID_JOB_DONE, builder)
    }

    private fun scheduleNextPoll() {
        if (running.get()) {
            // One pending poll at a time. A check requested during a poll must not start a second chain of polls.
            mainHandler.removeCallbacks(pollRunnable)
            mainHandler.postDelayed(pollRunnable, POLL_INTERVAL_MS)
        }
    }

    private fun stopCleanly() {
        running.set(false)
        trackedActiveIds.clear()
        mainHandler.removeCallbacksAndMessages(null)
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    companion object {
        private const val ACTION_STOP = "app.recast.phone.action.STOP_MONITOR"
        private const val ACTION_CHECK = "app.recast.phone.action.CHECK_NOW"
        private const val POLL_INTERVAL_MS = 10_000L
        private const val MAX_CONSECUTIVE_ERRORS = 4

        fun start(context: Context) {
            try {
                ContextCompat.startForegroundService(context, Intent(context, JobMonitorService::class.java))
            } catch (_: IllegalStateException) {
                // Android does not allow it while the app is in the background; the page asks again.
            }
        }

        /** The page says that nothing runs any more while nobody is looking: ask now and tell about it. */
        fun checkNow(context: Context) {
            try {
                context.startService(Intent(context, JobMonitorService::class.java).apply { action = ACTION_CHECK })
            } catch (_: IllegalStateException) {
            }
        }

        fun stop(context: Context) {
            val intent = Intent(context, JobMonitorService::class.java).apply {
                action = ACTION_STOP
            }
            try {
                context.startService(intent)
            } catch (_: Exception) {
            }
        }
    }
}
