import Foundation

/// The places the tracker watches, south to north. Each can have the board.
/// The names are the server's (PLACE_ORDER in passing_log.py) and the
/// positions are those in web/map_route.json. A test checks both.
enum Place: String, CaseIterable, Sendable {
	case wellingborough = "Wellingborough"
	case kettering = "Kettering"
	case desborough = "Desborough"
	case marketHarborough = "Market Harborough"
	case corby = "Corby"

	/// Shown until the Mac's own position is known, or if it never is.
	static let home = Place.desborough

	var latitude: Double { position.0 }
	var longitude: Double { position.1 }

	private var position: (Double, Double) {
		switch self {
		case .wellingborough: (52.30376, -0.67644)
		case .kettering: (52.39346, -0.73225)
		case .desborough: (52.44459, -0.81036)
		case .marketHarborough: (52.48024, -0.90917)
		case .corby: (52.48885, -0.68841)
		}
	}

	/// The place closest to a position, and how far off it is in miles.
	static func nearest(latitude: Double, longitude: Double) -> (place: Place, miles: Double) {
		let distances = allCases.map { ($0, $0.miles(latitude: latitude, longitude: longitude)) }
		let closest = distances.min { $0.1 < $1.1 }!
		return (closest.0, closest.1)
	}

	/// As the crow flies (the haversine formula).
	private func miles(latitude: Double, longitude: Double) -> Double {
		let radians = Double.pi / 180
		let north = (latitude - self.latitude) * radians
		let east = (longitude - self.longitude) * radians
		let a = pow(sin(north / 2), 2) + cos(latitude * radians) * cos(self.latitude * radians) * pow(sin(east / 2), 2)
		return 2 * 3958.8 * asin(min(1, sqrt(a)))
	}
}
