import Foundation

// The departure board for one place, drawn from the server's get_trains_now
// (mcp_server.py). The server works out where each train is and when it is due
// at the place; the choice of rows, their order and their wording are done
// here, and match the web UI (web/assets/src/js/main.js) and the Android app
// (Board.kt), which show the same board for Desborough. Keep them in step.

/// One train, as get_trains_now describes it.
struct Train: Equatable, Sendable, Decodable {
	var headcode: String
	var line: String?
	/// The way it is booked to go: "northbound" or "southbound".
	var direction: String?
	var from: String?
	var to: String?
	/// Booked and expected times at the board's place, HH:MM.
	var due: String?
	var expected: String?
	var late: Int?
	/// Signal sections still to go to the board's place. 0 is there now; nil is not heading there.
	var segmentsToGo: Int?
	/// Whether it stops there. nil if its timetable isn't known.
	var callsHere: Bool?

	enum CodingKeys: String, CodingKey {
		case headcode, line, direction, from, to, due, expected, late
		case segmentsToGo = "segments_to_go"
		case callsHere = "calls_here"
	}
}

/// One line of the board. `headcode` is nil for a "No train ..." row.
struct BoardRow: Equatable, Sendable {
	var position: String
	var headcode: String?
	var description: String
	var status: String
	/// At the place now, passing or calling.
	var passing = false
	/// "North" or "South". nil if the server didn't say.
	var direction: String?

	init(_ position: String, _ headcode: String?, _ description: String, _ status: String, passing: Bool = false, direction: String? = nil) {
		self.position = position
		self.headcode = headcode
		self.description = description
		self.status = status
		self.passing = passing
		self.direction = direction
	}
}

// The first digit of a headcode is the class of train.
private let trainTypes = [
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
]

func trainType(_ headcode: String) -> String {
	let c = Array(headcode.utf8)
	let digit = { (byte: UInt8) in (UInt8(ascii: "0")...UInt8(ascii: "9")).contains(byte) }
	guard c.count == 4, digit(c[0]), (UInt8(ascii: "A")...UInt8(ascii: "Z")).contains(c[1]), digit(c[2]), digit(c[3]) else {
		return "Not a standard headcode"
	}
	return trainTypes[Int(c[0] - UInt8(ascii: "0"))]
}

private let ordinals = ["1st", "2nd"]
private let headings = ["northbound": "North", "southbound": "South"]

/// What get_trains_now answers.
struct Board: Equatable, Sendable, Decodable {
	var place: String
	/// False when the tracker has stopped and these are the last positions it sent.
	var live: Bool
	var trains: [Train]

	/// Trains there now, then the closest ones still on their way, from either direction.
	func rows() -> [BoardRow] {
		let here = trains.filter { $0.segmentsToGo == 0 }
		// Swift's sort is not promised to be stable, so ties keep their order by hand.
		let approaching = trains.enumerated()
			.filter { ($0.element.segmentsToGo ?? 0) > 0 }
			.sorted { ($0.element.segmentsToGo!, $0.offset) < ($1.element.segmentsToGo!, $1.offset) }
			.prefix(ordinals.count)
			.map(\.element)

		var rows: [BoardRow] = []
		if here.isEmpty { rows.append(BoardRow("Now", nil, "No train passing", "")) }
		for train in here { rows.append(row("Now", train, train.callsHere == true ? "Calling" : "Passing", passing: true)) }
		if approaching.isEmpty { rows.append(BoardRow(ordinals[0], nil, "No train approaching", "")) }
		for (n, train) in approaching.enumerated() { rows.append(row(ordinals[n], train, when(train))) }
		return rows
	}

	private func row(_ position: String, _ train: Train, _ status: String, passing: Bool = false) -> BoardRow {
		let service = train.to.map { to in train.from.map { "\($0) to \(to)" } ?? "To \(to)" }
		let kind = [trainType(train.headcode), train.line].compactMap(\.self).joined(separator: ", ")
		return BoardRow(position, train.headcode, service ?? kind, status, passing: passing, direction: train.direction.flatMap { headings[$0] })
	}

	// A train's time at the place when known, as a departure board would give
	// it, otherwise how many segments away it is.
	private func when(_ train: Train) -> String {
		if let expected = train.expected, (train.late ?? 0) > 0 { return "Exp \(expected)" }
		if let due = train.due { return "Due \(train.expected ?? due)" }
		let segments = train.segmentsToGo ?? 0
		return segments == 1 ? "1 segment" : "\(segments) segments"
	}
}

// --- Wording for the menu bar and the board ---

extension [BoardRow] {
	/// The train that matters most right now: the one there, else the next one due.
	func lead() -> BoardRow? {
		first { $0.passing } ?? first { $0.headcode != nil }
	}

	/// One line that sums up the board.
	func headline(at place: Place) -> String {
		guard let row = lead(), let headcode = row.headcode else { return "No trains near \(place.rawValue)" }
		if row.passing { return "\(headcode) \(row.status == "Calling" ? "calling at" : "passing") \(place.rawValue)" }
		let whenText = row.status.prefix(1).lowercased() + row.status.dropFirst()
		return "Next: \(headcode), \(whenText)" + (whenText.contains("segment") ? " away" : "")
	}

	/// A few characters for the menu bar: "Passing", "Calling", a time, or a headcode.
	func chip() -> String? {
		guard let row = lead() else { return nil }
		if row.passing { return row.status }
		let time = row.status.firstIndex(of: " ").map { String(row.status[row.status.index(after: $0)...]) } ?? ""
		return time.contains(":") ? time : row.headcode
	}
}
