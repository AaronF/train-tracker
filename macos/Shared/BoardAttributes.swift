import ActivityKit

/// How good the board's information is right now.
enum Link: String, Codable, Hashable, Sendable {
	/// Not trying: the broker can't be reached from here.
	case idle
	case connecting
	case live
	/// Connected, but the tracker has stopped sending.
	case stale
	case offline
}

/// What the app hands to the Live Activity. The activity can't use the network,
/// so everything it draws has to be in here (4 KB at most).
struct BoardAttributes: ActivityAttributes {
	struct Row: Codable, Hashable, Sendable {
		var position: String
		/// nil for a "No train ..." row.
		var headcode: String?
		var description: String
		var status: String
		var passing: Bool
	}

	struct ContentState: Codable, Hashable, Sendable {
		var link: Link
		var rows: [Row]
		/// A few characters for the menu bar: "Passing", a time, or a headcode.
		var chip: String?
		/// A train is passing Desborough now.
		var passing: Bool
		/// The board in one sentence, for VoiceOver.
		var headline: String
		/// What is wrong, when the board is not live.
		var status: String
	}

	var station: String
}
