import Foundation
import Security

/// Where the MQTT broker is and how to log in to it, as entered in the app's
/// Settings. The address, port and username are kept in the app's preferences
/// and the password in the keychain.
struct Broker: Equatable, Sendable {
	var host = ""
	var port: UInt16 = 1883
	var username = ""
	var password = ""

	/// Reading the keychain can stop to ask the person's leave, so call this off the main thread.
	static func load(defaults: UserDefaults = .standard) -> Broker {
		var broker = Broker()
		broker.host = defaults.string(forKey: "MQTTHost") ?? ""
		if let port = UInt16(exactly: defaults.integer(forKey: "MQTTPort")), port > 0 { broker.port = port }
		broker.username = defaults.string(forKey: "MQTTUsername") ?? ""
		broker.password = Keychain.password()
		return broker
	}

	/// Returns what went wrong, if the password could not be kept.
	func save(defaults: UserDefaults = .standard) -> String? {
		defaults.set(host, forKey: "MQTTHost")
		defaults.set(Int(port), forKey: "MQTTPort")
		defaults.set(username, forKey: "MQTTUsername")
		let status = Keychain.setPassword(password)
		guard status != errSecSuccess else { return nil }
		let why = SecCopyErrorMessageString(status, nil) as String? ?? "error \(status)"
		return "The password could not be saved in the keychain: \(why)"
	}
}

/// The broker's password, as one item in the login keychain.
private enum Keychain {
	private static let item: [String: Any] = [
		kSecClass as String: kSecClassGenericPassword,
		kSecAttrService as String: "io.github.aaronf.traintracker.mac",
		kSecAttrAccount as String: "mqtt",
	]

	static func password() -> String {
		var query = item
		query[kSecReturnData as String] = true
		query[kSecMatchLimit as String] = kSecMatchLimitOne
		var found: CFTypeRef?
		guard SecItemCopyMatching(query as CFDictionary, &found) == errSecSuccess, let data = found as? Data else { return "" }
		return String(decoding: data, as: UTF8.self)
	}

	static func setPassword(_ password: String) -> OSStatus {
		if password.isEmpty {
			let status = SecItemDelete(item as CFDictionary)
			return status == errSecItemNotFound ? errSecSuccess : status
		}
		let data = Data(password.utf8)
		let status = SecItemUpdate(item as CFDictionary, [kSecValueData as String: data] as CFDictionary)
		guard status == errSecItemNotFound else { return status }
		var new = item
		new[kSecAttrLabel as String] = "Train Tracker MQTT broker"
		new[kSecValueData as String] = data
		return SecItemAdd(new as CFDictionary, nil)
	}
}
