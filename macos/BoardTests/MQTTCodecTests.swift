import Foundation
import Testing
@testable import Board

@Test func connectPacketCarriesTheLogin() {
	#expect(MQTT.connect(clientID: "ab", username: "u", password: "pw", keepAlive: 30) == Data([
		0x10, 21,
		0, 4, 0x4D, 0x51, 0x54, 0x54, // "MQTT"
		4, // protocol level 3.1.1
		0xC2, // username, password, clean session
		0, 30,
		0, 2, 0x61, 0x62,
		0, 1, 0x75,
		0, 2, 0x70, 0x77,
	]))
	// No login: neither flag, and nothing after the client id.
	#expect(MQTT.connect(clientID: "ab", username: "", password: "ignored", keepAlive: 30) == Data([
		0x10, 14, 0, 4, 0x4D, 0x51, 0x54, 0x54, 4, 0x02, 0, 30, 0, 2, 0x61, 0x62,
	]))
}

@Test func subscribePacketAsksForEachTopicAtQoS0() {
	#expect(MQTT.subscribe(packetID: 1, topics: ["a/b", "c"]) == Data([
		0x82, 12, 0, 1,
		0, 3, 0x61, 0x2F, 0x62, 0,
		0, 1, 0x63, 0,
	]))
}

@Test func longPacketsSpreadTheirLengthOverMoreBytes() throws {
	// 127 fits one length byte; 128 needs two (0x80 0x01); 16384 needs three.
	for (size, header) in [(127, [UInt8(0x7F)]), (128, [0x80, 0x01]), (16_384, [0x80, 0x80, 0x01])] {
		// Topic "t" takes 3 bytes of the body.
		let payload = Data(repeating: 0x78, count: size - 3)
		var decoder = MQTT.Decoder()
		let packets = try decoder.feed(Data([0x30] + header + [0, 1, 0x74]) + payload)
		#expect(packets == [.publish(topic: "t", payload: payload)])
	}
}

@Test func packetsCutAnywhereAreJoinedUp() throws {
	let stream = Data([
		0x20, 2, 0, 0, // CONNACK, accepted
		0x90, 3, 0, 1, 0, // SUBACK
		0x30, 7, 0, 3, 0x61, 0x2F, 0x62, 0x68, 0x69, // PUBLISH a/b "hi"
		0xD0, 0, // PINGRESP
	])
	let whole: [MQTT.Incoming] = [.connack(returnCode: 0), .suback, .publish(topic: "a/b", payload: Data("hi".utf8)), .pingresp]

	var decoder = MQTT.Decoder()
	#expect(try decoder.feed(stream) == whole)

	// One byte at a time, as a slow network might deliver it.
	var slow = MQTT.Decoder()
	var packets: [MQTT.Incoming] = []
	for byte in stream { packets += try slow.feed(Data([byte])) }
	#expect(packets == whole)
}

@Test func publishAboveQoS0SkipsItsPacketID() throws {
	var decoder = MQTT.Decoder()
	let packets = try decoder.feed(Data([0x32, 6, 0, 1, 0x74, 0, 9, 0x78]))
	#expect(packets == [.publish(topic: "t", payload: Data("x".utf8))])
}

@Test func refusedLoginAndNonsenseAreReported() throws {
	var decoder = MQTT.Decoder()
	#expect(try decoder.feed(Data([0x20, 2, 0, 5])) == [.connack(returnCode: 5)])

	// A length that never ends is not MQTT.
	var broken = MQTT.Decoder()
	#expect(throws: MQTT.DecodeError.self) { try broken.feed(Data([0x30, 0xFF, 0xFF, 0xFF, 0xFF, 0x01])) }
}
