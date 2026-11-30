import json
import os
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, Response, send_from_directory

load_dotenv()

app = Flask(__name__, static_folder=None)
WEB_DIR = Path(__file__).parent / "web"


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


@app.route("/<path:path>")
def static_proxy(path):
	return send_from_directory(WEB_DIR, path)


if __name__ == "__main__":
	# Bind to all interfaces for LAN access
	app.run(host="0.0.0.0", port=int(os.getenv("WEB_PORT", "1857")))
