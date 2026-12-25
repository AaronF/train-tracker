package io.github.aaronf.traintracker

import org.json.JSONException
import org.json.JSONObject

// The Desborough board, ported from web/assets/src/js/main.js. Keep the two in
// step: the rows, their wording and the order here match the web UI.

const val INFO_TOPIC = "trains/info"

/** What the backend knows about a train (the trains/info topic). */
data class TrainInfo(
	val from: String?,
	val to: String?,
	val due: String?,
	val expected: String?,
	val late: Int?,
	/** Its times at our places, HH:MM. */
	val at: Map<String, String> = emptyMap(),
)

/** One line of the board. `headcode` is null for a "No train ..." row. */
data class BoardRow(
	val position: String,
	val headcode: String?,
	val description: String,
	val status: String,
	val passing: Boolean = false,
	/** "North" or "South". */
	val direction: String? = null,
)

// The tracks that pass Desborough, from ROUTES in lib/tracker.js: the line's name,
// whether it runs northbound (segments.json lists every line from its southern
// end), and the signal berth that holds Desborough.
private class Track(val name: String, val northbound: Boolean, val homeBerth: String)

private val HOME_TRACKS = mapOf(
	"line_1" to Track("Down Fast", northbound = true, homeBerth = "0195"),
	"line_2" to Track("Up Fast", northbound = false, homeBerth = "0194"),
)

/** Only the lines that pass Desborough, plus the train details: the board needs no more. */
val BOARD_TOPICS: List<String> = HOME_TRACKS.keys.map { "trains/segments/$it" } + INFO_TOPIC

// The first digit of a headcode is the class of train.
private val TRAIN_TYPES = listOf(
	"Light locomotive",
	"Express passenger",
	"Stopping passenger",
	"Parcels or priority empty stock",
	"Freight, up to 75 mph",
	"Empty coaching stock",
	"Freight, up to 60 mph",
	"Freight, up to 45 mph",
	"Freight, up to 35 mph",
	"Special working",
)

private val TIME = Regex("""^\d\d:\d\d$""")
private val HEADCODE = Regex("""^\d[A-Z]\d\d$""")

fun trainType(headcode: String): String =
	if (HEADCODE.matches(headcode)) TRAIN_TYPES[headcode[0] - '0'] else "Not a standard headcode"

// The places the lines pass, from the south, as PLACE_ORDER in lib/tracker.js.
private val PLACES = listOf("Wellingborough", "Kettering", "Desborough", "Market Harborough", "Corby")

private fun minutesOf(time: String): Int = time.substringBefore(':').toInt() * 60 + time.substringAfter(':').take(2).toInt()

// Which way a train is going by its timetable, or null if that doesn't say. As
// bookedDirection in lib/tracker.js.
private fun bookedNorth(at: Map<String, String>): Boolean? {
	val times = PLACES.mapNotNull { at[it] }.map(::minutesOf)
	if (times.size < 2) return null
	return (times.last() - times.first()).mod(1440) < 720
}

private val ORDINALS = listOf("1st", "2nd")

class Board(segmentsJson: String) {
	// toHome: segments still to go before Desborough. Positive on the approach,
	// 0 there, negative once past.
	private class Segment(val id: String, val track: Track, val toHome: Int)

	private val segments = mutableListOf<Segment>()
	private val ids = HashSet<String>()
	private val occupied = HashMap<String, String>() // SEGxx -> headcode
	private var info: Map<String, TrainInfo> = emptyMap()

	init {
		val layout = JSONObject(segmentsJson)
		// SEG00, SEG01, ... are numbered in file order across all lines, as the
		// backend does. The line names are read straight from the text because
		// not every JSON parser keeps the order of an object's keys.
		val lines = Regex(""""([^"]+)"\s*:""").findAll(segmentsJson).map { it.groupValues[1] }
		var index = 0
		for (line in lines) {
			val lineSegments = layout.getJSONArray(line)
			val track = HOME_TRACKS[line]
			val homeIndex = if (track == null) -1 else (0 until lineSegments.length()).firstOrNull { i ->
				val berths = lineSegments.getJSONArray(i)
				(0 until berths.length()).any { berths.getString(it) == track.homeBerth }
			} ?: -1
			if (track != null && homeIndex >= 0) {
				for (i in 0 until lineSegments.length()) {
					val id = "SEG" + (index + i).toString().padStart(2, '0')
					segments += Segment(id, track, if (track.northbound) homeIndex - i else i - homeIndex)
					ids += id
				}
			}
			index += lineSegments.length()
		}
	}

