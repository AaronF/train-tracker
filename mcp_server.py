"""The MCP tools that let a Claude chat ask about the trains. Read-only.

app.py serves these at POST /mcp (see "Asking Claude about the trains" in the
README). Claude calls connectors from Anthropic's servers, so that one path is
on the internet, through a Cloudflare Tunnel, behind a token.

The live tool listens to the MQTT broker; the others read passings.db, as the
/busy and /unusual pages do. The Mac app uses the live tool too: its board is
drawn from what get_trains_now returns (macos/Board/Board.swift), so keep the
two in step.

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
import time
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
report, negative if early. "due" is the booked time at the place asked about; \
at Desborough it is estimated from the places either side. The log has gaps when the tracker or the feed was \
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
            "is that train' and 'what is coming next', at Desborough or any other place. "
            "segments_to_go counts signal sections still to go to that place (0 is there now; "
            "absent if it is not heading there), due and expected are its times there, and "
            "calls_here says whether it stops. Takes up to 8 seconds. If live is false the "
            "positions may be old; say so."
        ),
        "inputSchema": {"type": "object", "properties": {"place": _PLACE}, "additionalProperties": False},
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
    info: dict[str, Any] = {"name": "train-tracker", "title": "Train Tracker", "version": "1.1.0"}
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

class LiveFeed:
    """The broker's latest, kept while somebody is asking.

    The Mac app asks every few seconds, so the connection is held between
    questions and dropped after IDLE_SECONDS without one.

    The topics are retained, so the broker answers at once even if the backend
    died hours ago. Only a message sent while we listen shows it is running:
    `live` is True when one has come for every line in the last FRESH_SECONDS.
    """

    IDLE_SECONDS = 120
    FRESH_SECONDS = 20

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._client: Optional[mqtt.Client] = None
        self._started = self._used = 0.0
        self._reset()

    def _reset(self) -> None:
        self._segments: dict[str, Any] = {}
        self._info: dict[str, Any] = {}
        self._heard: dict[str, float] = {}  # line -> when it last sent something new
        self._refused: Optional[str] = None

    def read(self, wait: float = LIVE_WAIT_SECONDS) -> dict[str, Any]:
        """{segments, info, live}. Waits for fresh news only just after connecting."""
        with self._changed:
            self._used = time.monotonic()
            if self._client is None:
                self._start()
            left = self._started + wait - time.monotonic()
            self._changed.wait_for(lambda: self._refused or self._fresh(), max(0, left))
            if self._refused:
                logging.warning("mcp_mqtt_refused reason=%s", self._refused)
                self._stop()
                raise ToolError("The MQTT broker refused the tracker's login, so there is no live data.")
            return {"segments": dict(self._segments), "info": dict(self._info), "live": self._fresh()}

    def _fresh(self) -> bool:
        since = time.monotonic() - self.FRESH_SECONDS
        return all(self._heard.get(line, float("-inf")) > since for line in LINE_NAMES)

    def _start(self) -> None:
        host = os.getenv("MQTT_HOST")
        if not host:
            raise ToolError("The tracker has no MQTT broker configured, so there is no live data.")
        self._reset()
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        if os.getenv("MQTT_USERNAME") and os.getenv("MQTT_PASSWORD"):
            client.username_pw_set(os.getenv("MQTT_USERNAME"), os.getenv("MQTT_PASSWORD"))
        client.on_connect = self._on_connect
        client.on_message = self._on_message
        client.connect_timeout = 5
        try:
            client.connect(host, int(os.getenv("MQTT_PORT", "1883")))
        except OSError as exc:
            logging.warning("mcp_mqtt_failed error=%s", exc)
            raise ToolError("The tracker could not reach its MQTT broker, so there is no live data.")
        self._client, self._started = client, time.monotonic()
        client.loop_start()  # reconnects by itself if the connection drops

    def _stop(self) -> None:
        # Not loop_stop(): that waits for the network thread, which may be
        # waiting for our lock. The thread ends by itself once disconnected.
        if self._client is not None:
            self._client.disconnect()
            self._client = None

    def _on_connect(self, client: mqtt.Client, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any = None) -> None:
        if reason_code == 0:
            client.subscribe([("trains/info", 0), ("trains/segments/+", 0)])
            return
        with self._changed:
            if client is self._client:
                self._refused = str(reason_code)
                self._changed.notify_all()

    def _on_message(self, client: mqtt.Client, _userdata: Any, message: mqtt.MQTTMessage) -> None:
        try:
            data = json.loads(message.payload)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        with self._changed:
            if client is not self._client:
                return  # one already given up
            if time.monotonic() - self._used > self.IDLE_SECONDS:
                self._stop()
                return
            if message.topic == "trains/info":
                self._info = data
                return
            self._segments.update(data)
            if not message.retain:
                self._heard[message.topic.rsplit("/", 1)[-1]] = time.monotonic()
                self._changed.notify_all()


FEED = LiveFeed()


def read_live() -> dict[str, Any]:
    return FEED.read()


def _layout(place: str) -> dict[str, dict[str, Any]]:
    """SEGxx -> line, location and segments to `place` (None if the line never gets there).

    The locations are worded as locateSegments in lib/tracker.js words them.
    """
    by_line: dict[str, list[tuple[str, list[str]]]] = {}
    for seg_id, seg in segment_maker.make_segments().items():
        by_line.setdefault(seg["name"], []).append((seg_id, seg["signals"]))
    layout = {}
    for line, segs in by_line.items():
        at = [next((p for p, berth in PLACES[line].items() if berth in signals), None) for _, signals in segs]
        target = at.index(place) if place in at else None
        for i, (seg_id, _) in enumerate(segs):
            before = next((p for p in reversed(at[:i]) if p), None)
            after = next((p for p in at[i + 1:] if p), None)
            if at[i]:
                location = at[i]
            elif before and after:
                location = f"Between {before} and {after}"
            else:
                location = f"South of {after}" if after else f"North of {before}"
            to_go = None if target is None else target - i if DIRECTIONS[line] == "down" else i - target
            layout[seg_id] = {"line": line, "location": location, "to_go": to_go}
    return layout


def _plus_minutes(clock: str, minutes: int) -> str:
    total = (int(clock[:2]) * 60 + int(clock[3:]) + minutes) % (24 * 60)
    return f"{total // 60:02}:{total % 60:02}"


def _booked_direction(at: dict[str, str]) -> Optional[str]:
    """Which way a train is going by its timetable, from its times at our places."""
    places = [p for p in PLACE_ORDER if at.get(p)]
    if len(places) < 2:
        return None
    south, north = (int(at[p][:2]) * 60 + int(at[p][3:]) for p in (places[0], places[-1]))
    return "down" if (north - south) % (24 * 60) < 12 * 60 else "up"  # it may run past midnight


def trains_now(args: dict[str, Any]) -> dict[str, Any]:
    place = _choice(args, "place", PLACE_ORDER, HOME)
    state = read_live()
    trains = []
    for seg_id, where in _layout(place).items():
        for headcode in (state["segments"].get(seg_id) or {}).get("trains") or []:
            info = dict(state["info"].get(headcode) or {})
            at = info.pop("at", None) or {}
            if place != HOME:  # `due` and `expected` come as the times past Desborough
                info.pop("due", None)
                info.pop("expected", None)
                if at.get(place):
                    info["due"] = at[place]
                    if isinstance(info.get("late"), int):
                        info["expected"] = _plus_minutes(at[place], info["late"])
            # A line is nearly always run one way, but not always: a train from
            # London can end its run in Corby's southbound platform. It would
            # then seem to be heading for every place it has just been to.
            direction, to_go = DIRECTIONS[where["line"]], where["to_go"]
            booked = _booked_direction(at)
            if booked and booked != direction:
                direction, to_go = booked, None if to_go is None else -to_go
            train = {
                "headcode": headcode,
                "kind": KINDS.get(headcode[:1], "other"),
                "location": where["location"],
                "line": LINE_NAMES[where["line"]],
                "direction": HEADING[direction],
                **info,
            }
            # A train whose timetable is known but has no time at this place
            # turns off or ends before it, as Corby trains do before Desborough.
            if to_go == 0 or (to_go is not None and to_go > 0 and (not info.get("to") or info.get("due"))):
                train["segments_to_go"] = to_go
                if info.get("stops"):
                    train["calls_here"] = any(stop.get("name") == place for stop in info["stops"])
            trains.append(train)
    result = {"now": _now().isoformat(timespec="seconds"), "live": state["live"], "place": place, "trains": trains}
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
    for when, headcode, kind, way, line, operator, origin, destination, due, late in reversed(rows):
        train = {"time": when, "headcode": headcode, "kind": kind, "direction": HEADING.get(way, way),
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
        return trains_now(args)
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
