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
import android.net.Network
import android.os.Build
import android.os.PowerManager
import android.util.Log
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Socket
import kotlin.concurrent.thread

/**
 * Starts the board when the phone comes home.
 *
 * Android runs this job only while the phone is on Wi-Fi, so away from any
 * Wi-Fi it costs nothing. When it runs it tries the broker: if that answers,
 * this is home and the board starts. If not (someone else's Wi-Fi, or the
 * broker is down) it looks again later. The job survives a reboot.
 */
class HomeCheckJob : JobService() {
	override fun onStartJob(params: JobParameters): Boolean {
		if (!Prefs.enabled(this)) return false
		if (BoardService.running) return false

		thread(name = "home-check") {
			val home = brokerAnswers(if (Build.VERSION.SDK_INT >= 28) params.network else null)
			Log.i(TAG, "home=$home")
			jobFinished(params, false)
			when {
				!home -> schedule(this, LATER_MS)
				// Android only lets an app in the background start a foreground
				// service if battery optimisation is off for it.
				canStartFromBackground(this) && BoardService.start(this) -> clearNudge(this)
				else -> {
					nudge(this)
					schedule(this, LATER_MS)
				}
			}
		}
		return true
	}

	// Wi-Fi went away mid-check: true asks Android to run the job again.
	override fun onStopJob(params: JobParameters): Boolean = true

	private fun brokerAnswers(network: Network?): Boolean = try {
		val socket = network?.socketFactory?.createSocket() ?: Socket()
		socket.use { it.connect(InetSocketAddress(BuildConfig.MQTT_HOST, BuildConfig.MQTT_PORT), 3_000) }
		true
	} catch (e: IOException) {
		false
	}

	companion object {
		private const val TAG = "HomeCheckJob"
		private const val JOB_ID = 1
		private const val NUDGE_CHANNEL = "nudge"
		private const val NUDGE_ID = 2

		const val SOON_MS = 60_000L
		const val LATER_MS = 15 * 60_000L

		/** Replaces any check already waiting. */
		fun schedule(context: Context, delayMs: Long) {
			val job = JobInfo.Builder(JOB_ID, ComponentName(context, HomeCheckJob::class.java))
				.setRequiredNetworkType(JobInfo.NETWORK_TYPE_UNMETERED)
				.setMinimumLatency(delayMs)
				.setPersisted(true)
				.build()
			context.getSystemService(JobScheduler::class.java).schedule(job)
		}

		fun cancel(context: Context) {
			context.getSystemService(JobScheduler::class.java).cancel(JOB_ID)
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
