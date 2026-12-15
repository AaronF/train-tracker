import Foundation

// The Desborough board, ported from android/.../Board.kt, which is itself a
// port of web/assets/src/js/main.js. Keep the three in step: the rows, their
// wording and the order here match the web UI.

let infoTopic = "trains/info"

/// What the backend knows about a train (the trains/info topic).
struct TrainInfo: Equatable, Sendable {
	var from: String?
	var to: String?
	var due: String?
	var expected: String?
	var late: Int?
}

/// One line of the board. `headcode` is nil for a "No train ..." row.
struct BoardRow: Equatable, Sendable {
	var position: String
	var headcode: String?
	var description: String
	var status: String
	var passing = false

	init(_ position: String, _ headcode: String?, _ description: String, _ status: String, passing: Bool = false) {
		self.position = position
		self.headcode = headcode
		self.description = description
		self.status = status
		self.passing = passing
	}
}

// The tracks that pass Desborough, from ROUTES in lib/tracker.js: the line's name,
// whether it runs northbound (segments.json lists every line from its southern
// end), and the signal berth that holds Desborough.
private struct Track {
	let line: String
	let name: String
	let northbound: Bool
	let homeBerth: String
}

private let homeTracks = [
	Track(line: "line_1", name: "Down Fast", northbound: true, homeBerth: "0195"),
	Track(line: "line_2", name: "Up Fast", northbound: false, homeBerth: "0194"),
]

/// Only the lines that pass Desborough, plus the train details: the board needs no more.
let boardTopics: [String] = homeTracks.map { "trains/segments/\($0.line)" } + [infoTopic]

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

struct Board: Sendable {
	// toHome: segments still to go before Desborough. Positive on the approach,
	// 0 there, negative once past.
	private struct Segment: Sendable {
		let id: String
		let line: String
		let toHome: Int
	}

	enum LayoutError: Error {
		case notAnObject
	}

	private var segments: [Segment] = []
	private var ids: Set<String> = []
	private var occupied: [String: String] = [:] // SEGxx -> headcode
	private var info: [String: TrainInfo] = [:]

