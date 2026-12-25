package io.github.aaronf.traintracker

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Typeface
import android.text.Layout
import android.text.StaticLayout
import android.text.TextPaint
import android.text.TextUtils
import android.util.TypedValue
import kotlin.math.ceil
import kotlin.math.max

/**
 * Draws the board as a picture in Doto, the dot-matrix typeface the web UI
 * uses. Notifications and widgets can't be given a font, only an image, so
 * this is how they get the departure-board look.
 */
object BoardImage {
	private var doto: Typeface? = null

	fun font(context: Context): Typeface =
		doto ?: Typeface.createFromAsset(context.assets, "doto.ttf").also { doto = it }

	/** The web UI draws the board at Doto's heaviest weight. */
	const val WEIGHT = "'wght' 900"

	/**
	 * @param full every row plus any warning; otherwise just the train that matters most.
	 * @param background paint the black board behind the text.
	 */
	fun render(context: Context, snapshot: Snapshot, widthPx: Int, full: Boolean, background: Boolean = true): Bitmap {
		val metrics = context.resources.displayMetrics
		fun dp(value: Float) = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value, metrics)
		fun sp(value: Float) = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_SP, value, metrics)

		val size = sp(if (full) 16f else 15f)
		val pad = dp(if (full) 14f else 8f)
		val lineHeight = size * 1.3f
		val amber = context.getColor(R.color.led_amber)
		val green = context.getColor(R.color.led_green)
		// Positions are only trustworthy while updates are arriving.
		val alpha = if (snapshot.link == Link.LIVE) 255 else 110

		val paint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
			typeface = font(context)
			fontVariationSettings = WEIGHT
			textSize = size
		}
		fun ink(colour: Int, a: Int = alpha) {
			paint.color = colour
			paint.alpha = a
			// The glow of lit LEDs.
			paint.setShadowLayer(size * 0.35f, 0f, 0f, Color.argb(a * 55 / 100, Color.red(colour), Color.green(colour), Color.blue(colour)))
		}

		val rows = if (full) snapshot.rows else listOfNotNull(snapshot.rows.lead() ?: snapshot.rows.firstOrNull())
		val warning = snapshot.status.takeIf { rows.isEmpty() || (full && snapshot.link != Link.LIVE) }
		ink(amber, 255)
		val warningLayout = warning?.let {
			StaticLayout.Builder.obtain(it, 0, it.length, paint, max(1, (widthPx - 2 * pad).toInt()))
				.setAlignment(Layout.Alignment.ALIGN_NORMAL)
				.setLineSpacing(0f, 1.1f)
				.build()
		}

		val rowLines = rows.sumOf { if (it.headcode == null) 1 else 2 as Int }
		val gap = if (rows.isNotEmpty() && warningLayout != null) lineHeight * 0.3f else 0f
		val height = ceil(2 * pad + rowLines * lineHeight + gap + (warningLayout?.height ?: 0)).toInt()

		val bitmap = Bitmap.createBitmap(widthPx, height, Bitmap.Config.ARGB_8888)
		val canvas = Canvas(bitmap)
		if (background) {
			val board = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = context.getColor(R.color.board) }
			canvas.drawRoundRect(0f, 0f, widthPx.toFloat(), height.toFloat(), dp(12f), dp(12f), board)
		}

		// Columns: position, then headcode and direction with the status at the far right,
		// and the service on a second line across the whole width.
		val headX = pad + listOf("Now", "1st", "2nd").maxOf { paint.measureText(it) } + size * 0.6f
		val right = widthPx - pad
		val metricsFont = paint.fontMetrics
		var top = pad
		fun baseline() = top + (lineHeight - (metricsFont.descent - metricsFont.ascent)) / 2 - metricsFont.ascent
		fun fitted(text: String, room: Float) = TextUtils.ellipsize(text, paint, max(0f, room), TextUtils.TruncateAt.END).toString()

		for (row in rows) {
			ink(amber)
			canvas.drawText(row.position, pad, baseline(), paint)
			if (row.headcode == null) {
				canvas.drawText(fitted(row.description, right - headX), headX, baseline(), paint)
			} else {
				canvas.drawText(row.train().orEmpty(), headX, baseline(), paint)
				ink(if (row.passing) green else amber)
				canvas.drawText(row.status, right - paint.measureText(row.status), baseline(), paint)
				top += lineHeight
				ink(amber)
				canvas.drawText(fitted(row.description, right - pad), pad, baseline(), paint)
			}
			top += lineHeight
		}

		if (warningLayout != null) {
			ink(amber, 255)
			canvas.save()
			canvas.translate(pad, top + gap)
			warningLayout.draw(canvas)
			canvas.restore()
		}
		return bitmap
	}
}
