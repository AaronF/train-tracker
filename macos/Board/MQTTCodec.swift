import Foundation

/// The little of MQTT 3.1.1 the board needs: connect, subscribe at QoS 0,
/// keep the connection alive, and read what the broker publishes.
enum MQTT {
	enum Incoming: Equatable, Sendable {
		/// 0 means the broker accepted the connection.
		case connack(returnCode: UInt8)
		case suback
		case publish(topic: String, payload: Data)
		case pingresp
		case other(type: UInt8)
	}

	enum DecodeError: Error {
		case malformed
		case tooLarge
	}

	static let pingreq = Data([0xC0, 0x00])
	static let disconnect = Data([0xE0, 0x00])

	/// A clean session: the topics are retained, so nothing needs to be kept between connections.
	static func connect(clientID: String, username: String, password: String, keepAlive: UInt16) -> Data {
		var flags: UInt8 = 0x02 // clean session
		var payload = string(clientID)
		if !username.isEmpty {
			flags |= 0x80
			payload += string(username)
			if !password.isEmpty {
				flags |= 0x40
				payload += string(password)
			}
		}
		let header = string("MQTT") + [0x04, flags, UInt8(keepAlive >> 8), UInt8(keepAlive & 0xFF)]
		return packet(0x10, header + payload)
	}

	static func subscribe(packetID: UInt16, topics: [String]) -> Data {
		var body = [UInt8(packetID >> 8), UInt8(packetID & 0xFF)]
		for topic in topics { body += string(topic) + [0x00] } // QoS 0
		return packet(0x82, body)
	}

	private static func string(_ text: String) -> [UInt8] {
		let bytes = Array(text.utf8)
		return [UInt8(bytes.count >> 8), UInt8(bytes.count & 0xFF)] + bytes
	}

	private static func packet(_ first: UInt8, _ body: [UInt8]) -> Data {
		var length = body.count
		var bytes = [first]
		repeat {
			var digit = UInt8(length % 128)
			length /= 128
			if length > 0 { digit |= 0x80 }
			bytes.append(digit)
		} while length > 0
		return Data(bytes + body)
	}

	/// Turns the bytes off the socket back into packets. Bytes arrive in any
	/// size of piece, so it keeps what is left over for the next call.
	struct Decoder: Sendable {
		/// trains/info is the largest thing published and is a few KB.
		static let largestPacket = 4 * 1024 * 1024

		private var buffer: [UInt8] = []

		mutating func feed(_ data: Data) throws -> [Incoming] {
			buffer += data
			var packets: [Incoming] = []
			var start = 0
			while true {
				// Fixed header: a type byte, then the length of the rest in 1 to 4 bytes.
				var length = 0
				var shift = 0
				var at = start + 1
				var complete = false
				while at < buffer.count {
					let digit = buffer[at]
					length |= Int(digit & 0x7F) << shift
					at += 1
					if digit & 0x80 == 0 {
						complete = true
						break
					}
					shift += 7
					if shift > 21 { throw DecodeError.malformed }
				}
				guard complete else { break }
				if length > Self.largestPacket { throw DecodeError.tooLarge }
				guard buffer.count - at >= length else { break }
				packets.append(try Self.read(first: buffer[start], body: buffer[at ..< at + length]))
				start = at + length
			}
			buffer.removeFirst(start)
			return packets
		}

		private static func read(first: UInt8, body: ArraySlice<UInt8>) throws -> Incoming {
			switch first >> 4 {
			case 2:
				guard body.count == 2 else { throw DecodeError.malformed }
				return .connack(returnCode: body[body.startIndex + 1])
			case 3:
				guard body.count >= 2 else { throw DecodeError.malformed }
				let topicLength = Int(body[body.startIndex]) << 8 | Int(body[body.startIndex + 1])
				var at = body.startIndex + 2
				guard body.endIndex - at >= topicLength else { throw DecodeError.malformed }
				let topic = String(decoding: body[at ..< at + topicLength], as: UTF8.self)
				at += topicLength
				// Above QoS 0 a packet id follows the topic. The board only asks
				// for QoS 0, but a broker is free to be asked otherwise.
				if (first >> 1) & 0x03 > 0 {
					guard body.endIndex - at >= 2 else { throw DecodeError.malformed }
					at += 2
				}
				return .publish(topic: topic, payload: Data(body[at...]))
			case 9:
				return .suback
			case 13:
				return .pingresp
			default:
				return .other(type: first >> 4)
			}
		}
	}
}
