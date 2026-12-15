import AppKit
import SwiftUI

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
	let model = BoardModel()

	func applicationDidFinishLaunching(_ notification: Notification) {
		// Opened at login (or with --hidden), the app gets out of the way once
		// the board is in the menu bar. If macOS refused it, the window stays
		// up to say that a click is needed.
		let event = NSAppleEventManager.shared().currentAppleEvent
		let atLogin = event?.eventID == kAEOpenApplication
			&& event?.paramDescriptor(forKeyword: keyAEPropData)?.enumCodeValue == keyAELaunchedAsLogInItem
		let hidden = atLogin || ProcessInfo.processInfo.arguments.contains("--hidden")

		model.start()
		if hidden {
			DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { [model] in
				if model.menuBar == .showing || !model.showsInMenuBar { NSApp.hide(nil) }
			}
		}
	}

	func applicationDidBecomeActive(_ notification: Notification) {
		model.appBecameActive()
	}

	// When the app has put itself in front only to restart the board, it
	// should not also throw its window up.
	func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
		!model.comingForward
	}

	// Closing the window leaves the board in the menu bar. Quit to remove it.
	func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
		false
	}

	func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
		Task {
			await model.shutdown()
			sender.reply(toApplicationShouldTerminate: true)
		}
		return .terminateLater
	}
}

@main
struct TrainTrackerApp: App {
	@NSApplicationDelegateAdaptor private var delegate: AppDelegate

	init() {
		Look.registerFont()
	}

	var body: some Scene {
		Window("Train Tracker", id: "board") {
			BoardWindow(model: delegate.model)
		}
		.windowResizability(.contentSize)

		Settings {
			BrokerSettings(model: delegate.model)
		}
	}
}

private struct BoardWindow: View {
	@ObservedObject var model: BoardModel

	var body: some View {
		VStack(alignment: .leading, spacing: 16) {
			VStack(alignment: .leading, spacing: 10) {
				Text("Desborough")
					.font(Look.font(15))
					.foregroundStyle(Look.amber.opacity(0.7))
				BoardTable(state: model.snapshot.content, size: 15)
			}
			.padding(16)
			.frame(maxWidth: .infinity, alignment: .leading)
			.background(Look.board, in: RoundedRectangle(cornerRadius: 12))

			VStack(alignment: .leading, spacing: 6) {
				Toggle("Show the board in the menu bar", isOn: $model.showsInMenuBar)
				if let note = menuBarNote {
					Text(note).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
				}
			}

			VStack(alignment: .leading, spacing: 6) {
				Toggle("Open at login", isOn: Binding(get: { model.opensAtLogin }, set: { model.setOpensAtLogin($0) }))
				if let error = model.loginError {
					Text(error).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
				}
			}

			HStack {
				Spacer()
				SettingsLink { Text("Broker Settings…") }
			}
		}
		.padding(20)
		.frame(width: 480)
	}

	private var menuBarNote: String? {
		switch model.menuBar {
		case .off, .showing:
			nil
		case .needsClick:
			"macOS only lets the app in front add to the menu bar. Click this window to add the board."
		case .unavailable(let why):
			why
		}
	}
}
