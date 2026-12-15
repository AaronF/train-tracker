import Foundation
import Network

/// One connection to the broker. It is used once: when it closes, make a new
/// one. (The backend learnt the same about Network Rail: see the README.)
final class MQTTClient: @unchecked Sendable {
	enum Event: Sendable {
		/// Logged in and subscribed. The topics are retained, so the current state follows at once.
		case connected
		case message(topic: String, payload: String)
		/// It is over, and was not asked to be.
		case closed(reason: String, cause: Cause)
	}

	enum Cause: Sendable {
		/// The broker did not answer, or the connection dropped.
		case network
		/// macOS refused the app access to the local network.
		case blocked
		/// The broker answered and turned the username or password down.
		case refused
	}

	private static let keepAlive: UInt16 = 30

	private let queue = DispatchQueue(label: "io.github.aaronf.traintracker.mqtt")
	private let connection: NWConnection
	private let broker: Broker
	private let topics: [String]
	private let onEvent: @MainActor @Sendable (Event) -> Void

	// All on `queue`.
	private var decoder = MQTT.Decoder()
	private var finished = false
	private var subscribed = false
	private var lastHeard = Date()
	private var pinger: DispatchSourceTimer?

	/// `onEvent` is called on the main thread.
	init(broker: Broker, topics: [String], onEvent: @escaping @MainActor @Sendable (Event) -> Void) {
		self.broker = broker
		self.topics = topics
		self.onEvent = onEvent
		let tcp = NWProtocolTCP.Options()
		tcp.connectionTimeout = 8
		tcp.noDelay = true
		connection = NWConnection(
			host: NWEndpoint.Host(broker.host),
			port: NWEndpoint.Port(rawValue: broker.port) ?? 1883,
			using: NWParameters(tls: nil, tcp: tcp)
		)
	}

	func start() {
		connection.stateUpdateHandler = { [weak self] state in self?.stateChanged(state) }
		connection.start(queue: queue)
		queue.asyncAfter(deadline: .now() + 10) { [weak self] in
			guard let self, !self.subscribed else { return }
			self.finish("The broker did not answer.")
		}
	}

	/// Closes quietly: no `closed` event follows.
	func stop() {
		queue.async { self.finish(nil) }
	}

	private func stateChanged(_ state: NWConnection.State) {
		switch state {
		case .ready:
			let id = "train-board-mac-" + UUID().uuidString.prefix(8).lowercased()
			send(MQTT.connect(clientID: id, username: broker.username, password: broker.password, keepAlive: Self.keepAlive))
			receive()
		case .waiting(let error):
			// Network.framework would keep trying by itself. The board decides
			// when to try again, so this attempt ends here.
			let blocked = connection.currentPath?.unsatisfiedReason == .localNetworkDenied
			finish(error.localizedDescription, cause: blocked ? .blocked : .network)
		case .failed(let error):
			finish(error.localizedDescription)
		default:
			break
		}
	}

	private func receive() {
		connection.receive(minimumIncompleteLength: 1, maximumLength: 64 * 1024) { [weak self] data, _, isComplete, error in
			guard let self, !self.finished else { return }
			if let data, !data.isEmpty {
				self.lastHeard = Date()
				do {
					for packet in try self.decoder.feed(data) { self.handle(packet) }
				} catch {
					return self.finish("The broker sent something that is not MQTT.")
				}
			}
			if let error { return self.finish(error.localizedDescription) }
			if isComplete { return self.finish("The broker closed the connection.") }
			self.receive()
		}
	}

	private func handle(_ packet: MQTT.Incoming) {
		switch packet {
		case .connack(returnCode: 0):
			send(MQTT.subscribe(packetID: 1, topics: topics))
		case .connack(4), .connack(5):
			finish("The broker refused the username or password.", cause: .refused)
		case .connack(let code):
			finish("The broker refused the connection (code \(code)).")
		case .suback:
			guard !subscribed else { return }
			subscribed = true
			startPinging()
			emit(.connected)
		case .publish(let topic, let payload):
			emit(.message(topic: topic, payload: String(decoding: payload, as: UTF8.self)))
		case .pingresp, .other:
			break
		}
	}

	// The broker drops a client it hasn't heard from in one and a half keep-alives,
	// and a ping that goes unanswered is how a dead connection is noticed here.
	private func startPinging() {
		let timer = DispatchSource.makeTimerSource(queue: queue)
		let every = Double(Self.keepAlive) / 2
		timer.schedule(deadline: .now() + every, repeating: every)
		timer.setEventHandler { [weak self] in
			guard let self, !self.finished else { return }
			if Date().timeIntervalSince(self.lastHeard) > Double(Self.keepAlive) * 1.5 {
				self.finish("The broker stopped answering.")
			} else {
				self.send(MQTT.pingreq)
			}
		}
		timer.resume()
		pinger = timer
	}

	private func send(_ data: Data) {
		connection.send(content: data, completion: .contentProcessed { [weak self] error in
			if let error { self?.finish(error.localizedDescription) }
		})
	}

	private func finish(_ reason: String?, cause: Cause = .network) {
		guard !finished else { return }
		finished = true
		pinger?.cancel()
		pinger = nil
		if reason == nil, subscribed {
			connection.send(content: MQTT.disconnect, completion: .contentProcessed { [connection] _ in connection.cancel() })
		} else {
			connection.cancel()
		}
		if let reason { emit(.closed(reason: reason, cause: cause)) }
	}

	private func emit(_ event: Event) {
		DispatchQueue.main.async { [onEvent] in
			MainActor.assumeIsolated { onEvent(event) }
		}
	}
}
