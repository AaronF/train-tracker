import Foundation
import Testing
@testable import Board

private func repoFile(_ path: String) throws -> Data {
	try Data(contentsOf: URL(fileURLWithPath: #filePath).deletingLastPathComponent().appending(path: "../../\(path)"))
}

@Test func placesMatchTheMap() throws {
	struct Map: Decodable { var places: [String: [Double]] }
	let places = try JSONDecoder().decode(Map.self, from: repoFile("web/map_route.json")).places
	#expect(Set(places.keys) == Set(Place.allCases.map(\.rawValue)))
	for place in Place.allCases {
		#expect(places[place.rawValue] == [place.latitude, place.longitude])
	}
}

@Test func theNearestPlaceIsFound() {
	for place in Place.allCases {
		let found = Place.nearest(latitude: place.latitude, longitude: place.longitude)
		#expect(found.place == place && found.miles < 0.01)
	}
	#expect(Place.nearest(latitude: 52.41, longitude: -0.73).place == .kettering)
	#expect(Place.nearest(latitude: 52.4603, longitude: -0.8).place == .desborough) // north of the town
	// A long way off it is still whichever is closest.
	let london = Place.nearest(latitude: 51.5316, longitude: -0.1262)
	#expect(london.place == .wellingborough && (55...62).contains(london.miles))
	#expect(Place.nearest(latitude: 52.6369, longitude: -1.1398).place == .marketHarborough) // Leicester
}
