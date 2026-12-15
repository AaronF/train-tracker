import Foundation
import Testing
@testable import Board

// Ported from android/.../BoardTest.kt. Keep the two in step.

// The real layout, so a regrouping of segments.json that moves Desborough
// shows up here.
private func board() throws -> Board {
	let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appending(path: "../../web/segments.json")
	return try Board(segmentsJSON: String(contentsOf: file, encoding: .utf8))
}

private func seg(_ id: String, _ headcode: String) -> String {
	#"{"\#(id)": {"trains": ["\#(headcode)"]}}"#
}

@Test func emptyBoardSaysSo() throws {
	#expect(try board().rows() == [
		BoardRow("Now", nil, "No train passing", ""),
		BoardRow("1st", nil, "No train approaching", ""),
	])
	#expect(try board().rows().headline() == "No trains near Desborough")
	#expect(try board().rows().chip() == nil)
}

@Test func approachingTrainShowsItsServiceAndDueTime() throws {
	// A real capture: 1D61 northbound three segments short of Desborough,
	// 1H50 southbound and long past it.
	var board = try board()
	let northbound = board.apply(topic: "trains/segments/line_1", payload: seg("SEG07", "1D61"))
	let southbound = board.apply(topic: "trains/segments/line_2", payload: seg("SEG16", "1H50"))
	let details = board.apply(
		topic: "trains/info",
		payload: #"""
		{"1D61": {"from": "London St Pancras", "to": "Nottingham", "due": "18:01", "expected": "18:01", "late": 0},
		 "1H50": {"from": "Corby", "to": "London St Pancras", "late": 0}}
		"""#
	)
	#expect(northbound && southbound)
	#expect(!details)

	let rows = board.rows()
	#expect(rows == [
		BoardRow("Now", nil, "No train passing", ""),
		BoardRow("1st", "1D61", "London St Pancras to Nottingham", "Due 18:01"),
	])
	#expect(rows.headline() == "Next: 1D61, due 18:01")
	#expect(rows.chip() == "18:01")
}

@Test func lateTrainShowsItsExpectedTime() throws {
	var board = try board()
	board.apply(topic: "trains/segments/line_1", payload: seg("SEG07", "1D61"))
	board.apply(topic: "trains/info", payload: #"{"1D61": {"from": "A", "to": "B", "due": "18:01", "expected": "18:05", "late": 4}}"#)
	#expect(board.rows().last?.status == "Exp 18:05")
}

@Test func passingTrainsComeFirstFromEitherDirection() throws {
	var board = try board()
	board.apply(topic: "trains/segments/line_1", payload: #"{"SEG10": {"trains": ["1D61"]}, "SEG09": {"trains": ["6M21"]}}"#)
	// Line 2 runs southbound, so a higher index is still on its way.
	board.apply(topic: "trains/segments/line_2", payload: #"{"SEG24": {"trains": ["1C55"]}, "SEG27": {"trains": ["2L10"]}}"#)

	let rows = board.rows()
	#expect(rows.map(\.position) == ["Now", "Now", "1st", "2nd"])
	#expect(rows.map(\.headcode) == ["1D61", "1C55", "6M21", "2L10"])
	#expect(rows.map(\.status) == ["Passing", "Passing", "1 segment", "3 segments"])
	// With no schedule the row falls back to the class of train and its line.
	#expect(rows[2].description == "Freight, up to 60 mph, Down Fast")
	#expect(rows.headline() == "1D61 passing Desborough")
	#expect(rows.chip() == "Passing")
	#expect(rows[2].line() == "1st  6M21  Freight, up to 60 mph, Down Fast  1 segment")
}

@Test func corbyTrainOnTheFastLineIsNotApproaching() throws {
	// 1M19 is on the Down Fast south of Kettering but booked to Corby, so
	// its schedule is known and has no time past Desborough. 6M21 behind it
	// has no schedule at all and still counts.
	var board = try board()
	board.apply(topic: "trains/segments/line_1", payload: #"{"SEG05": {"trains": ["1M19"]}, "SEG03": {"trains": ["6M21"]}}"#)
	board.apply(topic: "trains/info", payload: #"{"1M19": {"from": "London St Pancras", "to": "Corby", "late": 0}}"#)

	let rows = board.rows()
	#expect(rows.map(\.position) == ["Now", "1st"])
	#expect(rows.last?.headcode == "6M21")
}

@Test func clearedSegmentLeavesTheBoard() throws {
	var board = try board()
	board.apply(topic: "trains/segments/line_1", payload: seg("SEG09", "6M21"))
	board.apply(topic: "trains/segments/line_1", payload: #"{"SEG09": {"trains": []}}"#)
	#expect(board.rows().last?.description == "No train approaching")
}

@Test func linesThatMissDesboroughAndBadPayloadsAreIgnored() throws {
	var board = try board()
	board.apply(topic: "trains/segments/line_3", payload: seg("SEG40", "1H52"))
	let taken = board.apply(topic: "trains/segments/line_1", payload: "not json")
	#expect(!taken)
	#expect(board.rows().count == 2)
	#expect([BoardRow("1st", "6M21", "x", "2 segments")].headline() == "Next: 6M21, 2 segments away")
}

@Test func trainTypeComesFromTheFirstDigit() {
	#expect(trainType("1D61") == "Express passenger")
	#expect(trainType("0Z99") == "Light locomotive")
	#expect(trainType("X096") == "Not a standard headcode")
	#expect(trainType("1d61") == "Not a standard headcode")
}

@Test func boardListensOnlyToTheFastLinesAndTrainDetails() {
	#expect(boardTopics == ["trains/segments/line_1", "trains/segments/line_2", "trains/info"])
}
