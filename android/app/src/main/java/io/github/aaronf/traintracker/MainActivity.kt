package io.github.aaronf.traintracker

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.View
import android.widget.Button
import android.widget.ImageView
import android.widget.Switch
import android.widget.TextClock
import android.widget.TextView

/** The board full size, the on/off switch, and the one-off permissions. */
class MainActivity : Activity() {
	private lateinit var board: ImageView
	private lateinit var status: TextView
	private lateinit var enabled: Switch
	private lateinit var battery: View

	override fun onCreate(savedInstanceState: Bundle?) {
		super.onCreate(savedInstanceState)
		setContentView(R.layout.activity_main)
		board = findViewById(R.id.board)
		findViewById<TextClock>(R.id.clock).apply {
			typeface = BoardImage.font(this@MainActivity)
			fontVariationSettings = BoardImage.WEIGHT
		}
		status = findViewById(R.id.status)
		enabled = findViewById(R.id.enabled)
		battery = findViewById(R.id.battery)

		enabled.isChecked = Prefs.enabled(this)
		enabled.setOnCheckedChangeListener { _, on ->
			Prefs.setEnabled(this, on)
			if (on) {
				startBoard()
			} else {
				HomeCheckJob.cancel(this)
				BoardService.stop(this)
			}
			show(BoardState.current(this))
		}

		findViewById<Button>(R.id.battery_button).setOnClickListener {
			startActivity(
				Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")),
			)
		}

		if (Build.VERSION.SDK_INT >= 33 &&
			checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
		) {
			requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
		}
	}

	override fun onResume() {
		super.onResume()
		BoardState.listener = ::show
		battery.visibility = if (HomeCheckJob.canStartFromBackground(this)) View.GONE else View.VISIBLE
		if (Prefs.enabled(this)) startBoard()
		show(BoardState.current(this))
	}

	override fun onPause() {
		BoardState.listener = null
		super.onPause()
	}

	// Opening the app is always allowed to start the service, so this is also
	// the way back in after Android has refused a start from the background.
	private fun startBoard() {
		HomeCheckJob.clearNudge(this)
		if (!BoardService.running) BoardService.start(this)
	}

	private fun show(snapshot: Snapshot) {
		status.text = snapshot.status
		val metrics = resources.displayMetrics
		val width = (metrics.widthPixels - 40 * metrics.density).toInt() // the page's 20dp padding each side
		board.setImageBitmap(BoardImage.render(this, snapshot, width, full = true, background = false))
		board.contentDescription = snapshot.rows.joinToString(". ") { it.line() }
	}
}
