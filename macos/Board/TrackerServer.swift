import Foundation

/// Where the tracker's MCP endpoint is and the token that opens it, and the
/// one call the app makes to it.
///
/// MCP is JSON-RPC over HTTP. The tracker's server keeps no sessions, so a
/// tools/call can be sent on its own, without the handshake a chat would do.
struct TrackerServer: Equatable, Sendable {
	/// As entered in Settings.
	var address = ""
	var token = ""

	/// Why there is no board.
	enum Problem: Error, Equatable {
		/// No answer: no internet, or the server is out of reach.
		case unreachable
		/// The token is wrong.
		case refused
		/// Something answered, but not a tracker with /mcp turned on.
		case notATracker
		/// The server or the tunnel in front of it is in trouble.
		case serverError(Int)
		/// The tracker answered that it could not say, in its own words.
		case tracker(String)
	}

	var isSet: Bool { url != nil && !token.isEmpty }

	/// The address in full: https and /mcp are filled in if left out. The token
	/// goes with every request, so plain http is only for a server on this
	/// Mac or the home network.
	var url: URL? {
		var text = address.trimmingCharacters(in: .whitespacesAndNewlines)
		guard !text.isEmpty else { return nil }
		if !text.contains("://") { text = "https://" + text }
		guard var parts = URLComponents(string: text), let host = parts.host, !host.isEmpty else { return nil }
		guard parts.scheme == "https" || (parts.scheme == "http" && Self.isLocal(host)) else { return nil }
		if parts.path.isEmpty || parts.path == "/" { parts.path = "/mcp" }
		return parts.url
	}

	private static func isLocal(_ host: String) -> Bool {
		host == "localhost" || host.hasSuffix(".local") || host.wholeMatch(of: #/(127|10|192\.168|172\.(1[6-9]|2\d|3[01]))\.[\d.]+/#) != nil
	}

	/// Asks for the trains near a place.
	func request(for place: Place) -> URLRequest? {
		guard let url, !token.isEmpty else { return nil }
		var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 20)
		request.httpMethod = "POST"
		request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
		request.setValue("application/json", forHTTPHeaderField: "Content-Type")
		request.setValue("application/json, text/event-stream", forHTTPHeaderField: "Accept")
		request.httpBody = try? JSONSerialization.data(withJSONObject: [
			"jsonrpc": "2.0", "id": 1, "method": "tools/call",
			"params": ["name": "get_trains_now", "arguments": ["place": place.rawValue]],
		])
		return request
	}

	/// Reads the answer.
	static func board(from data: Data, status: Int) throws(Problem) -> Board {
		switch status {
		case 200: break
		case 401, 403: throw .refused
		case 500...: throw .serverError(status)
		default: throw .notATracker
		}
		struct Answer: Decodable {
			struct Result: Decodable {
				struct Content: Decodable { var text: String? }
				var content: [Content]
				var isError: Bool?
			}
			var result: Result?
		}
		guard let result = (try? JSONDecoder().decode(Answer.self, from: data))?.result,
		      let text = result.content.first?.text else { throw .notATracker }
		if result.isError == true { throw .tracker(text) }
		guard let board = try? JSONDecoder().decode(Board.self, from: Data(text.utf8)) else { throw .notATracker }
		return board
	}
}
