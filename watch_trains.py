#!/usr/bin/env python3
import datetime
import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

import paho.mqtt.client as mqtt
import stomp

import passing_log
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
# This many unreadable frames in a row means the feed is garbled, not that one
# message was bad: drop the connection and start again.
GARBLED_FRAMES = 20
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
# The next train booked past Desborough, for the web page's board when none is
# about. Worked out again this often.
MQTT_NEXT_TOPIC = "trains/next"
NEXT_INTERVAL_SECONDS = 60

# A row for every train past Desborough in DATA_DIR/passings.db (see
# passing_log.py), for working out busy times. Saved in one batch every
# PASSING_FLUSH_SECONDS and on shutdown. DATA_DIR=off turns it off. Under
# Docker, map a host folder to /app/data or the file goes with the container.
DATA_DIR = os.getenv("DATA_DIR", "data")
PASSING_FLUSH_SECONDS = int(os.getenv("PASSING_FLUSH_SECONDS", str(passing_log.FLUSH_SECONDS)))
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


# Trains that stepped off the map partway along a line, so we can log the
# berths they used and how long they were missing. A mid-route gap means a
# berth is missing from web/segments.json.
OFF_MAP: dict[str, dict[str, Any]] = {}
OFF_MAP_FORGET_SECONDS = 3600
# Shorter gaps fall between two publishes, so nobody sees them (X057 at
# Kettering North Jn is a 0-second hop for ~50 trains a day).
OFF_MAP_LOG_MIN_GAP_SECONDS = PUBLISH_INTERVAL_SECONDS


# A train that hasn't stepped for this long comes off the map. During
# engineering work signallers can leave descriptions in berths for a day or
# more (12-13 Dec 2026: six on the Down Fast north of Kettering, cleared only
# when 1D93 drove through them). Trains turning round at Corby or stabled at
# Kettering sit for 20-30 minutes, so they stay. A dropped train that does
# move later comes straight back with its next step.
STALE_SECONDS = int(os.getenv("STALE_SECONDS", "3600"))
LAST_MOVED: dict[str, float] = {}  # headcode -> when the TD last stepped or interposed it


def drop_stale(segments: dict[str, Any], now: "float | None" = None, max_age: float = STALE_SECONDS) -> list[str]:
    """Take trains that haven't moved for max_age seconds off the map. Returns their headcodes."""
    now = time.time() if now is None else now
    dropped = []
    for seg_id, seg in segments.items():
        for train in list(seg["trains"]):
            moved = LAST_MOVED.setdefault(train, now)
            if now - moved > max_age:
                seg["trains"].remove(train)
                dropped.append(train)
                logging.info("train_stale seg=%s train=%s idle=%ss", seg_id, train, round(now - moved))
    on_map = {t for seg in segments.values() for t in seg["trains"]}
    for train in [t for t in LAST_MOVED if t not in on_map]:
        del LAST_MOVED[train]
    return dropped


def _is_line_end(segments: dict[str, Any], seg_id: str) -> bool:
    line = segments[seg_id]["name"]
    ids = [sid for sid, seg in segments.items() if seg["name"] == line]
    return seg_id in (ids[0], ids[-1])


def _track_off_map(train: str, action: dict[str, Any], segments: dict[str, Any],
                   left: "str | None", entered: "str | None") -> None:
    now = time.time()
    berth = f"{action.get('area_id', '?')}:{action['to']}"
    if left and not entered:
        if _is_line_end(segments, left):
            return  # normal exit at the end of a line
        for stale in [t for t, o in OFF_MAP.items() if now - o["since"] > OFF_MAP_FORGET_SECONDS]:
            del OFF_MAP[stale]
        OFF_MAP[train] = {"since": now, "left": left, "berths": [berth]}
    elif not left and not entered and train in OFF_MAP:
        OFF_MAP[train]["berths"] = (OFF_MAP[train]["berths"] + [berth])[-10:]
    elif entered and train in OFF_MAP:
        gone = OFF_MAP.pop(train)
        gap = now - gone["since"]
        if gap >= OFF_MAP_LOG_MIN_GAP_SECONDS:
            logging.warning("train_gap train=%s left=%s entered=%s gap=%ss via=%s",
                            train, gone["left"], entered, round(gap), ",".join(gone["berths"]))


