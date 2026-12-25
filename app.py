import hmac
import json
import os
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, Response, abort, jsonify, redirect, request, send_from_directory

import busy
import mcp_server
import unusual

load_dotenv()

app = Flask(__name__, static_folder=None)
WEB_DIR = Path(__file__).parent / "web"
# The backend's passings.db. Under Docker, mount the backend's data folder at
# /app/data here too (read-only is enough).
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))

# /mcp is the one path meant for the internet, through a Cloudflare Tunnel, so
# that Claude can reach it. It is off until MCP_TOKEN is set, and a token short
# enough to guess counts as none.
MCP_TOKEN = os.getenv("MCP_TOKEN", "").strip()
MCP_TOKEN_MIN_LENGTH = 32
CLOUDFLARE_HEADERS = ("Cf-Ray", "Cf-Connecting-Ip", "Cdn-Loop")


def mcp_enabled():
	return len(MCP_TOKEN) >= MCP_TOKEN_MIN_LENGTH


@app.before_request
def internet_gets_only_mcp():
	# Nothing else here has a sign-in, and /assets/config.js gives out the MQTT
	# password. Cloudflare adds these headers and a visitor can't remove them, so
	# even a tunnel pointed at the whole site serves /mcp and nothing else.
	if request.path != "/mcp" and any(h in request.headers for h in CLOUDFLARE_HEADERS):
		abort(404)


@app.route("/mcp", methods=["GET", "POST", "DELETE"])
def mcp_endpoint():
	# MCP's Streamable HTTP at its smallest: one JSON-RPC message per POST,
	# answered in the response. There is no event stream to GET or session to
	# DELETE, which clients must be told with a 405. (Left to Flask, GET would
	# fall through to static_proxy and be a 404.)
	if not mcp_enabled():
		abort(404)
	if request.method != "POST":
		return {"error": "Method not allowed"}, 405, {"Allow": "POST"}
	scheme, _, given = request.headers.get("Authorization", "").partition(" ")
	# compare_digest: the time taken mustn't show how much of a guess was right.
	if scheme.lower() != "bearer" or not hmac.compare_digest(given.strip().encode(), MCP_TOKEN.encode()):
		return {"error": "Unauthorized"}, 401, {"WWW-Authenticate": "Bearer"}
	message = request.get_json(silent=True)
	if message is None:
		return {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, 400
	if isinstance(message, list):  # a batch, which older protocol versions allow
		answers = [a for a in map(mcp_server.handle, message) if a is not None]
		return jsonify(answers) if answers else ("", 202)
	answer = mcp_server.handle(message)
	return ("", 202) if answer is None else jsonify(answer)


@app.route("/assets/config.js")
def mqtt_config():
	# Generated from the same .env as the backend, so no credentials file has
	# to live in web/ (or get baked into the image). The browser connects over
	# MQTT WebSockets, which is a different port from the backend's 1883.
	cfg = {
		"host": os.getenv("MQTT_WS_HOST") or os.getenv("MQTT_HOST", ""),
		"port": int(os.getenv("MQTT_WS_PORT", "1884")),
		"username": os.getenv("MQTT_WS_USERNAME") or os.getenv("MQTT_USERNAME", ""),
		"password": os.getenv("MQTT_WS_PASSWORD") or os.getenv("MQTT_PASSWORD", ""),
		"secure": os.getenv("MQTT_WS_SECURE", "false").lower() in ("1", "true", "yes"),
	}
	body = f"window.MQTT_CONFIG = {json.dumps(cfg)};\n"
	return Response(body, mimetype="application/javascript", headers={"Cache-Control": "no-store"})


@app.route("/")
def index():
	return send_from_directory(WEB_DIR, "index.html")


@app.route("/map")
def map_page():
	# The map is a view of the front page now. Old links still work.
	return redirect("/?view=map")


@app.route("/busy")
def busy_page():
	return send_from_directory(WEB_DIR, "busy.html")


@app.route("/api/busy")
def busy_summary():
	group = request.args.get("kind", "all")
	place = request.args.get("place", busy.HOME)
	if group not in busy.GROUPS or place not in busy.PLACE_ORDER:
		abort(400)
	response = jsonify(busy.load(DATA_DIR / "passings.db", group, place))
	response.headers["Cache-Control"] = "no-store"
	return response


@app.route("/api/recent")
def recent_trains():
	place = request.args.get("place", busy.HOME)
	if place not in busy.PLACE_ORDER:
		abort(400)
	response = jsonify({"place": place, "trains": busy.recent(DATA_DIR / "passings.db", place)})
	response.headers["Cache-Control"] = "no-store"
	return response


@app.route("/unusual")
def unusual_page():
	return send_from_directory(WEB_DIR, "unusual.html")


@app.route("/api/unusual")
def unusual_log():
	days = request.args.get("days", 30, type=int)
	if not 1 <= days <= 3660:
		abort(400)
	response = jsonify(unusual.load(DATA_DIR / "passings.db", days))
	response.headers["Cache-Control"] = "no-store"
	return response


@app.route("/<path:path>")
def static_proxy(path):
	return send_from_directory(WEB_DIR, path)


if __name__ == "__main__":
	from waitress import serve

	port = int(os.getenv("WEB_PORT", "1857"))
	if mcp_enabled():
		print("/mcp is on (MCP_TOKEN is set)")
	elif MCP_TOKEN:
		print(f"/mcp is OFF: MCP_TOKEN is shorter than {MCP_TOKEN_MIN_LENGTH} characters")
	print(f"Serving on http://0.0.0.0:{port}")
	# All interfaces, for LAN access. No request here has a body of any size.
	serve(app, host="0.0.0.0", port=port, threads=8, max_request_body_size=1024 * 1024)
