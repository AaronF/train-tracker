import json
import os
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, Response, abort, jsonify, request, send_from_directory

import busy
import unusual

load_dotenv()

app = Flask(__name__, static_folder=None)
WEB_DIR = Path(__file__).parent / "web"
# The backend's passings.db. Under Docker, mount the backend's data folder at
# /app/data here too (read-only is enough).
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))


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
	return send_from_directory(WEB_DIR, "map.html")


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
	# Bind to all interfaces for LAN access
	app.run(host="0.0.0.0", port=int(os.getenv("WEB_PORT", "1857")))