# Segment state
def to_segment(action: dict[str, Any], segments: dict[str, Any], on_replaced: Any = None) -> "str | None":
    """Apply one TD step. Returns the segment id if the train moved into a new one.

    on_replaced(seg_id, old_headcodes, renamed) is called when the train takes
    a segment over from others. `renamed` is true when it was interposed (no
    `from`) rather than stepping in from elsewhere on the map: a headcode
    change in place, as when a train turns round in a platform.
    """
    train = action.get("descr")
    if not train:
        return None

    if "to" in action:
        LAST_MOVED[train] = time.time()
        signal = action["to"]
        current_segment = next(
            ((name, seg) for name, seg in segments.items() if train in seg["trains"]),
            None,
        )
        target_segment = next(
            ((name, seg) for name, seg in segments.items() if signal in seg["signals"]),
            None,
        )

        # A step onto a berth we don't map only takes the train off the map if
        # it comes from the berth we have it in. Near the KG/WG boundary each
        # TD also tracks its own copy of the other's berths (WG: K081, K191;
        # KG: W214, W218), and the copy stepping or being interposed used to
        # blank the train until the next real step.
        if current_segment and not target_segment and action.get("from") not in current_segment[1]["signals"]:
            return None

        if current_segment:
            current_segment[1]["trains"].remove(train)
        if target_segment:
            replaced = [t for t in target_segment[1]["trains"] if t != train]
            if replaced:
                logging.info("train_replaced seg=%s old=%s new=%s berth=%s:%s",
                             target_segment[0], ",".join(replaced), train, action.get("area_id", "?"), signal)
                if on_replaced is not None:
                    on_replaced(target_segment[0], replaced, current_segment is None and not action.get("from"))
            target_segment[1]["trains"].clear()
            target_segment[1]["trains"].append(train)
        _track_off_map(train, action, segments,
                       current_segment[0] if current_segment else None,
                       target_segment[0] if target_segment else None)
        if target_segment and (not current_segment or current_segment[0] != target_segment[0]):
            return target_segment[0]
        return None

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
    return None


def td_time(action: dict[str, Any]) -> "float | None":
    """When the TD says a step happened (it sends milliseconds since 1970)."""
    try:
        return int(action["time"]) / 1000
    except (KeyError, TypeError, ValueError):
        return None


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
                 info: "train_info.TrainInfo | None" = None,
                 passings: "passing_log.PassingLog | None" = None):
        self.conn = conn
        self.destination = destination
        self.segments = segments
        self.info = info
        self.passings = passings
        # Counted here (STOMP thread), read and reset by the status line.
        self.frames = 0
        self.moves = 0
        self.bad = 0
        # Unreadable frames since the last good one (see GARBLED_FRAMES).
        self.bad_streak = 0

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
            if self.passings is not None:
                self.passings.alive()
        try:
            data = json.loads(frame.body)
        except json.JSONDecodeError:
            self.bad += 1
            self.bad_streak += 1
            logging.warning("stomp_bad_json length=%s", len(frame.body or ""))
            return
        self.bad_streak = 0

        if is_movements:
            if self.info is not None:
                self.info.on_messages(data)
            return

        actions = extract_actions_from_td_batch(data)
        if actions and self.passings is not None:
            self.passings.alive(ours=True)  # our areas are sending, heartbeats included
        for action in actions:
            self.moves += 1
            renames: list[tuple[str, list[str], bool]] = []
            entered = to_segment(action, self.segments, lambda *r: renames.append(r))
            if self.passings is None:
                continue
            when = td_time(action)
            renamed_in = False
            for seg_id, old, renamed in renames:
                if renamed:
                    renamed_in = True
                    self.passings.renamed_in_place(seg_id, old)
            if entered in self.passings.watched:
                train = action["descr"]
                described = self.info.describe(train) if self.info is not None else None
                self.passings.entered(train, entered, described, when, renamed_in=renamed_in)

    def on_error(self, frame: Any) -> None:
        # Network Rail puts the reason in the "message" header; the body is usually empty.
        headers = getattr(frame, "headers", {}) or {}
        logging.error("stomp_error message=%s body=%s", headers.get("message"), getattr(frame, "body", frame))

    def on_disconnected(self) -> None:
        logging.warning("stomp_disconnected")


