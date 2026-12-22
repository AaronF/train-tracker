import AppKit
import Combine
import SwiftUI

/// Train Tracker lives in the menu bar. It is in the Dock only while one of
/// its windows is open (or always, if "Keep in the Dock" is on): the app is
/// marked as an agent in Info.plist and turns itself into an ordinary app for
/// as long as there is a window to show.
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
	let model = BoardModel()
	private var window: NSWindow?
	private var watchers: [Any] = []

	func applicationDidFinishLaunching(_ notification: Notification) {
		// Opened at login (or with --hidden) the app shows no window: the
		// board in the menu bar is all there is to see.
		let event = NSAppleEventManager.shared().currentAppleEvent
		let atLogin = event?.eventID == kAEOpenApplication
			&& event?.paramDescriptor(forKeyword: keyAEPropData)?.enumCodeValue == keyAELaunchedAsLogInItem
		let hidden = atLogin || ProcessInfo.processInfo.arguments.contains("--hidden")

		// A window opening or closing, or the switch being flipped, may put
		// the app in the Dock or take it out.
		for name in [NSWindow.willCloseNotification, NSWindow.didBecomeKeyNotification] {
			watchers.append(NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
				// After the window has finished closing, not while it still counts as open.
				DispatchQueue.main.async {
					MainActor.assumeIsolated { self?.settleInDock() }
				}
			})
		}
		watchers.append(model.$keepsInDock.sink { [weak self] _ in
			DispatchQueue.main.async {
				MainActor.assumeIsolated { self?.settleInDock() }
			}
		})

		model.start()
		if hidden { settleInDock() } else { showBoard() }
	}

	/// Opens the app's window, which also puts the app in the Dock.
	func showBoard() {
		let window = window ?? {
			let window = NSWindow(contentViewController: NSHostingController(rootView: BoardWindow(model: model)))
			window.title = "Train Tracker"
			window.styleMask = [.titled, .closable, .miniaturizable]
			window.isReleasedWhenClosed = false
			window.isRestorable = false
			window.center()
			window.setFrameAutosaveName("board")
			self.window = window
			return window
		}()
		NSApp.setActivationPolicy(.regular)
		NSApp.unhide(nil)
		window.makeKeyAndOrderFront(nil)
		NSApp.activate(ignoringOtherApps: true)
	}

	private func settleInDock() {
		let open = NSApp.windows.contains { ($0.isVisible || $0.isMiniaturized) && $0.styleMask.contains(.titled) }
		let wanted: NSApplication.ActivationPolicy = open || model.keepsInDock ? .regular : .accessory
		guard NSApp.activationPolicy() != wanted else { return }
		// Leaving the Dock while in front would leave the Mac with no app in
		// front and this one's menus still up, so step back first.
		if wanted == .accessory, NSApp.isActive { NSApp.hide(nil) }
		NSApp.setActivationPolicy(wanted)
	}

	func applicationDidBecomeActive(_ notification: Notification) {
		model.appBecameActive()
	}

	// Opening the app again (from Spotlight, Launchpad or the Finder) is how
	// to get its window back once it has left the Dock.
	func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
		showBoard()
		return false
	}

	// So is a click on the board that drops down from the menu bar.
	func application(_ application: NSApplication, open urls: [URL]) {
		showBoard()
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
		// A window left open at the last quit should not come back by itself:
		// opened at login, the app shows none.
		UserDefaults.standard.register(defaults: ["NSQuitAlwaysKeepsWindows": false])
	}

	// The board's window is made by the delegate, which decides whether to
	// show one at launch. A SwiftUI Window scene always would.
	var body: some Scene {
		Settings {
			ServerSettings(model: delegate.model)
		}
	}
}

private struct BoardWindow: View {
	@ObservedObject var model: BoardModel

	var body: some View {
		VStack(alignment: .leading, spacing: 16) {
			VStack(alignment: .leading, spacing: 10) {
				Text(model.snapshot.place.rawValue)
					.font(Look.font(15))
					.foregroundStyle(Look.amber.opacity(0.7))
				BoardTable(state: model.snapshot.content, size: 15)
			}
			.padding(16)
			.frame(maxWidth: .infinity, alignment: .leading)
			.background(Look.board, in: RoundedRectangle(cornerRadius: 12))

			VStack(alignment: .leading, spacing: 6) {
				Picker("Trains at", selection: $model.chosenPlace) {
					Text("Nearest place").tag(Place?.none)
					Divider()
					ForEach(Place.allCases, id: \.self) { Text($0.rawValue).tag(Place?.some($0)) }
				}
				.fixedSize()
				if let note = model.placeNote {
					Text(note).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
				}
			}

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

			VStack(alignment: .leading, spacing: 6) {
				Toggle("Keep Train Tracker in the Dock", isOn: $model.keepsInDock)
				if !model.keepsInDock {
					Text("It leaves the Dock when this window is closed. Open the app again to bring the window back.")
						.font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
				}
			}

			HStack {
				Spacer()
				SettingsLink { Text("Tracker Settings…") }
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
"macOS would not add the board to the menu bar. Open this window again to try once more."
		case .unavailable(let why):
			why
		}
	}
}