	init(segmentsJSON: String) throws {
		guard let layout = try JSONSerialization.jsonObject(with: Data(segmentsJSON.utf8)) as? [String: [[String]]] else {
			throw LayoutError.notAnObject
		}
		// SEG00, SEG01, ... are numbered in file order across all lines, as the
		// backend does. The line names are read straight from the text because
		// a parsed JSON object does not keep the order of its keys.
		let lines = segmentsJSON.matches(of: #/"([^"]+)"\s*:/#).map { String($0.1) }
		var index = 0
		for line in lines {
			guard let lineSegments = layout[line] else { continue }
			if let track = homeTracks.first(where: { $0.line == line }),
			   let homeIndex = lineSegments.firstIndex(where: { $0.contains(track.homeBerth) }) {
				for i in lineSegments.indices {
					let id = "SEG" + String(format: "%02d", index + i)
					segments.append(Segment(id: id, line: track.name, toHome: track.northbound ? homeIndex - i : i - homeIndex))
					ids.insert(id)
				}
			}
			index += lineSegments.count
		}
	}

	/// Takes one MQTT message. Returns true if it was a segment update.
	@discardableResult
	mutating func apply(topic: String, payload: String) -> Bool {
		guard let data = try? JSONSerialization.jsonObject(with: Data(payload.utf8)) as? [String: Any] else {
			return false
		}

		if topic == infoTopic {
			info = data.compactMapValues { ($0 as? [String: Any]).map(TrainInfo.init(json:)) }
			return false
		}

		for (id, value) in data where ids.contains(id) {
			if let trains = (value as? [String: Any])?["trains"] as? [Any], let first = trains.first {
				occupied[id] = "\(first)"
			} else {
				occupied[id] = nil
			}
		}
		return true
	}

	/// Trains passing now, then the closest ones still on their way, from either direction.
	func rows() -> [BoardRow] {
		let present = segments.filter { occupied[$0.id] != nil }
		let passing = present.filter { $0.toHome == 0 }
		// Swift's sort is not stable, so ties keep their file order by hand.
		let approaching = present.enumerated()
			.filter { $0.element.toHome > 0 && comingThisWay($0.element) }
			.sorted { ($0.element.toHome, $0.offset) < ($1.element.toHome, $1.offset) }
			.prefix(ordinals.count)
			.map(\.element)

		var rows: [BoardRow] = []
		if passing.isEmpty { rows.append(BoardRow("Now", nil, "No train passing", "")) }
		for segment in passing { rows.append(row("Now", segment, "Passing", passing: true)) }
		if approaching.isEmpty { rows.append(BoardRow(ordinals[0], nil, "No train approaching", "")) }
		for (n, segment) in approaching.enumerated() { rows.append(row(ordinals[n], segment, due(segment))) }
		return rows
	}

	// Corby trains share the fast lines south of Kettering, then turn off onto
	// the slow pair, so they never reach Desborough. The backend gives a train
	// a time past Desborough only if it is booked this way, so a train whose
	// schedule is known but has no such time is left off the approach.
	private func comingThisWay(_ segment: Segment) -> Bool {
		let train = info[occupied[segment.id] ?? ""]
		return train?.to == nil || !(train?.due ?? "").isEmpty
	}

	private func row(_ position: String, _ segment: Segment, _ status: String, passing: Bool = false) -> BoardRow {
		let headcode = occupied[segment.id] ?? ""
		let train = info[headcode]
		let service = train?.to.map { "\(train?.from ?? "null") to \($0)" }
		return BoardRow(position, headcode, service ?? "\(trainType(headcode)), \(segment.line)", status, passing: passing)
	}

	// A train's time past Desborough when known, as a departure board would
	// give it, otherwise how many segments away it is.
	private func due(_ segment: Segment) -> String {
		let train = info[occupied[segment.id] ?? ""]
		let expected = train?.expected.flatMap { $0.isEmpty ? nil : $0 }
		let due = train?.due.flatMap { $0.isEmpty ? nil : $0 }
		if let expected, (train?.late ?? 0) > 0 { return "Exp \(expected)" }
		if let due { return "Due \(expected ?? due)" }
		return segment.toHome == 1 ? "1 segment" : "\(segment.toHome) segments"
	}
}

private extension TrainInfo {
	init(json: [String: Any]) {
		func text(_ name: String) -> String? {
			guard let value = json[name], !(value is NSNull) else { return nil }
			return "\(value)"
		}
		from = text("from")
		to = text("to")
		due = text("due")
		expected = text("expected")
		// A number, or a number sent as text; anything else that isn't null counts as 0.
		late = json["late"].flatMap { value -> Int? in
			if value is NSNull { return nil }
			return (value as? NSNumber)?.intValue ?? Int("\(value)") ?? 0
		}
	}
}

// --- Wording for the menu bar and the board ---

extension BoardRow {
	/// A row as one line of text.
	func line() -> String {
		[position, headcode ?? "", description, status].filter { !$0.isEmpty }.joined(separator: "  ")
	}
}

extension [BoardRow] {
	/// The train that matters most right now: the one passing, else the next one due.
	func lead() -> BoardRow? {
		first { $0.passing } ?? first { $0.headcode != nil }
	}

	/// One line that sums up the board.
	func headline() -> String {
		guard let row = lead(), let headcode = row.headcode else { return "No trains near Desborough" }
		if row.passing { return "\(headcode) passing Desborough" }
		let whenText = row.status.prefix(1).lowercased() + row.status.dropFirst()
		return "Next: \(headcode), \(whenText)" + (whenText.contains("segment") ? " away" : "")
	}

	/// A few characters for the menu bar: "Passing", a time, or a headcode.
	func chip() -> String? {
		guard let row = lead() else { return nil }
		if row.passing { return "Passing" }
		let time = row.status.firstIndex(of: " ").map { String(row.status[row.status.index(after: $0)...]) } ?? ""
		return time.contains(":") ? time : row.headcode
	}
}