	/** Takes one MQTT message. Returns true if it was a segment update. */
	@Synchronized
	fun apply(topic: String, payload: String): Boolean {
		val data = try {
			JSONObject(payload)
		} catch (e: JSONException) {
			return false
		}

		if (topic == INFO_TOPIC) {
			info = data.keys().asSequence().mapNotNull { headcode ->
				data.optJSONObject(headcode)?.let { headcode to it.toTrainInfo() }
			}.toMap()
			return false
		}

		for (id in data.keys()) {
			if (id !in ids) continue
			val trains = data.optJSONObject(id)?.optJSONArray("trains")
			if (trains != null && trains.length() > 0) occupied[id] = trains.get(0).toString()
			else occupied.remove(id)
		}
		return true
	}

	/** Trains passing now, then the closest ones still on their way, from either direction. */
	@Synchronized
	fun rows(): List<BoardRow> {
		val present = segments.filter { it.id in occupied }
		val passing = present.filter { it.toHome == 0 }
		val approaching = present.filter { it.toHome > 0 && comingThisWay(it) }.sortedBy { it.toHome }.take(ORDINALS.size)

		val rows = mutableListOf<BoardRow>()
		if (passing.isEmpty()) rows += BoardRow("Now", null, "No train passing", "")
		for (segment in passing) rows += row("Now", segment, "Passing", passing = true)
		if (approaching.isEmpty()) rows += BoardRow(ORDINALS[0], null, "No train approaching", "")
		approaching.forEachIndexed { n, segment -> rows += row(ORDINALS[n], segment, due(segment)) }
		return rows
	}

	// Corby trains share the fast lines south of Kettering, then turn off onto
	// the slow pair, so they never reach Desborough. The backend gives a train
	// a time past Desborough only if it is booked this way, so a train whose
	// schedule is known but has no such time is left off the approach.
	private fun comingThisWay(segment: Segment): Boolean {
		val train = info[occupied.getValue(segment.id)]
		return train?.to == null || !train.due.isNullOrEmpty()
	}

	private fun row(position: String, segment: Segment, status: String, passing: Boolean = false): BoardRow {
		val headcode = occupied.getValue(segment.id)
		val train = info[headcode]
		val service = if (train?.to != null) "${train.from} to ${train.to}" else null
		// A train on the wrong line shows the way it is booked, not the way the line runs.
		val north = train?.let { bookedNorth(it.at) } ?: segment.track.northbound
		return BoardRow(position, headcode, service ?: "${trainType(headcode)}, ${segment.track.name}", status, passing, if (north) "North" else "South")
	}

	// A train's time past Desborough when known, as a departure board would
	// give it, otherwise how many segments away it is.
	private fun due(segment: Segment): String {
		val train = info[occupied.getValue(segment.id)]
		val expected = train?.expected?.takeIf { it.isNotEmpty() }
		val due = train?.due?.takeIf { it.isNotEmpty() }
		return when {
			expected != null && (train?.late ?: 0) > 0 -> "Exp $expected"
			due != null -> "Due ${expected ?: due}"
			segment.toHome == 1 -> "1 segment"
			else -> "${segment.toHome} segments"
		}
	}
}

private fun JSONObject.text(name: String): String? = if (has(name) && !isNull(name)) get(name).toString() else null

private fun JSONObject.toTrainInfo() = TrainInfo(
	from = text("from"),
	to = text("to"),
	due = text("due"),
	expected = text("expected"),
	late = if (has("late") && !isNull("late")) optInt("late") else null,
	at = optJSONObject("at")?.let { at -> at.keys().asSequence().mapNotNull { place -> at.text(place)?.takeIf(TIME::matches)?.let { place to it } }.toMap() } ?: emptyMap(),
)

// --- Wording for the notification and widget ---

/** A row as one line of text. */
fun BoardRow.line(): String = listOf(position, train().orEmpty(), description, status).filter { it.isNotEmpty() }.joinToString("  ")

/** The headcode and which way it is going: "6D34 North". null for a "No train ..." row. */
fun BoardRow.train(): String? = headcode?.let { listOfNotNull(it, direction).joinToString(" ") }

/** The train that matters most right now: the one passing, else the next one due. */
fun List<BoardRow>.lead(): BoardRow? = firstOrNull { it.passing } ?: firstOrNull { it.headcode != null }

/** One line that sums up the board, for a notification title. */
fun List<BoardRow>.headline(): String {
	val row = lead() ?: return "No trains near Desborough"
	if (row.passing) return "${row.headcode} passing Desborough"
	val whenText = row.status.replaceFirstChar { it.lowercase() }
	return "Next: ${row.headcode}, $whenText" + if (whenText.contains("segment")) " away" else ""
}

/** A few characters for a status-bar chip: "Passing", a time, or a headcode. */
fun List<BoardRow>.chip(): String? {
	val row = lead() ?: return null
	if (row.passing) return "Passing"
	val time = row.status.substringAfter(' ', "")
	return if (time.contains(':')) time else row.headcode
}
