package io.github.aaronf.traintracker

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import android.widget.RemoteViews
import java.util.UUID
import java.util.concurrent.Executors
import org.eclipse.paho.client.mqttv3.IMqttDeliveryToken
import org.eclipse.paho.client.mqttv3.MqttAsyncClient
import org.eclipse.paho.client.mqttv3.MqttCallbackExtended
import org.eclipse.paho.client.mqttv3.MqttConnectOptions
import org.eclipse.paho.client.mqttv3.MqttException
import org.eclipse.paho.client.mqttv3.MqttMessage
import org.eclipse.paho.client.mqttv3.persist.MemoryPersistence

/**
 * Holds the MQTT connection and keeps the board notification and widget up to
 * date. It only lives while the phone is at home:
 *
 * - "At home" means on Wi-Fi with the broker answering. The broker is on the
 *   home network, so this needs no location permission and no Wi-Fi name.
 * - When Wi-Fi drops, or the broker can't be reached, the service removes its
 *   notification and stops. HomeCheckJob starts it again.
 * - While the screen is off it disconnects. The backend publishes every five
 *   seconds, which would otherwise wake the phone every five seconds all night.
 *   The topics are retained, so the board is current again a moment after the
 *   screen comes on.
 */
class BoardService : Service() {
	private val main = Handler(Looper.getMainLooper())
	private val worker = Executors.newSingleThreadExecutor()
	private lateinit var board: Board
	private lateinit var connectivity: ConnectivityManager
	private lateinit var power: PowerManager

	private var started = false
	private var finished = false
	private var wifi: Network? = null
	private var shown: Snapshot? = null
	private var startedAt = 0L
	private var quietUntil = 0L

	@Volatile private var paused = false
	@Volatile private var options: MqttConnectOptions? = null

	@Volatile private var client: MqttAsyncClient? = null
	@Volatile private var connected = false
	@Volatile private var everConnected = false
	@Volatile private var lastDataAt = 0L
	@Volatile private var disconnectedAt = 0L

	private val wifiCallback = object : ConnectivityManager.NetworkCallback() {
		override fun onAvailable(network: Network) {
			main.post {
				if (wifi == null && !finished) {
					wifi = network
					connect(network)
				}
			}
		}

		override fun onLost(network: Network) {
			main.post { if (network == wifi) finish("wifi lost") }
		}
	}

	private val screenReceiver = object : BroadcastReceiver() {
		override fun onReceive(context: Context, intent: Intent) {
			setPaused(intent.action == Intent.ACTION_SCREEN_OFF)
		}
	}

	private val renderTask = Runnable { render() }

	private val tick = object : Runnable {
		override fun run() {
			val now = SystemClock.elapsedRealtime()
			when {
				wifi == null && now - startedAt > NO_WIFI_MS -> finish("no wifi")
				!paused && !connected && everConnected && now - disconnectedAt > GIVE_UP_MS -> finish("broker gone")
				else -> {
					// Catches a screen change the broadcast missed, such as the
					// screen already being off when the board started.
					setPaused(!power.isInteractive)
					render() // keeps the "no update" warning honest
					main.postDelayed(this, TICK_MS)
				}
			}
		}
	}

	override fun onBind(intent: Intent?): IBinder? = null

	override fun onCreate() {
		super.onCreate()
		board = Board(assets.open("segments.json").bufferedReader().use { it.readText() })
		connectivity = getSystemService(ConnectivityManager::class.java)
		power = getSystemService(PowerManager::class.java)
		val notifications = getSystemService(NotificationManager::class.java)
		// Default importance with the sound and vibration taken off, not low
		// importance: phones set to hide silent notifications on the lock screen
		// (the Pixel default) would hide a low-importance board there.
		notifications.createNotificationChannel(
			NotificationChannel(CHANNEL, "Desborough board", NotificationManager.IMPORTANCE_DEFAULT).apply {
				description = "The live board, shown while you are at home"
				setShowBadge(false)
				setSound(null, null)
				enableVibration(false)
				lockscreenVisibility = Notification.VISIBILITY_PUBLIC
			},
		)
		// A channel's importance can't be raised once made, so the first
		// version's low-importance channel is replaced, not edited.
		notifications.deleteNotificationChannel("board")
	}

