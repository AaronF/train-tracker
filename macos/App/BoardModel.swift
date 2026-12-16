import ActivityKit
import AppKit
import Network
import ServiceManagement
import os

private let log = Logger(subsystem: "io.github.aaronf.traintracker.mac", category: "board")

/// Everything the menu bar and the window show.
struct Snapshot: Equatable {
	var link: Link
	var rows: [BoardRow]
	var status: String

	/// The same, in the form the Live Activity is given.
	var content: BoardAttributes.ContentState {
		BoardAttributes.ContentState(
			link: link,
			rows: rows.map {
				BoardAttributes.Row(position: $0.position, headcode: $0.headcode, description: $0.description, status: $0.status, passing: $0.passing)
			},
			chip: rows.chip(),
			passing: rows.lead()?.passing ?? false,
			headline: rows.isEmpty ? status : rows.headline(),
			status: status
		)
	}
}

/// Holds the MQTT connection and keeps the window and the menu bar's Live
/// Activity up to date. Like the Android app it only shows trains at home:
///
/// - "At home" means the broker answers. Anywhere else the board says it is
///   paused and looks again every minute, and at once when the network changes.
/// - While the Mac or its display sleeps it disconnects. The topics are
///   retained, so the board is current again a moment after waking.
/// - macOS only starts a Live Activity for an app that has a window on
///   screen, and ends every one after 8 hours. So one activity is kept for as
///   long as the app runs, saying "Paused" when there is nothing to show
///   instead of coming and going, and it is replaced before the 8 hours are
///   up. The app usually has no window open then, so for that moment it puts
///   up one nobody can see (`foothold`).
@MainActor
final class BoardModel: ObservableObject {
	enum MenuBar: Equatable {
		case off
		case showing
		/// macOS refused, and goes on refusing: opening the app's window will do it.
		case needsClick
		case unavailable(String)
	}

	private static let tickSeconds = 10.0
	/// The backend publishes every 5 seconds; well past that, something has stopped.
	private static let staleAfter = 30.0
	/// Give a reconnect a moment before the board says anything about it.
	private static let quietSeconds = 4.0
	/// After this many tries in a row the broker is taken to be out of reach.
	private static let attemptsBeforePausing = 3
	/// The activity is marked stale if the app stops refreshing it, so a board
	/// left behind by a crash doesn't go on claiming a train is passing. Each
	/// refresh makes macOS draw the whole board again, so they are far apart.
	private static let refreshEvery = 300.0
	private static let staleIfSilentFor = 660.0
	/// macOS takes an activity down 8 hours after it started. The board is
	/// replaced with a new one before then. (`-RenewAfterSeconds 30` on the
	/// command line shortens this, to try the replacement out.)
	private static let renewAfter: Double = {
		let override = UserDefaults.standard.double(forKey: "RenewAfterSeconds")
		return override > 0 ? override : 7.5 * 3600
	}()
	/// A start macOS keeps refusing is tried a few times, a minute apart, and
	/// then left until the app's window is next opened.
	private static let startTries = 3

	@Published private(set) var snapshot = Snapshot(link: .connecting, rows: [], status: "Connecting")
	@Published private(set) var menuBar = MenuBar.off
	@Published private(set) var opensAtLogin = SMAppService.mainApp.status == .enabled
	@Published private(set) var loginError: String?
	@Published private(set) var broker = Broker.load()
	@Published var keepsInDock: Bool {
		didSet { UserDefaults.standard.set(keepsInDock, forKey: "keepsInDock") }
	}
	@Published var showsInMenuBar: Bool {
		didSet {
			guard showsInMenuBar != oldValue else { return }
			UserDefaults.standard.set(showsInMenuBar, forKey: "showsInMenuBar")
			if showsInMenuBar { showInMenuBar() } else { Task { await removeFromMenuBar() } }
		}
	}

	private var board: Board?

	private var client: MQTTClient?
	private var generation = 0 // which client's events still count
	private var connected = false
	private var hadConnection = false
	private var cause = MQTTClient.Cause.network // why the last try failed
	private var failures = 0 // tries in a row that ended without a connection
	private var lastDataAt: Date?
	/// The last message on each topic, and whether it was a segment update.
	private var lastMessages: [String: (payload: String, isSegments: Bool)] = [:]
	private var quietUntil = Date.distantPast
	private var asleep = false
	private var retry: DispatchWorkItem?
	private var ticker: Timer?
	private let monitor = NWPathMonitor()
	private var lastNetwork: String?