def open_stomp_connection(listener: Listener) -> stomp.Connection:
    conn = stomp.Connection([(HOST, PORT)], heartbeats=HEARTBEATS_MS)
    conn.set_listener("", listener)
    listener.conn = conn
    return conn


def close_stomp_connection(conn: "stomp.Connection | None") -> None:
    """End a connection for good: no more frames for the listener, reader thread stops."""
    if conn is None:
        return
    try:
        if conn.get_listener("") is not None:
            conn.remove_listener("")
        conn.transport.disconnect_socket()
    except Exception as exc:
        logging.warning("stomp_close_failed error=%s", exc)


def ensure_stomp_connection(conn: "stomp.Connection | None", listener: Listener,
                            retry_state: dict[str, Any]) -> "stomp.Connection | None":
    """The connection to use from now on: the one given while it is up, otherwise a new one.

    Never connect() the same Connection twice. If its old reader thread is
    still alive (busy in on_message when a heartbeat timeout closed the
    socket, or left from a connect that timed out), stomp.py lets it read the
    new socket alongside the new thread. Each then gets half of every frame,
    nothing parses, and it stays that way until the process is restarted:
    the map goes empty while the connection reads as up.
    """
    if conn is not None and conn.is_connected():
        if listener.bad_streak < GARBLED_FRAMES:
            return conn
        logging.error("stomp_garbled bad_frames_in_a_row=%s reconnecting", listener.bad_streak)
        listener.bad_streak = 0

    now = time.time()
    if now < retry_state["next_try_at"]:
        return conn

    close_stomp_connection(conn)
    conn = open_stomp_connection(listener)
    try:
        logging.info("stomp_connect_attempt host=%s port=%s", HOST, PORT)
        conn.connect(NETWORK_RAIL_USERNAME, NETWORK_RAIL_PASSWORD, wait=True)
        if conn.is_connected():
            retry_state["ever_connected"] = True
            reset_retry(retry_state)
            logging.info("stomp_connected host=%s port=%s", HOST, PORT)
            return conn
        schedule_retry(retry_state, now, "stomp_reconnect_scheduled")
    except Exception as exc:
        logging.error("stomp_connect_failed error=%s", exc)
        schedule_retry(retry_state, now, "stomp_reconnect_scheduled")
    close_stomp_connection(conn)
    return conn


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


def mark_stops(stops: list[dict[str, Any]], line: str, index: int, places: dict[str, int]) -> list[dict[str, Any]]:
    """A train's stops, each marked `passed` or `here` from where it is on the map.

    The train is in segment `index` of `line`; `places` gives the segment of
    each station on that line. A train on the map is past every stop before
    our area and short of every stop after it. In between, the map says.
    """
    down = passing_log.DIRECTIONS.get(line) == "down"  # down trains run up the segment numbers
    marks: list[Any] = []
    for stop in stops:
        where = stop.get("where")
        if where in ("before", "after"):
            marks.append(where == "before")
        elif where in places:
            at = places[where]
            marks.append("here" if at == index else (index > at if down else index < at))
        elif where:
            # A station on the other pair of lines. The pairs part north of
            # Kettering, so it is still ahead of a down train and behind an up one.
            marks.append(not down)
        else:
            marks.append(None)  # a stop in our area that isn't on the map

    # Stops are in running order: everything up to the last one passed, or
    # short of the one it is at, is passed. (The line can't be relied on for
    # that: a train from London can end its run in Corby's up platform.)
    last_passed = max((i if mark is True else i - 1 for i, mark in enumerate(marks) if mark in (True, "here")), default=-1)
    marked = []
    for i, (stop, mark) in enumerate(zip(stops, marks)):
        item = {"name": stop["name"], "time": stop["time"]}
        if i <= last_passed:
            item["passed"] = True
        elif mark == "here":
            item["here"] = True
        marked.append(item)
    return marked


