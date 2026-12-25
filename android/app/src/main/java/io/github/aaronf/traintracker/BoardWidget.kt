package io.github.aaronf.traintracker

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.res.Configuration
import android.os.Bundle
import android.util.TypedValue
import android.view.View
import android.widget.RemoteViews

/** The board as a home-screen widget. The service redraws it whenever the board changes. */
class BoardWidget : AppWidgetProvider() {
	override fun onUpdate(context: Context, manager: AppWidgetManager, ids: IntArray) {
		render(context, BoardState.current(context))
	}

	/** Resized: there may be room for more now, or less. */
	override fun onAppWidgetOptionsChanged(context: Context, manager: AppWidgetManager, id: Int, options: Bundle) {
		render(context, BoardState.current(context))
	}

	private class RowViews(val row: Int, val text: Int, val status: Int, val service: Int)

	companion object {
		private val ROWS = listOf(
			RowViews(R.id.row1, R.id.row1_text, R.id.row1_status, R.id.row1_service),
			RowViews(R.id.row2, R.id.row2_text, R.id.row2_status, R.id.row2_service),
			RowViews(R.id.row3, R.id.row3_text, R.id.row3_status, R.id.row3_service),
			RowViews(R.id.row4, R.id.row4_text, R.id.row4_status, R.id.row4_service),
		)

		// Heights in widget_board.xml, in dp: a line of text, the gap above a
		// row, and the clock with the padding around it all.
		private const val LINE = 20
		private const val GAP = 8
		private const val REST = 60

		fun render(context: Context, snapshot: Snapshot) {
			val manager = AppWidgetManager.getInstance(context)
			val ids = manager.getAppWidgetIds(ComponentName(context, BoardWidget::class.java))
			for (id in ids) manager.updateAppWidget(id, views(context, snapshot, manager.getAppWidgetOptions(id)))
		}

		private fun views(context: Context, snapshot: Snapshot, options: Bundle): RemoteViews {
			// Upright, a widget is as tall as the larger of its two heights.
			val upright = context.resources.configuration.orientation != Configuration.ORIENTATION_LANDSCAPE
			val height = options.getInt(if (upright) AppWidgetManager.OPTION_APPWIDGET_MAX_HEIGHT else AppWidgetManager.OPTION_APPWIDGET_MIN_HEIGHT)
			val scale = context.resources.configuration.fontScale
			val lines = snapshot.rows.sumOf { if (it.headcode == null) 1 else 2 as Int } + if (snapshot.link == Link.LIVE) 0 else 2
			// The service goes on a line of its own when every row has room for
			// that, and otherwise beside the train, cut short if need be.
			val roomy = height == 0 || height >= REST + lines * LINE * scale + snapshot.rows.size * GAP

			val views = RemoteViews(context.packageName, R.layout.widget_board)
			ROWS.forEachIndexed { n, ids ->
				val row = snapshot.rows.getOrNull(n)
				views.setViewVisibility(ids.row, if (row == null) View.GONE else View.VISIBLE)
				if (n > 0) views.setViewPadding(ids.row, 0, if (roomy) (GAP * context.resources.displayMetrics.density).toInt() else 0, 0, 0)
				if (row != null) {
					val train = row.train()
					val under = roomy && train != null
					views.setTextViewText(ids.text, listOfNotNull(row.position, train, row.description.takeIf { !under }).joinToString(" "))
					views.setTextViewText(ids.status, row.status)
					views.setTextColor(ids.status, context.getColor(if (row.passing) R.color.led_green else R.color.led_amber))
					views.setTextViewText(ids.service, row.description)
					views.setViewVisibility(ids.service, if (under) View.VISIBLE else View.GONE)
				}
			}
			views.setTextViewTextSize(R.id.clock, TypedValue.COMPLEX_UNIT_SP, if (roomy) 28f else 18f)
			// The status line only speaks up when the board isn't simply live.
			views.setViewVisibility(R.id.status, if (snapshot.link == Link.LIVE) View.GONE else View.VISIBLE)
			views.setTextViewText(R.id.status, snapshot.status)
			views.setOnClickPendingIntent(
				R.id.widget,
				PendingIntent.getActivity(context, 0, Intent(context, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE),
			)
			return views
		}
	}
}
