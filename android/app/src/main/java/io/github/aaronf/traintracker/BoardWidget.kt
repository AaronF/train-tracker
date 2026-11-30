package io.github.aaronf.traintracker

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.view.View
import android.widget.RemoteViews

/** The board as a home-screen widget. The service redraws it whenever the board changes. */
class BoardWidget : AppWidgetProvider() {
	override fun onUpdate(context: Context, manager: AppWidgetManager, ids: IntArray) {
		render(context, BoardState.current(context))
	}

	companion object {
		private val ROWS = listOf(
			Triple(R.id.row1, R.id.row1_text, R.id.row1_status),
			Triple(R.id.row2, R.id.row2_text, R.id.row2_status),
			Triple(R.id.row3, R.id.row3_text, R.id.row3_status),
			Triple(R.id.row4, R.id.row4_text, R.id.row4_status),
		)

		fun render(context: Context, snapshot: Snapshot) {
			val manager = AppWidgetManager.getInstance(context)
			val ids = manager.getAppWidgetIds(ComponentName(context, BoardWidget::class.java))
			if (ids.isEmpty()) return

			val views = RemoteViews(context.packageName, R.layout.widget_board)
			ROWS.forEachIndexed { n, (row, text, status) ->
				val boardRow = snapshot.rows.getOrNull(n)
				views.setViewVisibility(row, if (boardRow == null) View.GONE else View.VISIBLE)
				if (boardRow != null) {
					views.setTextViewText(text, listOf(boardRow.position, boardRow.headcode.orEmpty(), boardRow.description).filter { it.isNotEmpty() }.joinToString("  "))
					views.setTextViewText(status, boardRow.status)
					views.setTextColor(status, context.getColor(if (boardRow.passing) R.color.led_green else R.color.led_amber))
				}
			}
			// The status line only speaks up when the board isn't simply live.
			views.setViewVisibility(R.id.status, if (snapshot.link == Link.LIVE) View.GONE else View.VISIBLE)
			views.setTextViewText(R.id.status, snapshot.status)
			views.setOnClickPendingIntent(
				R.id.widget,
				PendingIntent.getActivity(context, 0, Intent(context, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE),
			)
			manager.updateAppWidget(ids, views)
		}
	}
}
