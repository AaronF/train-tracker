import SwiftUI

/// Kept in the app's preferences, the token included, not in the keychain. The
/// app is signed to run on this Mac only, so to the keychain every build is a
/// stranger: macOS asked for the Mac's password each time the app read its own
/// item. The token only lets its holder read about trains.
extension TrackerServer {
	static func load(defaults: UserDefaults = .standard) -> TrackerServer {
		// Left by versions that connected to the MQTT broker, password and all.
		for old in ["MQTTHost", "MQTTPort", "MQTTUsername", "MQTTPassword"] { defaults.removeObject(forKey: old) }
		return TrackerServer(address: defaults.string(forKey: "ServerAddress") ?? "", token: defaults.string(forKey: "ServerToken") ?? "")
	}

	func save(defaults: UserDefaults = .standard) {
		defaults.set(address, forKey: "ServerAddress")
		defaults.set(token, forKey: "ServerToken")
	}
}

/// The app's Settings window: where the tracker is and the token to read it.
struct ServerSettings: View {
	@ObservedObject var model: BoardModel
	@State private var draft = TrackerServer()

	private var edited: TrackerServer {
		TrackerServer(
			address: draft.address.trimmingCharacters(in: .whitespacesAndNewlines),
			token: draft.token.trimmingCharacters(in: .whitespacesAndNewlines)
		)
	}

	var body: some View {
		Form {
			Section {
				TextField("Address", text: $draft.address, prompt: Text("https://trains.example.com/mcp"))
				SecureField("Token", text: $draft.token)
			} header: {
				Text("Tracker")
			} footer: {
				Text("The same address and token as the tracker's connector in Claude. They are kept in the app's settings on this Mac.")
					.frame(maxWidth: .infinity, alignment: .leading)
			}
			.autocorrectionDisabled()

			Section {
				HStack(alignment: .firstTextBaseline) {
					Text(status)
						.foregroundStyle(.secondary)
						.fixedSize(horizontal: false, vertical: true)
					Spacer()
					Button("Save") { model.setServer(edited) }
						.keyboardShortcut(.defaultAction)
						.disabled(edited == model.server || !edited.isSet)
				}
			}
		}
		.formStyle(.grouped)
		.frame(width: 440)
		.fixedSize(horizontal: false, vertical: true)
		.onAppear { draft = model.server }
	}

	private var status: String {
		if !edited.address.isEmpty, edited.url == nil { return "The address must start with https://" }
		return model.snapshot.link == .live ? "Connected." : model.snapshot.status
	}
}