	private var activity: Activity<BoardAttributes>?
	private var activityStartedAt = Date()
	private var lastStartAt = Date.distantPast
	private var triedStartAt = Date.distantPast
	private var startTries = 0
	private var settling = false // a start or a replacement is being tried
	/// One clear point at the corner of the screen. macOS refuses to start a
	/// Live Activity for an app with no window on screen ("Target is not
	/// foreground"), and a menu bar app has none most of the time.
	private lazy var foothold: NSWindow = {
		let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1, height: 1), styleMask: .borderless, backing: .buffered, defer: false)
		window.isOpaque = false
		window.backgroundColor = .clear
		window.hasShadow = false
		window.ignoresMouseEvents = true
		window.isReleasedWhenClosed = false
		window.isExcludedFromWindowsMenu = true
		window.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle]
		return window
	}()
	private var lastPushed: BoardAttributes.ContentState?
	private var lastPushAt = Date.distantPast
	private var pushing = false

	init() {
		UserDefaults.standard.register(defaults: ["showsInMenuBar": true])
		showsInMenuBar = UserDefaults.standard.bool(forKey: "showsInMenuBar")
		keepsInDock = UserDefaults.standard.bool(forKey: "keepsInDock")
	}

	func start() {
		if let url = Bundle.main.url(forResource: "segments", withExtension: "json"), let layout = try? String(contentsOf: url, encoding: .utf8) {
			board = try? Board(segmentsJSON: layout)
		}

		let workspace = NSWorkspace.shared.notificationCenter
		for name in [NSWorkspace.willSleepNotification, NSWorkspace.screensDidSleepNotification] {
			workspace.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
				MainActor.assumeIsolated { self?.sleep() }
			}
		}
		for name in [NSWorkspace.didWakeNotification, NSWorkspace.screensDidWakeNotification] {
			workspace.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
				MainActor.assumeIsolated { self?.wake() }
			}
		}

		// A new network may be the one the broker is on: look straight away.
		// macOS reports a path again for changes that don't matter here, so
		// only a different set of interfaces or routers counts as a new network.
		monitor.pathUpdateHandler = { [weak self] path in
			let usable = path.status == .satisfied
			let network = (path.availableInterfaces.map(\.name) + path.gateways.map { "\($0)" }).joined(separator: " ")
			DispatchQueue.main.async {
				MainActor.assumeIsolated { self?.networkChanged(usable: usable, network: network) }
			}
		}
		monitor.start(queue: .global(qos: .utility))

		startTicking()
		connect()
		showInMenuBar()
		// Opened with no window (at login, say), macOS refuses the start.
		if menuBar == .needsClick { startBehindTheScenes() }
	}

	/// Keeps the "no update" warning honest, and the activity refreshed and renewed.
	private func startTicking() {
		ticker?.invalidate()
		let timer = Timer.scheduledTimer(withTimeInterval: Self.tickSeconds, repeats: true) { [weak self] _ in
			MainActor.assumeIsolated { self?.render() }
		}
		timer.tolerance = Self.tickSeconds / 5 // lets macOS group it with other work
		ticker = timer
	}

	/// Called before the app quits: a board nobody is updating should not stay up.
	func shutdown() async {
		generation += 1
		retry?.cancel()
		client?.stop()
		client = nil
		await removeFromMenuBar()
	}

	// MARK: - The broker

	/// New details from Settings: keep them, and connect afresh with them.
	func setBroker(_ new: Broker) {
		new.save()
		broker = new
		generation += 1
		client?.stop()
		client = nil
		connected = false
		hadConnection = false
		lastDataAt = nil
		failures = 0
		cause = .network
		connect()
	}

	private func connect() {
		retry?.cancel()
		guard !asleep, client == nil, board != nil, !broker.host.isEmpty else { return render() }
		generation += 1
		let mine = generation
		let client = MQTTClient(broker: broker, topics: boardTopics) { [weak self] event in
			guard let self, self.generation == mine else { return }
			self.handle(event)
		}
		self.client = client
		client.start()
		render()
	}

	private func handle(_ event: MQTTClient.Event) {
		switch event {
		case .connected:
			log.notice("connected to the broker")
			connected = true
			hadConnection = true
			cause = .network
			failures = 0
		case .message(let topic, let payload):
			// The backend sends the whole board every 5 seconds, changed or
			// not. A repeat still shows the tracker is alive, but there is
			// nothing to read in it or to draw.
			if let last = lastMessages[topic], last.payload == payload {
				if last.isSegments { lastDataAt = Date() }
				if snapshot.link == .live { return }
			} else {
				let isSegments = board?.apply(topic: topic, payload: payload) == true
				lastMessages[topic] = (payload, isSegments)
				if isSegments { lastDataAt = Date() }
			}
		case .closed(let reason, let cause):
			log.notice("broker connection closed: \(reason, privacy: .public)")
			client = nil
			connected = false
			lastDataAt = nil
			self.cause = cause
			failures += 1
			// Three quick tries, then a look every minute: this isn't home. A
			// login the broker turned down won't be right three seconds later.
			let delay = failures < Self.attemptsBeforePausing && cause != .refused ? 3.0 : 60.0
			let work = DispatchWorkItem { [weak self] in
				MainActor.assumeIsolated { self?.connect() }
			}
			retry = work
			DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
		}
		render()
	}

	private func networkChanged(usable: Bool, network: String) {
		guard network != lastNetwork else { return }
		lastNetwork = network
		log.notice("network changed")
		guard usable, !asleep, !connected else { return }
		// Drop a try that is still waiting on the old network.
		generation += 1
		client?.stop()
		client = nil
		failures = 0
		connect()
	}

	// The connection is dropped while nobody can see the board, so the
	// backend's 5-second publishes don't keep a sleeping Mac busy.
	private func sleep() {
		guard !asleep else { return }
		log.notice("asleep: disconnecting")
		asleep = true
		ticker?.invalidate()
		ticker = nil
		retry?.cancel()
		generation += 1
		client?.stop()
		client = nil
		connected = false
		lastDataAt = nil
	}

	private func wake() {
		guard asleep else { return }
		log.notice("awake: reconnecting")
		asleep = false
		startTicking()
		failures = 0
		quietUntil = Date().addingTimeInterval(Self.quietSeconds)
		DispatchQueue.main.asyncAfter(deadline: .now() + Self.quietSeconds + 0.1) { [weak self] in
			MainActor.assumeIsolated { self?.render() }
		}
		connect()
	}

	// MARK: - What to show

	private func render() {
		guard !asleep else { return }
		let now = Date()
		let next: Snapshot
		if board == nil {
			next = Snapshot(link: .offline, rows: [], status: "This build has no segment layout. Build it again.")
		} else if broker.host.isEmpty {
			next = Snapshot(link: .offline, rows: [], status: "No broker set. Enter where it is in Settings.")
		} else if connected {
			if let lastDataAt, let rows = board?.rows() {
				let sinceData = now.timeIntervalSince(lastDataAt)
				if sinceData > Self.staleAfter {
					let silence = sinceData < 90 ? "over 30 seconds" : "\(Int(sinceData / 60)) min"
					next = Snapshot(link: .stale, rows: rows, status: "No update for \(silence). The tracker may have stopped.")
				} else {
					next = Snapshot(link: .live, rows: rows, status: "Live")
				}
			} else {
				next = Snapshot(link: .connecting, rows: [], status: "Connected. Waiting for the first update.")
			}
		} else {
			if now < quietUntil { return }
			if cause == .blocked {
				next = Snapshot(link: .offline, rows: [], status: "macOS is blocking Train Tracker from the local network. Allow it in System Settings, Privacy & Security, Local Network.")
			} else if cause == .refused {
				next = Snapshot(link: .offline, rows: [], status: "The broker refused the username or password. Correct them in Settings.")
			} else if failures >= Self.attemptsBeforePausing {
				hadConnection = false
				next = Snapshot(link: .idle, rows: [], status: "Paused: the broker can't be reached from this network.")
			} else if hadConnection {
				next = Snapshot(link: .offline, rows: [], status: "Connection lost. Reconnecting.")
			} else {
				next = Snapshot(link: .connecting, rows: [], status: "Connecting")
			}
		}
		if next != snapshot {
			snapshot = next
			log.notice("board: \(next.link.rawValue, privacy: .public), \(next.rows.isEmpty ? next.status : next.rows.headline(), privacy: .public)")
		}
		push()
		if showsInMenuBar, menuBar == .needsClick || renewalDue { startBehindTheScenes() }
	}

	// MARK: - The menu bar

	private var renewalDue: Bool {
		activity != nil && Date().timeIntervalSince(activityStartedAt) > Self.renewAfter
	}

	/// The app's own window has come up, so a start macOS refused can go ahead.
	func appBecameActive() {
		startTries = 0
		settle(withFoothold: false)
	}

	/// Starts or replaces the activity with no window of the app's open.
	private func startBehindTheScenes() {
		guard !asleep, !settling else { return }
		guard startTries < Self.startTries, Date().timeIntervalSince(triedStartAt) > 60 else { return }
		startTries += 1
		triedStartAt = Date()
		settle(withFoothold: true)
	}

	private func settle(withFoothold: Bool) {
		guard !settling, showsInMenuBar, activity == nil || renewalDue else { return }
		settling = true
		if withFoothold { foothold.orderFrontRegardless() }
		Task {
			// macOS can take a moment to notice the window, so a refused
			// start is tried again a few times before giving up.
			for wait in [0, 0.15, 0.3, 0.6, 1.0] {
				guard showsInMenuBar, activity == nil || renewalDue else { break }
				if wait > 0 { try? await Task.sleep(for: .seconds(wait)) }
				if activity == nil { showInMenuBar() } else { renew() }
			}
			if withFoothold { foothold.orderOut(nil) }
			settling = false
			if menuBar == .showing { startTries = 0 }
		}
	}

	private func showInMenuBar() {
		guard showsInMenuBar else { return }
		guard activity == nil else { return menuBar = .showing }
		guard ActivityAuthorizationInfo().areActivitiesEnabled else {
			return menuBar = .unavailable("Live Activities are turned off for Train Tracker in System Settings.")
		}

		// One left by an earlier run of the app is taken over: that needs no
		// place in front, where starting a new one does.
		let running = Activity<BoardAttributes>.activities.filter { $0.activityState == .active || $0.activityState == .stale }
		for extra in running.dropFirst() {
			Task { await extra.end(nil, dismissalPolicy: .immediate) }
		}
		if let existing = running.first {
			activity = existing
			// When it started was noted at the time. If that note is not about
			// this one, call it old, so it is replaced at the first chance.
			let noted = UserDefaults.standard.string(forKey: "boardID") == existing.id
			activityStartedAt = noted ? Date(timeIntervalSince1970: UserDefaults.standard.double(forKey: "boardStartedAt")) : .distantPast
			log.notice("took over the board already in the menu bar")
		} else {
			guard let started = request() else { return menuBar = .needsClick }
			activity = started
		}
		menuBar = .showing
		if let activity { watch(activity) }
		push()
	}

	/// Starts a new activity. nil if macOS refused, which it does unless the app has a window on screen.
	private func request() -> Activity<BoardAttributes>? {
		lastStartAt = Date()
		do {
			let started = try Activity.request(
				attributes: BoardAttributes(station: "Desborough"),
				content: ActivityContent(state: snapshot.content, staleDate: Date().addingTimeInterval(Self.staleIfSilentFor)),
				pushType: nil
			)
			activityStartedAt = Date()
			UserDefaults.standard.set(started.id, forKey: "boardID")
			UserDefaults.standard.set(activityStartedAt.timeIntervalSince1970, forKey: "boardStartedAt")
			lastPushed = snapshot.content
			lastPushAt = Date()
			log.notice("board added to the menu bar")
			return started
		} catch {
			log.notice("could not add the board to the menu bar: \(String(describing: error), privacy: .public)")
			return nil
		}
	}

	/// Swaps the activity for a new one before macOS ends it at 8 hours. The
	/// new one goes up first, so the board is never missing.
	private func renew() {
		guard let old = activity, let started = request() else { return }
		log.notice("board replaced with a new one before macOS ends it")
		activity = started
		watch(started)
		Task { await old.end(nil, dismissalPolicy: .immediate) }
		push()
	}

	private func removeFromMenuBar() async {
		activity = nil
		lastPushed = nil
		menuBar = .off
		for old in Activity<BoardAttributes>.activities {
			await old.end(nil, dismissalPolicy: .immediate)
		}
	}

	// macOS ends an activity after some hours, and a person can remove one.
	private func watch(_ watched: Activity<BoardAttributes>) {
		Task { [weak self] in
			for await state in watched.activityStateUpdates where state == .ended || state == .dismissed {
				self?.ended(watched)
				break
			}
		}
	}

	private func ended(_ old: Activity<BoardAttributes>) {
		guard activity?.id == old.id else { return } // not one the app took down itself
		let minutes = Int(Date().timeIntervalSince(activityStartedAt) / 60)
		log.notice("macOS took the board out of the menu bar after \(minutes) min")
		activity = nil
		lastPushed = nil
		// Straight back, but not round and round if macOS keeps ending it.
		menuBar = .needsClick
		if Date().timeIntervalSince(lastStartAt) > 10 { startBehindTheScenes() }
	}

	/// Sends the board to the activity if it has changed, or to show it is still looked after.
	private func push() {
		guard activity != nil, !pushing else { return }
		pushing = true
		Task {
			while let activity, let next = duePush() {
				await activity.update(ActivityContent(state: next, staleDate: Date().addingTimeInterval(Self.staleIfSilentFor)))
				lastPushed = next
				lastPushAt = Date()
			}
			pushing = false
		}
	}

	private func duePush() -> BoardAttributes.ContentState? {
		let wanted = snapshot.content
		let refresh = Date().timeIntervalSince(lastPushAt) > Self.refreshEvery
		return wanted != lastPushed || refresh ? wanted : nil
	}

	// MARK: - Opening at login

	func setOpensAtLogin(_ on: Bool) {
		do {
			if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
			loginError = nil
		} catch {
			loginError = error.localizedDescription
		}
		opensAtLogin = SMAppService.mainApp.status == .enabled
	}
}
