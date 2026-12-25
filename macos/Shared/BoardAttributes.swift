import ActivityKit

/// How good the board's information is right now.
enum Link: String, Codable, Hashable, Sendable {
	/// Hardly trying: there is no internet, or the tracker is out of reach.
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
		/// "North" or "South". nil from a version before it was shown.
		var direction: String?
		var description: String
		var status: String
		var passing: Bool
	}

	struct ContentState: Codable, Hashable, Sendable {
		/// Whose board it is, as that can change. nil from a version before it could.
		var station: String?
		var link: Link
		var rows: [Row]
		/// A few characters for the menu bar: "Passing", "Calling", a time, or a headcode.
		var chip: String?
		/// A train is there now.
		var passing: Bool
		/// The board in one sentence, for VoiceOver.
		var headline: String
		/// What is wrong, when the board is not live.
		var status: String
	}

	/// Whose board it was when it went up.
	var station: String
}
