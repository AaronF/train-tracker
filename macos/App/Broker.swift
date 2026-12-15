import Foundation

/// Where the MQTT broker is. Config/embed.sh reads it from the repo's .env at
/// build time and puts it in the app as Broker.plist, so the app should not be
/// shared.
struct Broker: Equatable, Sendable {
	var host = ""
	var port: UInt16 = 1883
	var username = ""
	var password = ""

	/// `defaults write io.github.aaronf.traintracker.mac MQTTHost ...` (or
	/// `-MQTTHost ...` on the command line) points the app at another address
	/// without a rebuild. MQTTPort does the same for the port.
	static func load(bundle: Bundle = .main, defaults: UserDefaults = .standard) -> Broker {
		var broker = Broker()
		if let url = bundle.url(forResource: "Broker", withExtension: "plist"),
		   let values = NSDictionary(contentsOf: url) as? [String: Any] {
			broker.host = values["host"] as? String ?? ""
			broker.port = UInt16(exactly: values["port"] as? Int ?? 1883) ?? 1883
			broker.username = values["username"] as? String ?? ""
			broker.password = values["password"] as? String ?? ""
		}
		if let host = defaults.string(forKey: "MQTTHost"), !host.isEmpty { broker.host = host }
		if let port = UInt16(exactly: defaults.integer(forKey: "MQTTPort")), port > 0 { broker.port = port }
		return broker
	}
}
