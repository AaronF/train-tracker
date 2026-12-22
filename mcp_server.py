"""The MCP tools that let a Claude chat ask about the trains. Read-only.

app.py serves these at POST /mcp (see "Asking Claude about the trains" in the
README). Claude calls connectors from Anthropic's servers, so that one path is
on the internet, through a Cloudflare Tunnel, behind a token.

The live tool listens to the MQTT broker for a few seconds; the others read
passings.db, as the /busy and /unusual pages do.

The protocol is written out rather than pulled in as an SDK: it needs four
methods (initialize, ping, tools/list, tools/call).
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import logging
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Optional

import paho.mqtt.client as mqtt

import busy
import segment_maker
import unusual
from passing_log import DB_NAME, DIRECTIONS, HOME, KINDS, PLACE_ORDER, PLACES
from train_info import LONDON

# Only tools are used, and those are unchanged across these versions. A client
# asking for a newer one is answered with the last, which it may accept.
PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")

LINE_NAMES = {"line_1": "Down Fast", "line_2": "Up Fast", "line_3": "Down Slow", "line_4": "Up Slow"}
HEADING = {"down": "northbound", "up": "southbound"}

# The backend publishes every 5 seconds, so this is long enough to hear it.
LIVE_WAIT_SECONDS = 8
MAX_TRAINS = 200
MAX_RANGE_DAYS = 366
CALENDAR_DAYS = 31

INSTRUCTIONS = """\
Trains on the Midland Main Line around Desborough, Northamptonshire, from the \
owner's own tracker, which reads Network Rail's signalling feed. It covers \
Wellingborough, Kettering, Desborough and Market Harborough, and the branch to \
Corby, and nothing beyond: it is not a national journey planner. \
Desborough is home, and what "here" means. Its station closed in 1968, so \
trains pass it and never call there. "Down" is northbound, away from London; \
"up" is southbound. A headcode such as 1D93 names a train: the first character \
is its class (1 express, 2 stopping, 4 and 6 to 8 freight, 5 empty coaches, 0 a \
locomotive on its own), and headcodes are reused, so one is only unique with \
its date and time. Origin and destination come from the timetables of East \
Midlands Railway and freight only; a train without them was not matched, which \
is common for freight and other operators. "late" is minutes at the last \
report, negative if early. "due" is the booked time past Desborough, estimated \
from the places either side. The log has gaps when the tracker or the feed was \
down: check the hours recorded before saying no trains ran. All times are UK \
local time, dates YYYY-MM-DD."""

READ_ONLY = {"readOnlyHint": True, "openWorldHint": False}
_PLACE = {"type": "string", "enum": PLACE_ORDER, "description": f"Default: {HOME}."}
_KIND = {"type": "string", "enum": list(busy.GROUPS),
         "description": "freight includes locomotives on their own. Default: all."}

TOOLS = [
    {
        "name": "get_trains_now",
        "annotations": READ_ONLY,
        "description": (
            "Every train on these lines right now: headcode, kind, where it is, which way it is "
            "going, and its origin, destination, stops and lateness when known. Use it for 'what "
            "is that train' and 'what is coming next'. segments_to_desborough counts signal "
            "sections still to go (0 is passing now; absent if it is not heading there). Takes up "
            "to 8 seconds. If live is false the positions may be old; say so."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "find_trains",
        "annotations": READ_ONLY,
        "description": (
            "Trains recorded passing one place over a range of days, with the time each passed. "
            "Use it for 'what went by at 3am', 'when did 1D93 last run' and 'how many freight "
            "trains yesterday'. matched is the full count; the list holds the latest "
            f"{MAX_TRAINS} at most, oldest first. The last 5 minutes or so may not be saved yet: use "
            "get_trains_now for those."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "place": _PLACE,
                "start": {"type": "string", "description": "First day, YYYY-MM-DD. Default: the end day."},
                "end": {"type": "string", "description": "Last day, YYYY-MM-DD. Default: today."},
                "kind": _KIND,
                "direction": {"type": "string", "enum": list(HEADING.values()), "description": "Default: both."},
                "headcode": {"type": "string", "description": "Such as 1D93."},
                "route": {"type": "string", "description": "Part of an origin or destination name, such as Sheffield."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_busy_times",
        "annotations": READ_ONLY,
        "description": (
            "How busy a place usually is: average trains in each hour of each weekday (24 figures "
            "from midnight, null where there is no data), trains a day, the busiest hours, and "
            f"totals for the last {CALENDAR_DAYS} days recorded. Only fully recorded hours count."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"place": _PLACE, "kind": _KIND},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_unusual_trains",
        "annotations": READ_ONLY,
        "description": (
            "The log of out-of-the-ordinary trains, newest first, with why each is there: specials "
            "and railtours, test trains, locomotives on their own, trains not in the timetable, and "
            "passenger trains on a new route. Regulars are left out."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"days": {"type": "integer", "minimum": 1, "maximum": MAX_RANGE_DAYS,
                                    "description": "How far back to look. Default: 30."}},
            "additionalProperties": False,
        },
    },
]


def _server_info() -> dict[str, Any]:
    info: dict[str, Any] = {"name": "train-tracker", "title": "Train Tracker", "version": "1.0.0"}
    # Claude takes an icon only inline, as a PNG of 64-128 px under 10 KB.
    try:
        png = (Path(__file__).parent / "web" / "mcp-icon.png").read_bytes()
    except OSError:
        return info
    info["icons"] = [{"src": "data:image/png;base64," + base64.b64encode(png).decode("ascii"), "mimeType": "image/png"}]
    return info


SERVER_INFO = _server_info()


class ToolError(Exception):
    """A failure the chat should be told about in words."""


class UnknownTool(Exception):
    pass


# --- Live trains --------------------------------------------------------------

def read_live(wait: float = LIVE_WAIT_SECONDS) -> dict[str, Any]:
    """{segments, info, live} from the broker.

    The topics are retained, so the broker answers at once even if the backend
    died hours ago. Only a message sent while we listen shows it is running,
    so wait for one per line; without them, `live` is False.
    """
    host = os.getenv("MQTT_HOST")
    if not host:
        raise ToolError("The tracker has no MQTT broker configured, so there is no live data.")
    segments: dict[str, Any] = {}
    info: dict[str, Any] = {}
    fresh: set[str] = set()
    failed: list[str] = []
    done = threading.Event()

    def on_connect(client: mqtt.Client, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any = None) -> None:
        if reason_code != 0:
            failed.append(str(reason_code))
            done.set()
            return
        client.subscribe([("trains/info", 0), ("trains/segments/+", 0)])

    def on_message(_client: mqtt.Client, _userdata: Any, message: mqtt.MQTTMessage) -> None:
        try:
            data = json.loads(message.payload)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        if message.topic == "trains/info":
            info.clear()
            info.update(data)
            return
        segments.update(data)
        if not message.retain:
            fresh.add(message.topic.rsplit("/", 1)[-1])
            if fresh >= set(LINE_NAMES):
                done.set()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if os.getenv("MQTT_USERNAME") and os.getenv("MQTT_PASSWORD"):
        client.username_pw_set(os.getenv("MQTT_USERNAME"), os.getenv("MQTT_PASSWORD"))
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect_timeout = 5
    try:
        client.connect(host, int(os.getenv("MQTT_PORT", "1883")))
    except OSError as exc:
        logging.warning("mcp_mqtt_failed error=%s", exc)
        raise ToolError("The tracker could not reach its MQTT broker, so there is no live data.")
    client.loop_start()
    try:
        done.wait(wait)
    finally:
        client.disconnect()
        client.loop_stop()  # joins the network thread, so nothing changes below
    if failed:
        logging.warning("mcp_mqtt_refused reason=%s", failed[0])
        raise ToolError("The MQTT broker refused the tracker's login, so there is no live data.")
    return {"segments": segments, "info": info, "live": fresh >= set(LINE_NAMES)}


def _layout() -> dict[str, dict[str, Any]]:
    """SEGxx -> line, location and segments to Desborough (None if the line never gets there).

    The locations are worded as locateSegments in lib/tracker.js words them.
    """
    by_line: dict[str, list[tuple[str, list[str]]]] = {}
    for seg_id, seg in segment_maker.make_segments().items():
        by_line.setdefault(seg["name"], []).append((seg_id, seg["signals"]))
    layout = {}
    for line, segs in by_line.items():
        at = [next((p for p, berth in PLACES[line].items() if berth in signals), None) for _, signals in segs]
        home = at.index(HOME) if HOME in at else None
        for i, (seg_id, _) in enumerate(segs):
            before = next((p for p in reversed(at[:i]) if p), None)
            after = next((p for p in at[i + 1:] if p), None)
            if at[i]:
                location = at[i]
            elif before and after:
                location = f"Between {before} and {after}"
            else:
                location = f"South of {after}" if after else f"North of {before}"
            to_home = None if home is None else home - i if DIRECTIONS[line] == "down" else i - home
            layout[seg_id] = {"line": line, "location": location, "to_home": to_home}
    return layout


def trains_now() -> dict[str, Any]:
    state = read_live()
    trains = []
    for seg_id, where in _layout().items():
        for headcode in (state["segments"].get(seg_id) or {}).get("trains") or []:
            info = state["info"].get(headcode) or {}
            train = {
                "headcode": headcode,
                "kind": KINDS.get(headcode[:1], "other"),
                "location": where["location"],
                "line": LINE_NAMES[where["line"]],
                "direction": HEADING[DIRECTIONS[where["line"]]],
                **info,
            }
            # As on the departure board: a train whose timetable is known but has
            # no time past Desborough turns off for Corby.
            to_home = where["to_home"]
            if to_home == 0 or (to_home is not None and to_home > 0 and (not info.get("to") or info.get("due"))):
                train["segments_to_desborough"] = to_home
            trains.append(train)
    result = {"now": _now().isoformat(timespec="seconds"), "live": state["live"], "trains": trains}
    if not state["live"]:
        result["note"] = ("The tracker's backend sent nothing while we listened. It has probably stopped, "
                          "so these are the last positions it sent, of unknown age.")
    return result


# --- The log --------------------------------------------------------------------

def _now() -> dt.datetime:
    return dt.datetime.now(tz=LONDON)


def _db_path() -> Path:
    path = Path(os.getenv("DATA_DIR", "data")) / DB_NAME
    if not path.exists():
        raise ToolError("The tracker's log of trains can't be found. Its data folder may not be mapped.")
    return path


def _choice(args: dict[str, Any], name: str, allowed: Any, default: Any = None) -> Any:
    value = args.get(name)
    if value is None:
        return default
    if value not in allowed:
        raise ToolError(f"{name} must be one of: {', '.join(allowed)}.")
    return value


def _day(args: dict[str, Any], name: str, default: dt.date) -> dt.date:
    value = args.get(name)
    if value is None:
        return default
    try:
        return dt.date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ToolError(f"{name} must be a date, YYYY-MM-DD.")


def find_trains(args: dict[str, Any]) -> dict[str, Any]:
    end = _day(args, "end", _now().date())
    start = _day(args, "start", end)
    if start > end:
        raise ToolError("start is after end.")
    if (end - start).days >= MAX_RANGE_DAYS:
        raise ToolError(f"That is more than {MAX_RANGE_DAYS} days. Ask for a shorter range.")
    place = _choice(args, "place", PLACE_ORDER, HOME)
    group = _choice(args, "kind", busy.GROUPS, "all")
    direction = _choice(args, "direction", tuple(HEADING.values()))

    where, values = ["place = ?", "date BETWEEN ? AND ?"], [place, start.isoformat(), end.isoformat()]
    if group != "all":
        where.append(f"kind IN ({','.join('?' * len(busy.GROUPS[group]))})")
        values += busy.GROUPS[group]
    if direction:
        where.append("direction = ?")
        values.append(next(d for d, heading in HEADING.items() if heading == direction))
    if args.get("headcode"):
        where.append("headcode = ?")
        values.append(str(args["headcode"]).strip().upper())
    if args.get("route"):
        where.append("(instr(lower(origin), ?) OR instr(lower(destination), ?))")
        values += [str(args["route"]).strip().lower()] * 2

    path = _db_path()
    clause = " AND ".join(where)
    db = busy._open(path)
    try:
        matched = db.execute(f"SELECT COUNT(*) FROM passings WHERE {clause}", values).fetchone()[0]
        rows = db.execute(
            "SELECT time, headcode, kind, direction, line, operator, origin, destination, due, late"
            f" FROM passings WHERE {clause} ORDER BY ts DESC LIMIT ?", [*values, MAX_TRAINS]).fetchall()
    finally:
        db.close()

    trains = []
    for time, headcode, kind, way, line, operator, origin, destination, due, late in reversed(rows):
        train = {"time": time, "headcode": headcode, "kind": kind, "direction": HEADING.get(way, way),
                 "line": LINE_NAMES.get(line), "operator": operator, "from": origin, "to": destination,
                 "due": due, "late": late}
        trains.append({k: v for k, v in train.items() if v is not None})
    return {"place": place, "start": start.isoformat(), "end": end.isoformat(), "matched": matched,
            **_hours_recorded(path, start, end), "trains": trains}


def _hours_recorded(path: Path, start: dt.date, end: dt.date) -> dict[str, int]:
    """How much of these days the log saw in full, so a gap isn't read as a quiet spell."""
    def utc_hour(day: dt.date) -> int:
        return int(dt.datetime.combine(day, dt.time(), tzinfo=LONDON).timestamp()) // 3600

    covered, _ = busy.read_hours(path, [])
    # Up to the last hour that is over and has had time to be saved.
    last = min(utc_hour(end + dt.timedelta(days=1)), (int(_now().timestamp()) - 5 * 60) // 3600)
    hours = range(utc_hour(start), max(utc_hour(start), last))
    return {"hours_so_far": len(hours), "hours_recorded": sum(1 for h in hours if h in covered)}


def busy_times(args: dict[str, Any]) -> dict[str, Any]:
    group = _choice(args, "kind", busy.GROUPS, "all")
    place = _choice(args, "place", PLACE_ORDER, HOME)
    summary = busy.load(_db_path(), group, place)
    return {
        "place": place, "kind": group,
        **{k: summary[k] for k in ("first", "last", "hours_covered", "trains", "busiest")},
        "trains_a_day": summary["days"],
        "trains_an_hour": {day: [cell["avg"] for cell in row] for day, row in zip(summary["weekdays"], summary["cells"])},
        "recent_days": summary["calendar"][-CALENDAR_DAYS:],
    }


def unusual_trains(args: dict[str, Any]) -> dict[str, Any]:
    days = args.get("days")
    days = 30 if days is None else days
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= MAX_RANGE_DAYS:
        raise ToolError(f"days must be a whole number from 1 to {MAX_RANGE_DAYS}.")
    log = unusual.load(_db_path(), days)
    trains = []
    for run in log["trains"][:MAX_TRAINS]:
        train = {"time": run["time"], "headcode": run["headcode"], "why": run["labels"], "kind": run["kind"],
                 "direction": HEADING.get(run["direction"], run["direction"]), "operator": run["operator"],
                 "from": run["origin"], "to": run["destination"], "late": run["late"], "places": run["places"]}
        trains.append({k: v for k, v in train.items() if v is not None})
    return {"days": days, "log_starts": log["first"], "log_ends": log["last"], "matched": len(log["trains"]), "trains": trains}


# --- Protocol -------------------------------------------------------------------

def call_tool(name: Any, args: dict[str, Any]) -> dict[str, Any]:
    if name == "get_trains_now":
        return trains_now()
    if name == "find_trains":
        return find_trains(args)
    if name == "get_busy_times":
        return busy_times(args)
    if name == "get_unusual_trains":
        return unusual_trains(args)
    raise UnknownTool(name)


def _result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def handle(message: Any) -> Optional[dict[str, Any]]:
    """One JSON-RPC message in, its response out, or None for one that must not be answered."""
    if not isinstance(message, dict):
        return _error(None, -32600, "Invalid request")
    if "method" not in message or "id" not in message:
        return None  # a notification, or a response to something we never asked
    method, request_id = message["method"], message["id"]
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return _error(request_id, -32602, "params must be an object")

    if method == "initialize":
        wanted = params.get("protocolVersion")
        return _result(request_id, {
            "protocolVersion": wanted if wanted in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[-1],
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
            "instructions": INSTRUCTIONS,
        })
    if method == "ping":
        return _result(request_id, {})
    if method == "tools/list":
        return _result(request_id, {"tools": TOOLS})
    if method == "tools/call":
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return _error(request_id, -32602, "arguments must be an object")
        # A failed tool is a result, not a protocol error: the model reads the
        # text and can say what went wrong.
        try:
            text, failed = json.dumps(call_tool(params.get("name"), args), separators=(",", ":"), ensure_ascii=False), False
        except UnknownTool:
            return _error(request_id, -32602, f"Unknown tool: {params.get('name')}")
        except ToolError as exc:
            text, failed = str(exc), True
        except sqlite3.Error as exc:
            logging.error("mcp_log_failed error=%s", exc)
            text, failed = "The tracker's log of trains could not be read.", True
        return _result(request_id, {"content": [{"type": "text", "text": text}], **({"isError": True} if failed else {})})
    return _error(request_id, -32601, f"Method not found: {method}")
