package io.github.aaronf.traintracker

import android.content.Context

enum class Link { IDLE, CONNECTING, LIVE, STALE, OFFLINE }

/** Everything the notification, the widget and the app screen show. */
data class Snapshot(val link: Link, val rows: List<BoardRow>, val status: String)

/** The latest board, shared between the service and whatever is drawing it. Main thread only. */
object BoardState {
	private var live: Snapshot? = null

	/** Set by the app screen while it is open. */
	var listener: ((Snapshot) -> Unit)? = null

	fun current(context: Context): Snapshot = live?.takeIf { BoardService.running } ?: idle(context)

	/** Called by the service with each new board, and with null when it stops. */
	fun publish(context: Context, snapshot: Snapshot?) {
		live = snapshot
		val shown = current(context)
		BoardWidget.render(context, shown)
		listener?.invoke(shown)
	}

	private fun idle(context: Context) = Snapshot(
		Link.IDLE,
		emptyList(),
		if (Prefs.enabled(context)) "Paused: not on the home network" else "Turned off",
	)
}

object Prefs {
	private const val ENABLED = "enabled"

	private fun prefs(context: Context) = context.getSharedPreferences("board", Context.MODE_PRIVATE)

	fun enabled(context: Context) = prefs(context).getBoolean(ENABLED, true)

	fun setEnabled(context: Context, enabled: Boolean) = prefs(context).edit().putBoolean(ENABLED, enabled).apply()
}
