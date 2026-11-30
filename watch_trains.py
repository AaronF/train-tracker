#!/usr/bin/env python3
import datetime
import json
import logging
import os
import sys
import threading
import time
from typing import Any

from dotenv import load_dotenv

import paho.mqtt.client as mqtt
import stomp

import segment_maker
import train_info

load_dotenv()

# ====== Config ======
HOST = "publicdatafeeds.networkrail.co.uk"
PORT = 61618
DESTINATION = "/topic/TD_ALL_SIG_AREA"

AREA = ["KG", "WG"]
HEARTBEATS_MS = (15000, 15000)

NETWORK_RAIL_USERNAME = os.getenv("NETWORK_RAIL_USERNAME")
NETWORK_RAIL_PASSWORD = os.getenv("NETWORK_RAIL_PASSWORD")

MQTT_HOST = os.getenv("MQTT_HOST")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USERNAME")
MQTT_PASS = os.getenv("MQTT_PASSWORD")
MQTT_TOPIC = "trains/segments"
MQTT_TOPIC_BASE = "trains/segments"

RETRY_BACKOFF_START = 1
RETRY_BACKOFF_MAX = 60
PUBLISH_INTERVAL_SECONDS = 5

# Text map of every line each publish. On by default in a terminal, off under
# Docker (no TTY), where it buried real log lines. PRINT_SEGMENTS=1/0 overrides.
_print_env = os.getenv("PRINT_SEGMENTS")
PRINT_SEGMENTS = sys.stdout.isatty() if _print_env is None else _print_env.lower() in ("1", "true", "yes")

# One summary line this often, so a silent stall (no TD data, MQTT down) shows
# up in the logs instead of only as an empty map.
STATUS_INTERVAL_SECONDS = int(os.getenv("STATUS_INTERVAL_SECONDS", "600"))

# Origin, destination and lateness for each train (see train_info.py), from
# the daily schedule files and the Train Movements topic. TRAIN_INFO=0 turns
# it off. SCHEDULE_FILES picks the files: East Midlands Railway plus freight
# covers these lines without downloading every operator's timetable.
TRAIN_INFO = os.getenv("TRAIN_INFO", "1").lower() in ("1", "true", "yes")
SCHEDULE_FILES = [f.strip() for f in os.getenv("SCHEDULE_FILES", "CIF_EM_TOC_FULL_DAILY,CIF_FREIGHT_FULL_DAILY").split(",") if f.strip()]
MQTT_INFO_TOPIC = "trains/info"
# =====================

# Logs go to stdout (Docker rotates them). LOG_FILE=path appends to a file
# instead. Messages are capped at 500 chars: stomp.py's own warnings can quote
# whole multi-KB TD frames. %(name)s tells our lines ("root") from stomp.py's.
LOG_FILE = os.getenv("LOG_FILE")
LOG_FORMAT = "[%(asctime)s] %(levelname)s %(name)s: %(message).500s"
if LOG_FILE:
    logging.basicConfig(filename=LOG_FILE, encoding="utf-8", level=logging.INFO, format=LOG_FORMAT)
else:
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format=LOG_FORMAT)

SEGMENTS = segment_maker.make_segments()
TD_MESSAGE_TYPES = ("CA_MSG", "CB_MSG", "CC_MSG", "CT_MSG")


def new_retry_state() -> dict[str, Any]:
    return {
        "next_try_at": 0.0,
        "delay": RETRY_BACKOFF_START,
        "ever_connected": False,
    }


def schedule_retry(retry_state: dict[str, Any], now: float, event_name: str) -> None:
    delay = retry_state["delay"]
    retry_state["next_try_at"] = now + delay
    retry_state["delay"] = min(delay * 2, RETRY_BACKOFF_MAX)
    logging.info("%s delay=%ss", event_name, delay)


def reset_retry(retry_state: dict[str, Any]) -> None:
    retry_state["next_try_at"] = 0.0
    retry_state["delay"] = RETRY_BACKOFF_START


# Segment state
def to_segment(action: dict[str, Any], segments: dict[str, Any]) -> None:
    train = action.get("descr")
    if not train:
        return

    if "to" in action:
        signal = action["to"]
        current_segment = next(
            ((name, seg) for name, seg in segments.items() if train in seg["trains"]),
            None,
        )
        target_segment = next(
            ((name, seg) for name, seg in segments.items() if signal in seg["signals"]),
            None,
        )

        if current_segment:
            current_segment[1]["trains"].remove(train)
        if target_segment:
            target_segment[1]["trains"].clear()
            target_segment[1]["trains"].append(train)
        return

    # Cancel (from only): remove the train only if it's still in the segment
    # holding the cancelled berth. At a TD boundary the old TD cancels its copy
    # after the new TD has already stepped the train on (KG cancels W201 after
    # WG moves 0201 -> 0205 at Desborough), which used to blank the train
    # until its next step.
    if "from" in action:
        berth = action["from"]
        for segment in segments.values():
            if train in segment["trains"] and berth in segment["signals"]:
                segment["trains"].remove(train)
                break