def build_info_payload(segments: dict[str, Any], info: "train_info.TrainInfo") -> dict[str, Any]:
    """What we know about each train on the map, keyed by headcode."""
    # Where each segment is along its line, and where the stations are.
    index: dict[str, int] = {}
    places: dict[str, dict[str, int]] = {}
    for seg_id, seg in segments.items():
        line = seg["name"]
        index[seg_id] = sum(1 for other in index if segments[other]["name"] == line)
        for place, berth in passing_log.PLACES.get(line, {}).items():
            if berth in seg["signals"]:
                places.setdefault(line, {})[place] = index[seg_id]

    payload: dict[str, Any] = {}
    for seg_id, seg in segments.items():
        for headcode in seg["trains"]:
            described = info.describe(headcode)
            if not described:
                continue
            # `due` is the time past Desborough; this is the same for the stations.
            times = info.times(headcode)
            if times:
                described["at"] = times
            stops = info.stops(headcode)
            if stops:
                described["stops"] = mark_stops(stops, seg["name"], index[seg_id], places.get(seg["name"], {}))
            payload[headcode] = described
    return payload


def build_next_payload(info: "train_info.TrainInfo") -> dict[str, Any]:
    """The next train booked past Desborough and which way it runs, or {} if none is known."""
    found = info.next_home()
    if found is None:
        return {}
    direction = passing_log.booked_direction(found.pop("at"))
    return dict(found, direction=direction) if direction else found


def log_status(stomp_conn: "stomp.Connection | None", mqtt_client: mqtt.Client, listener: Listener) -> None:
    frames, moves, bad = listener.frames, listener.moves, listener.bad
    listener.frames = listener.moves = listener.bad = 0
    trains = sum(len(seg["trains"]) for seg in SEGMENTS.values())
    # frames=0 while connected means Network Rail has stopped sending.
    level = logging.WARNING if frames == 0 or bad or not mqtt_client.is_connected() else logging.INFO
    logging.log(
        level,
        "status stomp=%s mqtt=%s td_frames=%s our_moves=%s bad_frames=%s trains_on_map=%s window=%ss",
        "up" if stomp_conn is not None and stomp_conn.is_connected() else "down",
        "up" if mqtt_client.is_connected() else "down",
        frames, moves, bad, trains, STATUS_INTERVAL_SECONDS,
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

    passings = None
    if DATA_DIR.lower() not in ("", "0", "off", "false", "no"):
        passings = passing_log.PassingLog(Path(DATA_DIR), SEGMENTS, PASSING_FLUSH_SECONDS)
        logging.info("passing_log file=%s every=%ss", passings.path.resolve(), PASSING_FLUSH_SECONDS)
    listener = Listener(None, DESTINATION, SEGMENTS, info, passings)
    stomp_conn = None  # made by ensure_stomp_connection, a new one for every connect
    stomp_retry = new_retry_state()
    next_status_at = time.time() + STATUS_INTERVAL_SECONDS
    next_booked_at = 0.0

    # `docker stop` sends SIGTERM, which by default ends Python without
    # running `finally`, so unsaved passings would be lost on every update.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    try:
        while True:
            stomp_conn = ensure_stomp_connection(stomp_conn, listener, stomp_retry)

            if time.time() >= next_status_at:
                log_status(stomp_conn, mqtt_client, listener)
                next_status_at = time.time() + STATUS_INTERVAL_SECONDS

            drop_stale(SEGMENTS)

            if PRINT_SEGMENTS:
                print("\n//// TRAINS ////", datetime.datetime.now().strftime("%H:%M:%S"))
                print_segments(SEGMENTS)

            if mqtt_client.is_connected():
                try:
                    publish_snapshot(mqtt_client, SEGMENTS)
                    if info is not None:
                        mqtt_client.publish(MQTT_INFO_TOPIC, json.dumps(build_info_payload(SEGMENTS, info)), qos=0, retain=True)
                        if time.time() >= next_booked_at:
                            mqtt_client.publish(MQTT_NEXT_TOPIC, json.dumps(build_next_payload(info)), qos=0, retain=True)
                            next_booked_at = time.time() + NEXT_INTERVAL_SECONDS
                except Exception as exc:
                    logging.error("mqtt_publish_failed error=%s", exc)
            else:
                logging.debug("mqtt_not_connected skipping_publish")

            if passings is not None:
                passings.flush_if_due()

            time.sleep(PUBLISH_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        logging.info("shutdown_requested")
    finally:
        try:
            if stomp_conn is not None:
                stomp_conn.disconnect()
        except Exception:
            pass

        # After STOMP, so no passing arrives once the last batch is saved.
        if passings is not None:
            passings.flush(final=True)

        try:
            mqtt_client.loop_stop()
            mqtt_client.disconnect()
        except Exception:
            pass


if __name__ == "__main__":
    main()