	override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
		if (started) return START_STICKY
		started = true

		val first = Snapshot(Link.CONNECTING, emptyList(), "Connecting")
		try {
			if (Build.VERSION.SDK_INT >= 34) {
				startForeground(NOTIFICATION_ID, notification(first), ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
			} else {
				startForeground(NOTIFICATION_ID, notification(first))
			}
		} catch (e: IllegalStateException) {
			// Android refused a start from the background (battery optimisation
			// is still on for this app). Ask for a tap instead.
			Log.w(TAG, "foreground start refused", e)
			HomeCheckJob.nudge(this)
			finish("start refused")
			return START_NOT_STICKY
		}

		running = true
		startedAt = SystemClock.elapsedRealtime()
		shown = first
		BoardState.publish(this, first)
		connectivity.registerNetworkCallback(
			NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).build(),
			wifiCallback,
		)
		val screen = IntentFilter(Intent.ACTION_SCREEN_OFF).apply { addAction(Intent.ACTION_SCREEN_ON) }
		if (Build.VERSION.SDK_INT >= 33) registerReceiver(screenReceiver, screen, RECEIVER_NOT_EXPORTED)
		else registerReceiver(screenReceiver, screen)
		main.postDelayed(tick, TICK_MS)
		return START_STICKY
	}

	// The connection is tied to the Wi-Fi network, so it can't wander onto
	// mobile data, where the broker's address would mean something else.
	private fun connect(network: Network) {
		worker.execute {
			try {
				val mqtt = MqttAsyncClient(
					"tcp://${BuildConfig.MQTT_HOST}:${BuildConfig.MQTT_PORT}",
					"train-board-" + UUID.randomUUID().toString().take(8),
					MemoryPersistence(),
				)
				mqtt.setCallback(object : MqttCallbackExtended {
					override fun connectComplete(reconnect: Boolean, serverUri: String?) {
						connected = true
						everConnected = true
						// The topics are retained, so the current state arrives at once.
						try {
							mqtt.subscribe(BOARD_TOPICS.toTypedArray(), IntArray(BOARD_TOPICS.size))
						} catch (e: MqttException) {
							Log.w(TAG, "subscribe failed", e)
						}
						requestRender()
					}

					override fun connectionLost(cause: Throwable?) {
						connected = false
						disconnectedAt = SystemClock.elapsedRealtime()
						requestRender()
					}

					override fun messageArrived(topic: String, message: MqttMessage) {
						if (board.apply(topic, String(message.payload))) lastDataAt = SystemClock.elapsedRealtime()
						requestRender()
					}

					override fun deliveryComplete(token: IMqttDeliveryToken?) {}
				})
				client = mqtt

				val connectOptions = MqttConnectOptions().apply {
					isCleanSession = true
					isAutomaticReconnect = true
					maxReconnectDelay = 15_000
					connectionTimeout = 5
					keepAliveInterval = 30
					socketFactory = network.socketFactory
					if (BuildConfig.MQTT_USERNAME.isNotEmpty()) {
						userName = BuildConfig.MQTT_USERNAME
						password = BuildConfig.MQTT_PASSWORD.toCharArray()
					}
				}
				options = connectOptions
				open(mqtt, connectOptions)
			} catch (e: Exception) {
				Log.w(TAG, "mqtt setup failed", e)
				main.post { finish("mqtt setup failed") }
			}
		}
	}

	// Worker thread. Tries a few times, then decides this isn't home.
	private fun open(mqtt: MqttAsyncClient, connectOptions: MqttConnectOptions) {
		repeat(CONNECT_ATTEMPTS) { attempt ->
			if (finished || paused || mqtt.isConnected) return
			try {
				mqtt.connect(connectOptions).waitForCompletion(8_000)
				return
			} catch (e: MqttException) {
				Log.i(TAG, "connect attempt ${attempt + 1} failed: ${e.message}")
				Thread.sleep(3_000)
			}
		}
		// Wi-Fi, but not the one the broker is on.
		main.post { finish("broker unreachable") }
	}

	// Main thread. Drops the connection while the screen is off and picks it
	// up again when it comes on. The notification keeps its last board
	// meanwhile; nobody can see it.
	private fun setPaused(pause: Boolean) {
		if (finished || paused == pause) return
		val mqtt = client ?: return
		val connectOptions = options ?: return
		// Wait for the first board before pausing, so a start with the screen
		// off still proves this is home and has something to show.
		if (pause && lastDataAt == 0L) return

		paused = pause
		Log.i(TAG, if (pause) "screen off: disconnecting" else "screen on: reconnecting")
		if (pause) {
			worker.execute {
				try {
					if (mqtt.isConnected) mqtt.disconnectForcibly(1_000, 1_000)
				} catch (e: MqttException) {
					Log.i(TAG, "pause: ${e.message}")
				}
				connected = false
			}
		} else {
			val now = SystemClock.elapsedRealtime()
			lastDataAt = 0L
			disconnectedAt = now
			// Give the reconnect a moment before the board says anything about it.
			quietUntil = now + QUIET_MS
			main.postDelayed(renderTask, QUIET_MS)
			worker.execute { open(mqtt, connectOptions) }
		}
	}

	private fun requestRender() {
		main.removeCallbacks(renderTask)
		main.post(renderTask)
	}

	private fun render() {
		if (finished || paused) return
		val now = SystemClock.elapsedRealtime()
		if (now < quietUntil && (!connected || lastDataAt == 0L)) return
		val sinceData = now - lastDataAt
		val snapshot = when {
			!connected && everConnected -> Snapshot(Link.OFFLINE, emptyList(), "Connection lost. Reconnecting.")
			!connected -> Snapshot(Link.CONNECTING, emptyList(), "Connecting")
			lastDataAt == 0L -> Snapshot(Link.CONNECTING, emptyList(), "Connected. Waiting for the first update.")
			// The backend publishes every 5 seconds; well past that, something has stopped.
			sinceData > STALE_AFTER_MS -> Snapshot(
				Link.STALE,
				board.rows(),
				if (sinceData < 90_000) "No update for over 30 seconds. The tracker may have stopped."
				else "No update for ${sinceData / 60_000} min. The tracker may have stopped.",
			)
			else -> Snapshot(Link.LIVE, board.rows(), "Live")
		}
		if (snapshot == shown) return
		shown = snapshot
		getSystemService(NotificationManager::class.java).notify(NOTIFICATION_ID, notification(snapshot))
		BoardState.publish(this, snapshot)
	}

	private fun notification(snapshot: Snapshot): Notification {
		val open = PendingIntent.getActivity(
			this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
		)
		val builder = Notification.Builder(this, CHANNEL)
			.setSmallIcon(R.drawable.ic_stat_train)
			.setOngoing(true)
			.setOnlyAlertOnce(true)
			.setShowWhen(false)
			.setCategory(Notification.CATEGORY_STATUS)
			.setVisibility(Notification.VISIBILITY_PUBLIC)
			.setContentIntent(open)

		// The title and text are still set: they are what screen readers, watches
		// and the status-bar chip fall back on.
		val rows = snapshot.rows
		val lines = rows.map { it.line() } + listOfNotNull(snapshot.status.takeIf { snapshot.link != Link.LIVE })
		if (rows.isEmpty()) {
			builder.setContentTitle("Desborough").setContentText(snapshot.status)
		} else {
			builder.setContentTitle(rows.headline())
				.setContentText(
					if (snapshot.link != Link.LIVE) snapshot.status
					else rows.lead()?.description ?: "No train passing or approaching",
				)
		}

		if (DOT_MATRIX) {
			val spoken = lines.ifEmpty { listOf(snapshot.status) }.joinToString(". ")
			fun picture(full: Boolean) = RemoteViews(packageName, R.layout.notification_board).apply {
				setImageViewBitmap(R.id.board, BoardImage.render(this@BoardService, snapshot, pictureWidth(), full))
				setContentDescription(R.id.board, spoken)
			}
			builder.setStyle(Notification.DecoratedCustomViewStyle())
				.setCustomContentView(picture(full = false))
				.setCustomBigContentView(picture(full = true))
		} else if (rows.isNotEmpty()) {
			builder.setStyle(Notification.BigTextStyle().bigText(lines.joinToString("\n")))
		}

		// Android 16's Live Updates: ask for the status-bar chip. These are the
		// platform's extras behind Notification.Builder.setRequestPromotedOngoing
		// and setShortCriticalText, set by key because the app compiles against
		// API 35. Android decides whether to grant the chip.
		if (Build.VERSION.SDK_INT >= 36) {
			builder.addExtras(Bundle().apply {
				putBoolean("android.requestPromotedOngoing", true)
				rows.chip()?.let { putString("android.shortCriticalText", it) }
			})
		}
		return builder.build()
	}

	// A notification's content is the screen's width less the shade's margins.
	private fun pictureWidth(): Int {
		val metrics = resources.displayMetrics
		return (metrics.widthPixels - 64 * metrics.density).toInt().coerceAtLeast(200)
	}

	private fun finish(reason: String) {
		if (finished) return
		finished = true
		Log.i(TAG, "stopping: $reason")
		// Just left home: look again soon. Never got through: look less often.
		if (Prefs.enabled(this)) {
			HomeCheckJob.schedule(this, if (everConnected) HomeCheckJob.SOON_MS else HomeCheckJob.LATER_MS)
		}
		if (running) stopForeground(STOP_FOREGROUND_REMOVE)
		stopSelf()
	}

	override fun onDestroy() {
		finished = true
		main.removeCallbacksAndMessages(null)
		if (running) {
			running = false
			connectivity.unregisterNetworkCallback(wifiCallback)
			unregisterReceiver(screenReceiver)
		}
		worker.execute {
			try {
				client?.disconnectForcibly(500, 500)
				client?.close(true)
			} catch (e: MqttException) {
				Log.i(TAG, "disconnect: ${e.message}")
			}
		}
		worker.shutdown()
		BoardState.publish(this, null)
		super.onDestroy()
	}

	companion object {
		private const val TAG = "BoardService"
		private const val CHANNEL = "live_board"
		private const val NOTIFICATION_ID = 1
		private const val TICK_MS = 10_000L
		private const val STALE_AFTER_MS = 30_000L
		private const val NO_WIFI_MS = 10_000L
		private const val GIVE_UP_MS = 120_000L
		private const val CONNECT_ATTEMPTS = 3
		private const val QUIET_MS = 4_000L

		// True draws the board as a dot-matrix picture, but Android then drops the
		// notification's Live Update status: no status-bar chip, and it left the
		// lock screen on a Pixel 8. False gives Android's plain
		// text layout.
		private const val DOT_MATRIX = false

		/** True from a successful start until the service is destroyed. Main thread. */
		@Volatile
		var running = false
			private set

		/** Returns false if Android refused to start it from the background. */
		fun start(context: Context): Boolean = try {
			context.startForegroundService(Intent(context, BoardService::class.java))
			true
		} catch (e: IllegalStateException) {
			Log.w(TAG, "start refused", e)
			false
		}

		fun stop(context: Context) {
			context.stopService(Intent(context, BoardService::class.java))
		}
	}
}
