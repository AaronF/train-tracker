import CoreLocation
import os

private let log = Logger(subsystem: "io.github.aaronf.traintracker.mac", category: "location")

/// Finds which of the tracker's places this Mac is closest to.
///
/// It asks macOS for one rough fix at a time, when the app starts, the Mac
/// wakes or the network changes: a Mac doesn't move otherwise. The position
/// itself is used here and forgotten. Only the place's name is kept, and it is
/// all the server is ever told.
@MainActor
final class NearestPlace: NSObject, @MainActor CLLocationManagerDelegate {
	enum State: Equatable {
		case looking
		case found(Place, miles: Double)
		/// Location is turned off for the app, or for the whole Mac.
		case denied
		/// macOS couldn't work out where the Mac is.
		case unknown
	}

	private(set) var state = State.looking
	private let manager = CLLocationManager()
	private let onChange: () -> Void
	private var wanted = false

	init(onChange: @escaping () -> Void) {
		self.onChange = onChange
		super.init()
		manager.delegate = self
		manager.desiredAccuracy = kCLLocationAccuracyKilometer
	}

	/// Looks once. Asks for permission first if macOS has never been told.
	func look() {
		wanted = true
		switch manager.authorizationStatus {
		case .notDetermined: manager.requestWhenInUseAuthorization()
		case .denied, .restricted: set(.denied)
		default: manager.requestLocation()
		}
	}

	func stop() {
		wanted = false
		manager.stopUpdatingLocation()
	}

	private func set(_ new: State) {
		guard wanted, new != state else { return }
		state = new
		onChange()
	}

	// Also called once as soon as the manager is made.
	func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
		guard wanted, manager.authorizationStatus != .notDetermined else { return }
		look()
	}

	func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
		guard let here = locations.last?.coordinate else { return }
		let (place, miles) = Place.nearest(latitude: here.latitude, longitude: here.longitude)
		log.notice("nearest place: \(place.rawValue, privacy: .public)")
		set(.found(place, miles: miles.rounded()))
	}

	func locationManager(_ manager: CLLocationManager, didFailWithError error: any Error) {
		log.notice("no location: \(error.localizedDescription, privacy: .public)")
		if manager.authorizationStatus == .denied || (error as? CLError)?.code == .denied { return set(.denied) }
		// A place found earlier is a better guess than none.
		if case .found = state { return }
		set(.unknown)
	}
}
