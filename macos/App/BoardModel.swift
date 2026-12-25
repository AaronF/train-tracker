import ActivityKit
import AppKit
import Network
import ServiceManagement
import os

private let log = Logger(subsystem: "io.github.aaronf.traintracker.mac", category: "board")

/// Everything the menu bar and the window show.
struct Snapshot: Equatable {
	var place: Place
	var link: Link
	var rows: [BoardRow]
	var status: String

	/// The same, in the form the Live Activity is given.
	var content: BoardAttributes.ContentState {
		BoardAttributes.ContentState(
			station: place.rawValue,
			link: link,
			rows: rows.map {
				BoardAttributes.Row(position: $0.position, headcode: $0.headcode, direction: $0.direction, description: $0.description, status: $0.status, passing: $0.passing)
			},
			chip: rows.chip(),
			passing: rows.lead()?.passing ?? false,
			headline: rows.isEmpty ? status : rows.headline(at: place),
			status: status
		)
	}
}

/// Asks the tracker for the board of the nearest place, or the one chosen, and
/// keeps the window and the menu bar's Live Activity up to date.
///
/// - It works anywhere with internet. Without it the board says it is paused,
///   and tries again every minute, and at once when the network changes.
/// - While the Mac or its display sleeps it asks for nothing.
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
	/// How often the tracker is asked. A train takes a minute or so over a segment.
	private static let askEvery = 15.0
	/// A board this old is taken down, so a missed answer or two doesn't show.
	private static let staleAfter = 45.0
	/// After waking, give the first answer a moment before saying anything.
	private static let quietSeconds = 4.0
	/// After this many tries in a row the tracker is taken to be out of reach.
	private static let triesBeforePausing = 3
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

	@Published private(set) var snapshot = Snapshot(place: .home, link: .connecting, rows: [], status: "Connecting")
	@Published private(set) var menuBar = MenuBar.off
	@Published private(set) var opensAtLogin = SMAppService.mainApp.status == .enabled
	@Published private(set) var loginError: String?
	@Published private(set) var server = TrackerServer.load()
	/// The place picked in the window. nil is whichever is nearest.
	@Published var chosenPlace: Place? {
		didSet {
			guard chosenPlace != oldValue else { return }
			UserDefaults.standard.set(chosenPlace?.rawValue, forKey: "chosenPlace")
			if chosenPlace == nil { nearest.look() } else { nearest.stop() }
			if place != shownPlace { showPlace() }
		}
	}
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

	private let session: URLSession = {
		let configuration = URLSessionConfiguration.ephemeral
		configuration.httpShouldSetCookies = false
		return URLSession(configuration: configuration)
	}()
	private var asking: Task<Void, Never>?
	private var nextAsk: DispatchWorkItem?
	private var generation = 0 // which question's answer still counts
	private var board: Board?
	private var answeredAt: Date?
	private var problem: TrackerServer.Problem? // why the last try failed
	private var failures = 0 // tries in a row that failed
	private var online = true
	private lazy var nearest = NearestPlace { [weak self] in self?.nearestChanged() }
	private var shownPlace = Place.home
	private var quietUntil = Date.distantPast
	private var asleep = false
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
		// Set this way so as not to count as a choice: a plain assignment
		// would run didSet, even here.
		_chosenPlace = Published(initialValue: UserDefaults.standard.string(forKey: "chosenPlace").flatMap(Place.init))
	}

	func start() {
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

		// A new network may bring the internet back: ask straight away.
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
		showPlace()
		if chosenPlace == nil { nearest.look() }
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
		stopAsking()
		await removeFromMenuBar()
	}

	// MARK: - The tracker

	/// A new address or token from Settings: keep them, and ask with them.
	func setServer(_ new: TrackerServer) {
		new.save()
		server = new
		startAfresh()
	}

	/// Asks for the board, then again a little later, for as long as the Mac is awake.
	private func ask() {
		nextAsk?.cancel()
		guard !asleep, asking == nil, let request = server.request(for: place) else { return render() }
		generation += 1
		let mine = generation
		asking = Task { [weak self, session] in
			let answer = await Self.send(request, on: session)
			guard let self, self.generation == mine else { return }
			self.asking = nil
			self.take(answer)
		}
		render()
	}

	private nonisolated static func send(_ request: URLRequest, on session: URLSession) async -> Result<Board, TrackerServer.Problem> {
		guard let (data, response) = try? await session.data(for: request) else { return .failure(.unreachable) }
		let status = (response as? HTTPURLResponse)?.statusCode ?? 0
		return Result { () throws(TrackerServer.Problem) in try TrackerServer.board(from: data, status: status) }
	}

	private func take(_ answer: Result<Board, TrackerServer.Problem>) {
		let delay: Double
		switch answer {
		case .success(let new):
			if problem != nil || answeredAt == nil { log.notice("the tracker is answering") }
			board = new
			answeredAt = Date()
			problem = nil
			failures = 0
			delay = Self.askEvery
		case .failure(let new):
			if new != problem { log.notice("no board: \(String(describing: new), privacy: .public)") }
			problem = new
			failures += 1
			// A few quick tries, then one a minute. A token the server turned
			// down won't be right five seconds later.
			delay = new.mayPass && failures < Self.triesBeforePausing ? 5 : 60
		}
		let work = DispatchWorkItem { [weak self] in
			MainActor.assumeIsolated { self?.ask() }
		}
		nextAsk = work
		DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
		render()
	}

	private func stopAsking() {
		generation += 1
		nextAsk?.cancel()
		asking?.cancel()
		asking = nil
	}

	/// Forgets the board there is and asks for another at once.
	private func startAfresh() {
		stopAsking()
		board = nil
		answeredAt = nil
		problem = nil
		failures = 0
		ask()
	}

	// MARK: - The place

	/// Where the board is for: the one chosen, or else the nearest.
	var place: Place { chosenPlace ?? nearestPlace }

	private var nearestPlace: Place {
		if case .found(let place, _) = nearest.state { return place }
		// Until macOS says where the Mac is, the last answer is the best guess.
		return UserDefaults.standard.string(forKey: "nearestPlace").flatMap(Place.init) ?? .home
	}

	/// What the window says about the nearest place, when that is what the board is for.
	var placeNote: String? {
		guard chosenPlace == nil else { return nil }
		switch nearest.state {
		case .looking: return "Finding the nearest place."
		case .found(let place, let miles):
			return "\(place.rawValue) is the nearest, " + (miles < 1 ? "less than a mile away." : miles == 1 ? "a mile away." : "\(Int(miles)) miles away.")
		case .denied:
			return "Train Tracker isn't allowed to see where this Mac is, so this is \(place.rawValue). Allow it in System Settings, Privacy & Security, Location Services, or choose a place."
		case .unknown: return "macOS couldn't work out where this Mac is, so this is \(place.rawValue)."
		}
	}

	private func nearestChanged() {
		if case .found(let place, _) = nearest.state {
			UserDefaults.standard.set(place.rawValue, forKey: "nearestPlace")
		}
		objectWillChange.send()
		if place != shownPlace { showPlace() }
	}

	private func showPlace() {
		shownPlace = place
		log.notice("board is for \(self.place.rawValue, privacy: .public)")
		startAfresh()
	}

	private func networkChanged(usable: Bool, network: String) {
		guard network != lastNetwork || usable != online else { return }
		let first = lastNetwork == nil // the network there was when the app started
		lastNetwork = network
		online = usable
		guard !first else { return render() }
		log.notice("network changed")
		guard usable, !asleep else { return render() }
		// Drop a try that is still waiting on the old network, and look
		// where the Mac is: a new network often means a new place.
		stopAsking()
		failures = 0
		ask()
		if chosenPlace == nil { nearest.look() }
	}

	// Nothing is asked while nobody can see the board.
	private func sleep() {
		guard !asleep else { return }
		log.notice("asleep: not asking")
		asleep = true
		ticker?.invalidate()
		ticker = nil
		stopAsking()
		answeredAt = nil
	}

	private func wake() {
		guard asleep else { return }
		log.notice("awake: asking again")
		asleep = false
		startTicking()
		failures = 0
		problem = nil
		quietUntil = Date().addingTimeInterval(Self.quietSeconds)
		DispatchQueue.main.asyncAfter(deadline: .now() + Self.quietSeconds + 0.1) { [weak self] in
			MainActor.assumeIsolated { self?.render() }
		}
		ask()
		if chosenPlace == nil { nearest.look() }
	}

	// MARK: - What to show

	private func render() {
		guard !asleep else { return }
		let now = Date()
		let next: Snapshot
		func nothing(_ link: Link, _ status: String) -> Snapshot { Snapshot(place: place, link: link, rows: [], status: status) }

		if !server.isSet {
			next = nothing(.offline, "Not set up yet. Enter the tracker's address and token in Settings.")
		} else if let board, let answeredAt, now.timeIntervalSince(answeredAt) < Self.staleAfter, problem?.mayPass ?? true {
			next = Snapshot(
				place: place, link: board.live ? .live : .stale, rows: board.rows(),
				status: board.live ? "Live" : "The tracker has stopped. These are the last positions it sent."
			)
		} else {
			if now < quietUntil { return }
			switch problem {
			case nil: next = nothing(.connecting, "Connecting")
			case _ where !online: next = nothing(.idle, "Paused: no internet connection.")
			case .unreachable where failures < Self.triesBeforePausing: next = nothing(.connecting, "Can't reach the tracker. Trying again.")
			case .unreachable: next = nothing(.idle, "Paused: the tracker can't be reached.")
			case .refused: next = nothing(.offline, "The tracker refused the token. Correct it in Settings.")
			case .notATracker: next = nothing(.offline, "No tracker answers at that address. Check it in Settings, and that the server has a token set.")
			case .serverError(let code): next = nothing(.offline, "The tracker's server is in trouble (error \(code)). Trying again.")
			case .tracker(let words): next = nothing(.offline, words)
			}
		}
		if next != snapshot {
			snapshot = next
			log.notice("board: \(next.link.rawValue, privacy: .public), \(next.rows.isEmpty ? next.status : next.rows.headline(at: next.place), privacy: .public)")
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
				attributes: BoardAttributes(station: place.rawValue),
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

private extension TrackerServer.Problem {
	/// Worth another try soon, unlike a wrong address or token.
	var mayPass: Bool {
		switch self {
		case .unreachable, .serverError, .tracker: true
		case .refused, .notATracker: false
		}
	}
}
