import Foundation
import Testing
@testable import Board

private let token = "a-token"

private func url(_ address: String) -> String? {
	TrackerServer(address: address, token: token).url?.absoluteString
}

@Test func addressIsFilledIn() {
	#expect(url("https://trains.example.com/mcp") == "https://trains.example.com/mcp")
	#expect(url(" trains.example.com ") == "https://trains.example.com/mcp")
	#expect(url("https://trains.example.com/") == "https://trains.example.com/mcp")
	#expect(url("") == nil)
	#expect(!TrackerServer(address: "trains.example.com").isSet)
}

@Test func theTokenIsNeverSentInTheClearOverTheInternet() {
	#expect(url("http://trains.example.com/mcp") == nil)
	#expect(url("http://10.example.com/mcp") == nil)
	#expect(url("ftp://trains.example.com") == nil)
	#expect(url("http://localhost:1857") == "http://localhost:1857/mcp")
	#expect(url("http://10.0.0.5:1857/mcp") == "http://10.0.0.5:1857/mcp")
}

@Test func requestAsksForThePlace() throws {
	let request = try #require(TrackerServer(address: "trains.example.com", token: token).request(for: .marketHarborough))
	#expect(request.httpMethod == "POST")
	#expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer a-token")
	let body = try #require(JSONSerialization.jsonObject(with: request.httpBody ?? Data()) as? [String: Any])
	#expect(body["method"] as? String == "tools/call")
	let params = try #require(body["params"] as? [String: Any])
	#expect(params["name"] as? String == "get_trains_now")
	#expect(params["arguments"] as? [String: String] == ["place": "Market Harborough"])
}

private func answer(_ text: String, isError: Bool = false) throws -> Data {
	try JSONSerialization.data(withJSONObject: [
		"jsonrpc": "2.0", "id": 1, "result": ["content": [["type": "text", "text": text]], "isError": isError],
	])
}

@Test func answerIsRead() throws {
	// As the server sends it, fields the board has no use for included.
	let data = try answer(#"""
	{"now":"2026-12-22T22:43:09+00:00","live":true,"place":"Kettering","trains":[
	 {"headcode":"1Y65","kind":"express passenger","location":"Between Wellingborough and Kettering","line":"Down Slow",
	  "direction":"northbound","from":"London St Pancras","to":"Corby","operator":"East Midlands Railway","late":3,
	  "due":"22:47","expected":"22:50","stops":[{"name":"Kettering","time":"22:47"}],"segments_to_go":2,"calls_here":true},
	 {"headcode":"6M20","kind":"freight","location":"Corby","line":"Down Slow","direction":"northbound"}]}
	"""#)
	let board = try TrackerServer.board(from: data, status: 200)
	#expect(board.live && board.place == "Kettering")
	#expect(board.trains == [
		Train(headcode: "1Y65", line: "Down Slow", direction: "northbound", from: "London St Pancras", to: "Corby", due: "22:47", expected: "22:50", late: 3, segmentsToGo: 2, callsHere: true),
		Train(headcode: "6M20", line: "Down Slow", direction: "northbound"),
	])
}

@Test func whatWentWrongIsTold() throws {
	func problem(_ data: Data, _ status: Int) -> TrackerServer.Problem? {
		do throws(TrackerServer.Problem) { _ = try TrackerServer.board(from: data, status: status); return nil } catch { return error }
	}
	#expect(problem(Data(), 401) == .refused)
	#expect(problem(Data(), 404) == .notATracker)
	#expect(problem(Data(), 530) == .serverError(530))
	#expect(problem(Data("<html>".utf8), 200) == .notATracker)
	#expect(try problem(answer("no broker", isError: true), 200) == .tracker("no broker"))
	#expect(try problem(answer("{}"), 200) == .notATracker)
	#expect(problem(Data(#"{"jsonrpc":"2.0","id":1,"error":{"code":-32602,"message":"x"}}"#.utf8), 200) == .notATracker)
}
