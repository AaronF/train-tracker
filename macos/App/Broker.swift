import Foundation

/// Where the MQTT broker is and how to log in to it, as entered in the app's
/// Settings and kept in the app's preferences.
///
/// The password is there too, not in the keychain. The app is signed to run
/// on this Mac only, so to the keychain every build is a stranger: macOS asked
/// for the Mac's password each time the app read its own item. The broker's
/// login is no great secret either: the web UI hands it to every browser.
struct Broker: Equatable, Sendable {
	var host = ""
	var port: UInt16 = 1883
	var username = ""
	var password = ""

	static func load(defaults: UserDefaults = .standard) -> Broker {
		var broker = Broker()
		broker.host = defaults.string(forKey: "MQTTHost") ?? ""
		if let port = UInt16(exactly: defaults.integer(forKey: "MQTTPort")), port > 0 { broker.port = port }
		broker.username = defaults.string(forKey: "MQTTUsername") ?? ""
		broker.password = defaults.string(forKey: "MQTTPassword") ?? ""
		return broker
	}

	func save(defaults: UserDefaults = .standard) {
		defaults.set(host, forKey: "MQTTHost")
		defaults.set(Int(port), forKey: "MQTTPort")
		defaults.set(username, forKey: "MQTTUsername")
		defaults.set(password, forKey: "MQTTPassword")
	}
}
