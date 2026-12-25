package io.github.aaronf.traintracker

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class BoardTest {
	// The real layout, so a regrouping of segments.json that moves Desborough
	// shows up here. Unit tests run from android/app.
	private fun board() = Board(File("../../web/segments.json").readText())

	private fun seg(id: String, headcode: String) = """{"$id": {"trains": ["$headcode"]}}"""

	@Test
	fun emptyBoardSaysSo() {
		assertEquals(
			listOf(
				BoardRow("Now", null, "No train passing", ""),
				BoardRow("1st", null, "No train approaching", ""),
			),
			board().rows(),
		)
		assertEquals("No trains near Desborough", board().rows().headline())
	}

	@Test
	fun approachingTrainShowsItsServiceAndDueTime() {
		// A real capture: 1D61 northbound three segments short of Desborough,
		// 1H50 southbound and long past it.
		val board = board()
		assertTrue(board.apply("trains/segments/line_1", seg("SEG07", "1D61")))
		assertTrue(board.apply("trains/segments/line_2", seg("SEG16", "1H50")))
		assertFalse(
			board.apply(
				"trains/info",
				"""{"1D61": {"from": "London St Pancras", "to": "Nottingham", "due": "18:01", "expected": "18:01", "late": 0},
				    "1H50": {"from": "Corby", "to": "London St Pancras", "late": 0}}""",
			),
		)

		val rows = board.rows()
		assertEquals(
			listOf(
				BoardRow("Now", null, "No train passing", ""),
				BoardRow("1st", "1D61", "London St Pancras to Nottingham", "Due 18:01", direction = "North"),
			),
			rows,
		)
		assertEquals("Next: 1D61, due 18:01", rows.headline())
		assertEquals("18:01", rows.chip())
	}

	@Test
	fun lateTrainShowsItsExpectedTime() {
		val board = board()
		board.apply("trains/segments/line_1", seg("SEG07", "1D61"))
		board.apply("trains/info", """{"1D61": {"from": "A", "to": "B", "due": "18:01", "expected": "18:05", "late": 4}}""")
		assertEquals("Exp 18:05", board.rows().last().status)
	}

	@Test
	fun passingTrainsComeFirstFromEitherDirection() {
		val board = board()
		board.apply("trains/segments/line_1", """{"SEG10": {"trains": ["1D61"]}, "SEG09": {"trains": ["6M21"]}}""")
		// Line 2 runs southbound, so a higher index is still on its way.
		board.apply("trains/segments/line_2", """{"SEG24": {"trains": ["1C55"]}, "SEG27": {"trains": ["2L10"]}}""")

		val rows = board.rows()
		assertEquals(listOf("Now", "Now", "1st", "2nd"), rows.map { it.position })
		assertEquals(listOf("1D61", "1C55", "6M21", "2L10"), rows.map { it.headcode })
		assertEquals(listOf("Passing", "Passing", "1 segment", "3 segments"), rows.map { it.status })
		// With no schedule the row falls back to the class of train and its line.
		assertEquals("Freight, up to 60 mph, Down Fast", rows[2].description)
		assertEquals("1D61 passing Desborough", rows.headline())
		assertEquals("Passing", rows.chip())
	}

	@Test
	fun corbyTrainOnTheFastLineIsNotApproaching() {
		// 1M19 is on the Down Fast south of Kettering but booked to Corby, so
		// its schedule is known and has no time past Desborough. 6M21 behind it
		// has no schedule at all and still counts.
		val board = board()
		board.apply("trains/segments/line_1", """{"SEG05": {"trains": ["1M19"]}, "SEG03": {"trains": ["6M21"]}}""")
		board.apply("trains/info", """{"1M19": {"from": "London St Pancras", "to": "Corby", "late": 0}}""")

		val rows = board.rows()
		assertEquals(listOf("Now", "1st"), rows.map { it.position })
		assertEquals("6M21", rows.last().headcode)
	}

	@Test
	fun rowsSayWhichWayTheTrainIsHeading() {
		// 1C55 is on the Up Fast, so southbound. 6M21 is on it too, but booked
		// from Kettering to Market Harborough: wrong line, still northbound.
		val board = board()
		board.apply("trains/segments/line_1", seg("SEG10", "1D61"))
		board.apply("trains/segments/line_2", """{"SEG26": {"trains": ["1C55"]}, "SEG27": {"trains": ["6M21"]}}""")
		board.apply("trains/info", """{"6M21": {"from": "A", "to": "B", "due": "00:05", "at": {"Kettering": "23:58", "Market Harborough": "00:12"}}}""")

		val rows = board.rows()
		assertEquals(listOf("North", "South", "North"), rows.map { it.direction })
		assertEquals("1D61 North", rows[0].train())
		assertEquals("Now  1D61 North  Express passenger, Down Fast  Passing", rows[0].line())
		assertEquals("Now  No train passing", BoardRow("Now", null, "No train passing", "").line())
	}

	@Test
	fun clearedSegmentLeavesTheBoard() {
		val board = board()
		board.apply("trains/segments/line_1", seg("SEG09", "6M21"))
		board.apply("trains/segments/line_1", """{"SEG09": {"trains": []}}""")
		assertEquals("No train approaching", board.rows().last().description)
	}

	@Test
	fun linesThatMissDesboroughAndBadPayloadsAreIgnored() {
		val board = board()
		board.apply("trains/segments/line_3", seg("SEG40", "1H52"))
		assertFalse(board.apply("trains/segments/line_1", "not json"))
		assertEquals(2, board.rows().size)
		assertEquals("Next: 6M21, 2 segments away", listOf(BoardRow("1st", "6M21", "x", "2 segments")).headline())
	}
}
