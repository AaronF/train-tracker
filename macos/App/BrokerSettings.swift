import SwiftUI

/// The app's Settings window: where the broker is and how to log in to it.
struct BrokerSettings: View {
	@ObservedObject var model: BoardModel
	@State private var draft = Broker()
	@State private var port = "1883"

	private var edited: Broker {
		var broker = draft
		broker.host = draft.host.trimmingCharacters(in: .whitespaces)
		broker.port = UInt16(port.trimmingCharacters(in: .whitespaces)) ?? 0
		return broker
	}

	var body: some View {
		Form {
			Section {
				TextField("Address", text: $draft.host, prompt: Text("10.0.0.5 or broker.local"))
				TextField("Port", text: $port, prompt: Text("1883"))
				TextField("Username", text: $draft.username)
				SecureField("Password", text: $draft.password)
			} header: {
				Text("MQTT broker")
			} footer: {
				Text("The broker the tracker publishes to, on its plain MQTT port. The password is kept in your keychain.")
					.frame(maxWidth: .infinity, alignment: .leading)
			}
			.autocorrectionDisabled()

			Section {
				HStack(alignment: .firstTextBaseline) {
					Text(model.settingsError ?? (model.snapshot.link == .live ? "Connected." : model.snapshot.status))
						.foregroundStyle(.secondary)
						.fixedSize(horizontal: false, vertical: true)
					Spacer()
					Button("Save") { model.setBroker(edited) }
						.keyboardShortcut(.defaultAction)
						.disabled(edited == model.broker || edited.port == 0)
				}
			}
		}
		.formStyle(.grouped)
		.frame(width: 440)
		.fixedSize(horizontal: false, vertical: true)
		.onAppear(perform: show)
		// The saved details are read a moment after launch.
		.onChange(of: model.broker) { show() }
	}

	private func show() {
		draft = model.broker
		port = String(model.broker.port)
	}
}
