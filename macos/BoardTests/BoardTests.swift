import Foundation
import Testing
@testable import Board

// The rows and wording match android/.../BoardTest.kt. Which trains are heading
// for a place, and their times there, are the server's work: tests/test_mcp.py.

private func board(_ trains: Train...) -> Board {
	Board(place: "Desborough", live: true, trains: trains)
}

@Test func emptyBoardSaysSo() {
	let rows = board().rows()
	#expect(rows == [
		BoardRow("Now", nil, "No train passing", ""),
		BoardRow("1st", nil, "No train approaching", ""),
	])
	#expect(rows.headline(at: .desborough) == "No trains near Desborough")
	#expect(rows.headline(at: .marketHarborough) == "No trains near Market Harborough")
	#expect(rows.chip() == nil)
}

@Test func approachingTrainShowsItsServiceAndDueTime() {
	let rows = board(
		Train(headcode: "1D61", from: "London St Pancras", to: "Nottingham", due: "18:01", expected: "18:01", late: 0, segmentsToGo: 3),
		Train(headcode: "1H50", from: "Corby", to: "London St Pancras", late: 0)
	).rows()
	#expect(rows == [
		BoardRow("Now", nil, "No train passing", ""),
		BoardRow("1st", "1D61", "London St Pancras to Nottingham", "Due 18:01"),
	])
	#expect(rows.headline(at: .desborough) == "Next: 1D61, due 18:01")
	#expect(rows.chip() == "18:01")
}

@Test func lateTrainShowsItsExpectedTimeAndAnEarlyOneIsDueThen() {
	#expect(board(Train(headcode: "1D61", to: "B", due: "18:01", expected: "18:05", late: 4, segmentsToGo: 3)).rows().last?.status == "Exp 18:05")
	#expect(board(Train(headcode: "1D61", to: "B", due: "18:01", expected: "17:59", late: -2, segmentsToGo: 3)).rows().last?.status == "Due 17:59")
	#expect(board(Train(headcode: "1D61", to: "B", due: "18:01", segmentsToGo: 3)).rows().last?.status == "Due 18:01")
}

@Test func trainsThereComeFirstThenTheTwoClosest() {
	let rows = board(
		Train(headcode: "4F36", segmentsToGo: 5),
		Train(headcode: "6M21", line: "Down Fast", segmentsToGo: 1),
		Train(headcode: "1D61", segmentsToGo: 0),
		Train(headcode: "1C55", segmentsToGo: 0),
		Train(headcode: "2L10", segmentsToGo: 3)
	).rows()
	#expect(rows.map(\.position) == ["Now", "Now", "1st", "2nd"])
	#expect(rows.map(\.headcode) == ["1D61", "1C55", "6M21", "2L10"])
	#expect(rows.map(\.status) == ["Passing", "Passing", "1 segment", "3 segments"])
	// With no schedule the row falls back to the class of train and its line.
	#expect(rows[2].description == "Freight, up to 60 mph, Down Fast")
	#expect(rows.headline(at: .desborough) == "1D61 passing Desborough")
	#expect(rows.chip() == "Passing")
	#expect(Array(rows[2...]).headline(at: .desborough) == "Next: 6M21, 1 segment away")
	#expect(Array(rows[2...]).chip() == "6M21")
}

@Test func aTrainStoppedAtAStationIsCalling() {
	let rows = board(Train(headcode: "1Y65", to: "Corby", segmentsToGo: 0, callsHere: true)).rows()
	#expect(rows[0] == BoardRow("Now", "1Y65", "To Corby", "Calling", passing: true))
	#expect(rows.headline(at: .kettering) == "1Y65 calling at Kettering")
	#expect(rows.chip() == "Calling")
	#expect(board(Train(headcode: "1D20", segmentsToGo: 0, callsHere: false)).rows()[0].status == "Passing")
}

@Test func trainTypeComesFromTheFirstDigit() {
	#expect(trainType("1D61") == "Express passenger")
	#expect(trainType("0Z99") == "Light locomotive")
	#expect(trainType("X096") == "Not a standard headcode")
	#expect(trainType("1d61") == "Not a standard headcode")
}

@Test func aRowSaysWhichWayTheTrainIsHeading() {
	let rows = board(
		Train(headcode: "6D34", direction: "northbound", segmentsToGo: 0),
		Train(headcode: "1C32", direction: "southbound", segmentsToGo: 4),
		Train(headcode: "1F25", segmentsToGo: 9)
	).rows()
	#expect(rows.map(\.direction) == ["North", "South", nil])
}

@Test func theDirectionIsReadFromTheServersAnswer() throws {
	let answer = #"{"place": "Desborough", "live": true, "trains": [{"headcode": "6D34", "direction": "northbound", "segments_to_go": 0}]}"#
	let board = try JSONDecoder().decode(Board.self, from: Data(answer.utf8))
	#expect(board.rows()[0] == BoardRow("Now", "6D34", "Freight, up to 60 mph", "Passing", passing: true, direction: "North"))
}
