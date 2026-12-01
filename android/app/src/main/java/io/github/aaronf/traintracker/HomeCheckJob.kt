package io.github.aaronf.traintracker

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.os.Build
import android.os.PowerManager
import android.util.Log
import kotlin.concurrent.thread

/**
 * Starts the board when the phone comes home.
 *
 * There are two jobs, and Android runs each only when its kind of network is
 * up: one for Wi-Fi, one for a VPN. Away from both they cost nothing. A job
 * that runs tries the broker: if that answers, this is home (or a VPN back to
 * it) and the board starts. If not (someone else's Wi-Fi, a VPN to somewhere
 * else, or the broker is down) that job looks again later. Both survive a
 * reboot.
 */
class HomeCheckJob : JobService() {
	override fun onStartJob(params: JobParameters): Boolean {
		if (!Prefs.enabled(this)) return false
		if (BoardService.running) return false

		thread(name = "home-check") {
			val home = HomeNetwork.find(getSystemService(ConnectivityManager::class.java)) != null
			Log.i(TAG, "job ${params.jobId}: home=$home")
			jobFinished(params, false)
			when {
				// Only this job waits again. The other is still watching for its
				// own kind of network and must not have its wait restarted.
				!home -> schedule(this, params.jobId, LATER_MS)
				// Android only lets an app in the background start a foreground
				// service if battery optimisation is off for it.
				canStartFromBackground(this) && BoardService.start(this) -> clearNudge(this)
				else -> {
					nudge(this)
					schedule(this, params.jobId, LATER_MS)
				}
			}
		}
		return true
	}

	// The network went away mid-check: true asks Android to run the job again.
	override fun onStopJob(params: JobParameters): Boolean = true

	companion object {
		private const val TAG = "HomeCheckJob"
		private const val WIFI_JOB = 1
		private const val VPN_JOB = 2
		private const val NUDGE_CHANNEL = "nudge"
		private const val NUDGE_ID = 2

		const val SOON_MS = 60_000L
		const val LATER_MS = 15 * 60_000L

		/** Replaces any checks already waiting. */
		fun schedule(context: Context, delayMs: Long) {
			schedule(context, WIFI_JOB, delayMs)
			schedule(context, VPN_JOB, delayMs)
		}

		private fun schedule(context: Context, jobId: Int, delayMs: Long) {
			val job = JobInfo.Builder(jobId, ComponentName(context, HomeCheckJob::class.java))
				.setMinimumLatency(delayMs)
				.setPersisted(true)
			if (jobId == VPN_JOB) {
				// Asking for a particular kind of network needs Android 9.
				if (Build.VERSION.SDK_INT < 28) return
				job.setRequiredNetwork(
					NetworkRequest.Builder()
						.addTransportType(NetworkCapabilities.TRANSPORT_VPN)
						.removeCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN)
						// A VPN that only routes the home network needn't offer the internet.
						.removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
						.build(),
				)
			} else {
				job.setRequiredNetworkType(JobInfo.NETWORK_TYPE_UNMETERED)
			}
			context.getSystemService(JobScheduler::class.java).schedule(job.build())
		}

		fun cancel(context: Context) {
			val jobs = context.getSystemService(JobScheduler::class.java)
			jobs.cancel(WIFI_JOB)
			jobs.cancel(VPN_JOB)
			clearNudge(context)
		}

		fun canStartFromBackground(context: Context): Boolean =
			context.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(context.packageName)

		/** Home, but Android won't let the board start by itself: ask for a tap. */
		fun nudge(context: Context) {
			val manager = context.getSystemService(NotificationManager::class.java)
			manager.createNotificationChannel(
				NotificationChannel(NUDGE_CHANNEL, "Start reminder", NotificationManager.IMPORTANCE_LOW),
			)
			val open = PendingIntent.getActivity(
				context, 0, Intent(context, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
			)
			manager.notify(
				NUDGE_ID,
				Notification.Builder(context, NUDGE_CHANNEL)
					.setSmallIcon(R.drawable.ic_stat_train)
					.setContentTitle("You're home")
					.setContentText("Tap to start the Desborough board")
					.setContentIntent(open)
					.setAutoCancel(true)
					.build(),
			)
		}

		fun clearNudge(context: Context) {
			context.getSystemService(NotificationManager::class.java).cancel(NUDGE_ID)
		}
	}
}