def extract_actions_from_td_batch(data: Any) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    if not isinstance(data, list):
        return actions

    for item in data:
        if not isinstance(item, dict):
            continue

        should_apply = False
        for key, value in item.items():
            if key in TD_MESSAGE_TYPES and isinstance(value, dict) and value.get("area_id") in AREA:
                should_apply = True
                break

        if not should_apply:
            continue

        for action in item.values():
            if isinstance(action, dict):
                actions.append(action)

    return actions


def build_segments_payload(segments: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for seg_id, seg in segments.items():
        payload[seg_id] = {"trains": list(seg.get("trains", []))}
    return payload


def build_line_payloads(segments: dict[str, Any]) -> dict[str, dict[str, Any]]:
    line_payloads: dict[str, dict[str, Any]] = {
        "line_1": {},
        "line_2": {},
        "line_3": {},
        "line_4": {},
    }
    for seg_id, seg in segments.items():
        line = seg.get("name")
        if line in line_payloads:
            line_payloads[line][seg_id] = {"trains": list(seg.get("trains", []))}
    return line_payloads


def print_segments(segments: dict[str, Any]) -> None:
    current_line = ""
    for _, seg in segments.items():
        if current_line != seg["name"]:
            print("\n", seg["name"])
            current_line = seg["name"]
        if not seg["trains"]:
            print("__", end="")
        else:
            print(seg["trains"], end="")
    print("\n")


# STOMP runtime
class Listener(stomp.ConnectionListener):
    def __init__(self, conn: stomp.Connection, destination: str, segments: dict[str, Any],
                 info: "train_info.TrainInfo | None" = None):
        self.conn = conn
        self.destination = destination
        self.segments = segments
        self.info = info
        # Counted here (STOMP thread), read and reset by the status line.
        self.frames = 0
        self.moves = 0

    def on_connected(self, frame: Any) -> None:
        self.conn.subscribe(destination=self.destination, id="td", ack="auto")
        logging.info("stomp_subscribed destination=%s", self.destination)
        if self.info is not None:
            self.conn.subscribe(destination=train_info.MOVEMENT_TOPIC, id="mvt", ack="auto")
            logging.info("stomp_subscribed destination=%s", train_info.MOVEMENT_TOPIC)

    def on_message(self, frame: Any) -> None:
        is_movements = (getattr(frame, "headers", None) or {}).get("subscription") == "mvt"
        if not is_movements:
            self.frames += 1  # the status line watches the TD feed only
        try:
            data = json.loads(frame.body)
        except json.JSONDecodeError:
            logging.warning("stomp_bad_json length=%s", len(frame.body or ""))
            return

        if is_movements:
            if self.info is not None:
                self.info.on_messages(data)
            return

        for action in extract_actions_from_td_batch(data):
            self.moves += 1
            to_segment(action, self.segments)

    def on_error(self, frame: Any) -> None:
        # Network Rail puts the reason in the "message" header; the body is usually empty.
        headers = getattr(frame, "headers", {}) or {}
        logging.error("stomp_error message=%s body=%s", headers.get("message"), getattr(frame, "body", frame))

    def on_disconnected(self) -> None:
        logging.warning("stomp_disconnected")


def ensure_stomp_connection(conn: stomp.Connection, retry_state: dict[str, Any]) -> None:
    if conn.is_connected():
        return

    now = time.time()
    if now < retry_state["next_try_at"]:
        return

    try:
        logging.info("stomp_connect_attempt host=%s port=%s", HOST, PORT)
        conn.connect(NETWORK_RAIL_USERNAME, NETWORK_RAIL_PASSWORD, wait=True)
        if conn.is_connected():
            retry_state["ever_connected"] = True
            reset_retry(retry_state)
            logging.info("stomp_connected host=%s port=%s", HOST, PORT)
            return
        schedule_retry(retry_state, now, "stomp_reconnect_scheduled")
    except Exception as exc:
        logging.error("stomp_connect_failed error=%s", exc)
        schedule_retry(retry_state, now, "stomp_reconnect_scheduled")


# MQTT runtime
def make_mqtt_client() -> mqtt.Client:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if MQTT_USER and MQTT_PASS:
        client.username_pw_set(MQTT_USER, MQTT_PASS)

    def on_connect(_client: mqtt.Client, _userdata: Any, _flags: Any, reason_code: int, _properties: Any = None) -> None:
        if reason_code == 0:
            logging.info("mqtt_connected host=%s port=%s", MQTT_HOST, MQTT_PORT)
        else:
            logging.error("mqtt_connect_failed reason_code=%s", reason_code)

    # VERSION2 signature has disconnect_flags. With the wrong arity paho raises
    # TypeError inside its network thread, killing it, so MQTT never recovers.
    def on_disconnect(_client: mqtt.Client, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any = None) -> None:
        if reason_code != 0:
            logging.warning("mqtt_disconnected reason_code=%s", reason_code)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect

    if not MQTT_HOST:
        logging.warning("mqtt_disabled reason=no_MQTT_HOST")
        return client

    # Set the host BEFORE starting the network thread, and let paho own all
    # reconnects. Starting the thread first meant its first reconnect() saw an
    # empty host, raised ValueError (paho only catches OSError) and the thread
    # died for good -- whenever the STOMP connect took >1s, as it does in Docker.
    client.reconnect_delay_set(min_delay=RETRY_BACKOFF_START, max_delay=RETRY_BACKOFF_MAX)
    logging.info("mqtt_connect_attempt host=%s port=%s", MQTT_HOST, MQTT_PORT)
    client.connect_async(MQTT_HOST, MQTT_PORT, keepalive=20)
    client.loop_start()
    return client


def publish_snapshot(client: mqtt.Client, segments: dict[str, Any]) -> None:
    for line_name, payload in build_line_payloads(segments).items():
        topic = f"{MQTT_TOPIC_BASE}/{line_name}"
        # Retained so a freshly loaded UI shows the current state immediately.
        client.publish(topic, json.dumps(payload), qos=0, retain=True)


def build_info_payload(segments: dict[str, Any], info: "train_info.TrainInfo") -> dict[str, Any]:
    """What we know about each train on the map, keyed by headcode."""
    payload: dict[str, Any] = {}
    for seg in segments.values():
        for headcode in seg["trains"]:
            described = info.describe(headcode)
            if described:
                payload[headcode] = described
    return payload


def log_status(stomp_conn: stomp.Connection, mqtt_client: mqtt.Client, listener: Listener) -> None:
    frames, moves = listener.frames, listener.moves
    listener.frames = listener.moves = 0
    trains = sum(len(seg["trains"]) for seg in SEGMENTS.values())
    # frames=0 while connected means Network Rail has stopped sending.
    level = logging.WARNING if frames == 0 or not mqtt_client.is_connected() else logging.INFO
    logging.log(
        level,
        "status stomp=%s mqtt=%s td_frames=%s our_moves=%s trains_on_map=%s window=%ss",
        "up" if stomp_conn.is_connected() else "down",
        "up" if mqtt_client.is_connected() else "down",
        frames, moves, trains, STATUS_INTERVAL_SECONDS,
    )


# Main loop
def main() -> None:
    mqtt_client = make_mqtt_client()

    info = None
    if TRAIN_INFO and NETWORK_RAIL_USERNAME and NETWORK_RAIL_PASSWORD:
        info = train_info.TrainInfo()
        threading.Thread(
            target=train_info.keep_schedules_fresh,
            args=(info, SCHEDULE_FILES, NETWORK_RAIL_USERNAME, NETWORK_RAIL_PASSWORD),
            name="schedules",
            daemon=True,
        ).start()

    stomp_conn = stomp.Connection([(HOST, PORT)], heartbeats=HEARTBEATS_MS)
    listener = Listener(stomp_conn, DESTINATION, SEGMENTS, info)
    stomp_conn.set_listener("", listener)
    stomp_retry = new_retry_state()
    next_status_at = time.time() + STATUS_INTERVAL_SECONDS

    try:
        while True:
            ensure_stomp_connection(stomp_conn, stomp_retry)

            if time.time() >= next_status_at:
                log_status(stomp_conn, mqtt_client, listener)
                next_status_at = time.time() + STATUS_INTERVAL_SECONDS

            if PRINT_SEGMENTS:
                print("\n//// TRAINS ////", datetime.datetime.now().strftime("%H:%M:%S"))
                print_segments(SEGMENTS)

            if mqtt_client.is_connected():
                try:
                    publish_snapshot(mqtt_client, SEGMENTS)
                    if info is not None:
                        mqtt_client.publish(MQTT_INFO_TOPIC, json.dumps(build_info_payload(SEGMENTS, info)), qos=0, retain=True)
                except Exception as exc:
                    logging.error("mqtt_publish_failed error=%s", exc)
            else:
                logging.debug("mqtt_not_connected skipping_publish")

            time.sleep(PUBLISH_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        logging.info("shutdown_requested")
    finally:
        try:
            stomp_conn.disconnect()
        except Exception:
            pass

        try:
            mqtt_client.loop_stop()
            mqtt_client.disconnect()
        except Exception:
            pass


if __name__ == "__main__":
    main()
