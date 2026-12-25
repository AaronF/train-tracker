import datetime as dt
import json
import struct
import threading
import time

import pytest

import app as web
import mcp_server
import passing_log
import segment_maker
from train_info import LONDON

TOKEN = "t" * 40
NOW = dt.datetime(2026, 12, 10, 12, tzinfo=LONDON)
EMR = {"operator": "East Midlands Railway", "from": "London St Pancras", "to": "Sheffield", "due": "10:12", "late": 3}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "MCP_TOKEN", TOKEN)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mcp_server, "_now", lambda: NOW)
    return web.app.test_client()


@pytest.fixture
def log(tmp_path):
    log = passing_log.PassingLog(tmp_path, segment_maker.make_segments())

    def add(headcode, when, info=None, place="Desborough", direction="down"):
        seg = next(s for s, (p, _, d) in log.watched.items() if p == place and d == direction)
        log.entered(headcode, seg, info, when=when.timestamp())
        log.flush(final=True)

    add.log = log
    return add


def post(client, message, token=TOKEN, **headers):
    return client.post("/mcp", json=message, headers={"Authorization": f"Bearer {token}", **headers})


def call(client, name, **arguments):
    result = post(client, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": name, "arguments": arguments}}).get_json()["result"]
    text = result["content"][0]["text"]
    return text if result.get("isError") else json.loads(text)


# --- Who gets in ---

@pytest.mark.parametrize("token", ["", "short"])
def test_mcp_does_not_exist_without_a_proper_token(client, monkeypatch, token):
    monkeypatch.setattr(web, "MCP_TOKEN", token)
    assert post(client, {"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=token).status_code == 404


def test_mcp_refuses_a_missing_or_wrong_token(client):
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert client.post("/mcp", json=ping).status_code == 401
    assert client.post(f"/mcp?token={TOKEN}", json=ping).status_code == 401
    assert post(client, ping, token=TOKEN[:-1]).status_code == 401
    assert client.post("/mcp", json=ping, headers={"Authorization": f"Basic {TOKEN}"}).status_code == 401
    assert post(client, ping).status_code == 200


@pytest.mark.parametrize("header", web.CLOUDFLARE_HEADERS)
def test_a_request_from_the_internet_reaches_mcp_and_nothing_else(client, header):
    for path in ("/", "/map", "/busy", "/api/busy", "/api/recent", "/unusual", "/api/unusual", "/assets/config.js",
                 "/segments.json", "/mcp/", "//mcp", "/nothing"):
        assert client.get(path, headers={header: "x"}).status_code == 404, path
    assert client.get("/assets/config.js").status_code == 200  # at home it still works
    assert post(client, {"jsonrpc": "2.0", "id": 1, "method": "ping"}, **{header: "x"}).status_code == 200


# --- Protocol ---

def test_handshake_and_tool_list(client):
    hello = post(client, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2025-03-26"}}).get_json()["result"]
    assert hello["protocolVersion"] == "2025-03-26"
    assert post(client, {"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    assert client.get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 405
    tools = post(client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).get_json()["result"]["tools"]
    assert all(t["annotations"]["readOnlyHint"] for t in tools)
    assert {t["name"] for t in tools} == {"get_trains_now", "find_trains", "get_busy_times", "get_unusual_trains"}


def test_bad_messages_get_an_error_not_a_crash(client):
    assert client.post("/mcp", data="{", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 400
    for message, code in (("hello", -32600), ({"id": 1, "method": "nope"}, -32601),
                          ({"id": 1, "method": "ping", "params": [1]}, -32602),
                          ({"id": 1, "method": "tools/call", "params": {"name": "nope"}}, -32602)):
        assert post(client, message).get_json()["error"]["code"] == code
    batch = post(client, [{"id": 1, "method": "ping"}, {"method": "notifications/initialized"}]).get_json()
    assert [a["id"] for a in batch] == [1]


def test_the_icon_is_one_claude_will_accept():
    png = (web.WEB_DIR / "mcp-icon.png").read_bytes()
    width, height = struct.unpack(">II", png[16:24])
    assert png.startswith(b"\x89PNG") and 64 <= width <= 128 and 64 <= height <= 128 and len(png) < 10_000
    assert len(json.dumps(mcp_server.SERVER_INFO)) < 16_000


# --- Live trains ---

def segment_with(berth):
    return next(s for s, seg in segment_maker.make_segments().items() if berth in seg["signals"])


TRAINS = {
    "live": True,
    "segments": {segment_with("0195"): {"trains": ["1D20"]},   # at Desborough, northbound
                 segment_with("0191"): {"trains": ["6M20"]},   # the segment before it
                 segment_with("0066"): {"trains": ["1Y05"]},   # same line, but booked to Corby
                 segment_with("0209"): {"trains": ["1D18"]},   # already past
                 segment_with("0198"): {"trains": ["1C30"]},   # southbound, one segment to go
                 segment_with("3975"): {"trains": ["1Y03"]}},  # on the Corby branch
    "info": {"1D20": EMR,
             "1C30": {"from": "Sheffield", "to": "London St Pancras", "due": "12:04", "expected": "12:07", "late": 3,
                      "at": {"Market Harborough": "11:58", "Kettering": "23:59", "Wellingborough": "12:20"},
                      "stops": [{"name": "Sheffield", "time": "10:49"}, {"name": "Kettering", "time": "23:59"}]},
             "1Y05": {"from": "London St Pancras", "to": "Corby", "at": {"Kettering": "11:50", "Corby": "12:01"}}},
}


def test_trains_now(client, monkeypatch):
    monkeypatch.setattr(mcp_server, "read_live", lambda: TRAINS)
    answer = call(client, "get_trains_now")
    trains = {t["headcode"]: t for t in answer["trains"]}
    assert answer["live"] is True and answer["place"] == "Desborough" and "note" not in answer
    assert {h: t.get("segments_to_go") for h, t in trains.items()} == {
        "1D20": 0, "6M20": 1, "1Y05": None, "1D18": None, "1C30": 1, "1Y03": None}
    assert trains["1D20"]["location"] == "Desborough" and trains["1D20"]["late"] == 3
    assert trains["6M20"]["location"] == "Between Kettering and Desborough" and trains["6M20"]["kind"] == "freight"
    assert trains["1C30"]["direction"] == "southbound" and trains["1C30"]["line"] == "Up Fast"
    assert trains["1C30"]["due"] == "12:04" and trains["1C30"]["calls_here"] is False
    assert trains["1Y03"]["location"] == "Corby"
    assert not any("at" in t for t in trains.values())


def test_trains_now_at_another_place(client, monkeypatch):
    monkeypatch.setattr(mcp_server, "read_live", lambda: TRAINS)

    def trains(place):
        return {t["headcode"]: t for t in call(client, "get_trains_now", place=place)["trains"]}

    kettering = trains("Kettering")
    # The southbound train is on its way there; the northbound ones have gone past.
    assert {h for h, t in kettering.items() if "segments_to_go" in t} == {"1C30"}
    # Times are for Kettering, not Desborough, and roll over midnight.
    assert (kettering["1C30"]["due"], kettering["1C30"]["expected"]) == ("23:59", "00:02")
    assert kettering["1C30"]["calls_here"] is True
    assert "due" not in kettering["1D20"]  # its time past Desborough is no use here
    assert trains("Wellingborough")["1C30"]["calls_here"] is False
    assert trains("Corby")["1Y03"]["segments_to_go"] == 0
    assert "place must be one of" in call(client, "get_trains_now", place="Leicester")


def test_a_train_on_the_wrong_line_goes_where_its_timetable_says(client, monkeypatch):
    """1Y65 on 22 December 2026, at the end of its run in Corby's southbound platform."""
    to_corby = {"from": "London St Pancras", "to": "Corby", "late": 2,
                "at": {"Wellingborough": "23:47", "Kettering": "23:57", "Corby": "00:05"}}
    where = {"berth": "3962"}
    monkeypatch.setattr(mcp_server, "read_live", lambda: {
        "live": True, "info": {"1Y65": to_corby}, "segments": {segment_with(where["berth"]): {"trains": ["1Y65"]}}})

    def train(place):
        [found] = call(client, "get_trains_now", place=place)["trains"]
        return found["direction"], found.get("segments_to_go")

    assert train("Kettering") == ("northbound", None)  # been and gone
    assert train("Corby") == ("northbound", 0)
    where["berth"] = "6058"  # northbound on the southbound line, south of Wellingborough
    assert train("Wellingborough") == ("northbound", 2)
    assert train("Kettering")[1] > 2


def test_old_positions_are_not_passed_off_as_live(client, monkeypatch):
    monkeypatch.setattr(mcp_server, "read_live", lambda: {"live": False, "segments": {}, "info": {}})
    assert "stopped" in call(client, "get_trains_now")["note"]


LINES = [f"trains/segments/line_{n}" for n in (1, 2, 3, 4)]


class Message:
    def __init__(self, topic, data, retain):
        self.topic, self.payload, self.retain = topic, json.dumps(data).encode(), retain


RETAINED = [Message("trains/info", {"1D20": EMR}, True)] + [Message(t, {t[-6:]: {"trains": []}}, True) for t in LINES]


@pytest.fixture
def broker(monkeypatch):
    """A stand-in for paho's client. `messages` is what each new connection is sent."""
    class Broker:
        messages, made, answer = [], [], 0

        def __init__(self, *_):
            self.open = True
            self.made.append(self)

        def connect(self, *_):
            pass

        def subscribe(self, _topics):
            for message in self.messages:
                self.on_message(self, None, message)

        def loop_start(self):  # on its own thread, as paho's is
            threading.Thread(target=self.on_connect, args=(self, None, None, self.answer)).start()

        def disconnect(self):
            self.open = False

        def username_pw_set(self, *_):
            pass

    monkeypatch.setenv("MQTT_HOST", "broker")
    monkeypatch.setattr(mcp_server.mqtt, "Client", Broker)
    return Broker


def test_live_needs_a_fresh_message_from_every_line(broker):
    """Retained messages alone don't show the backend is running."""
    broker.messages = RETAINED
    state = mcp_server.LiveFeed().read(wait=0.2)
    assert state["live"] is False and len(state["segments"]) == 4 and state["info"]["1D20"]["to"] == "Sheffield"
    broker.messages = RETAINED + [Message(t, {}, False) for t in LINES[:3]]
    assert mcp_server.LiveFeed().read(wait=0.2)["live"] is False
    broker.messages = RETAINED + [Message(t, {}, False) for t in LINES]
    assert mcp_server.LiveFeed().read(wait=5)["live"] is True


def test_one_connection_serves_every_question_until_nobody_asks(broker, monkeypatch):
    broker.messages = RETAINED + [Message(t, {}, False) for t in LINES]
    feed = mcp_server.LiveFeed()
    for _ in range(3):
        assert feed.read(wait=5)["live"] is True
    [connection] = broker.made
    connection.on_message(connection, None, Message(LINES[0], {"SEG00": {"trains": ["1D99"]}}, False))
    assert feed.read()["segments"]["SEG00"]["trains"] == ["1D99"]

    monkeypatch.setattr(feed, "IDLE_SECONDS", -1)  # as if nobody had asked for a while
    connection.on_message(connection, None, Message(LINES[0], {}, False))
    assert not connection.open
    monkeypatch.setattr(feed, "IDLE_SECONDS", 120)
    assert feed.read(wait=5)["live"] is True and len(broker.made) == 2  # and back when asked


def test_a_backend_that_stops_is_noticed_without_waiting_each_time(broker, monkeypatch):
    broker.messages = RETAINED + [Message(t, {}, False) for t in LINES]
    feed = mcp_server.LiveFeed()
    assert feed.read(wait=0.2)["live"] is True
    monkeypatch.setattr(feed, "FRESH_SECONDS", 0)
    time.sleep(0.2)
    started = time.monotonic()
    assert feed.read(wait=0.2)["live"] is False and time.monotonic() - started < 0.1


def test_a_refused_login_is_explained_and_tried_afresh(broker):
    broker.answer = 5
    feed = mcp_server.LiveFeed()
    for _ in range(2):
        with pytest.raises(mcp_server.ToolError, match="refused"):
            feed.read(wait=5)
    assert len(broker.made) == 2 and not any(c.open for c in broker.made)


def test_no_broker_is_explained(client, monkeypatch):
    monkeypatch.setenv("MQTT_HOST", "")
    assert "no MQTT broker" in call(client, "get_trains_now")


# --- The log ---

def test_find_trains(client, log):
    log("1D20", NOW.replace(hour=10), EMR)
    log("6M20", NOW.replace(hour=11), {"from": "Bardon Hill", "to": "Angerstein Wharf"}, direction="up")
    log("1D20", NOW - dt.timedelta(days=1), EMR)
    log("1Y03", NOW.replace(hour=9), place="Corby")

    today = call(client, "find_trains")
    assert [t["headcode"] for t in today["trains"]] == ["1D20", "6M20"] and today["matched"] == 2
    assert today["trains"][0]["time"] == "2026-12-10T10:00:00+00:00" and today["trains"][0]["line"] == "Down Fast"

    def codes(**args):
        return [t["headcode"] for t in call(client, "find_trains", **args)["trains"]]

    assert codes(kind="freight") == ["6M20"]
    assert codes(direction="southbound") == ["6M20"]
    assert codes(start="2026-12-01", headcode="1d20") == ["1D20", "1D20"]
    assert codes(route="sheff") == ["1D20"]
    assert codes(route="%") == []
    assert codes(place="Corby") == ["1Y03"]


def test_a_long_list_keeps_the_latest_and_says_how_many_there_were(client, log, monkeypatch):
    monkeypatch.setattr(mcp_server, "MAX_TRAINS", 2)
    for hour in (8, 9, 10):
        log(f"1D{hour:02}", NOW.replace(hour=hour))
    answer = call(client, "find_trains")
    assert answer["matched"] == 3 and [t["headcode"] for t in answer["trains"]] == ["1D09", "1D10"]


def test_find_trains_says_how_much_was_recorded(client, log):
    midnight = NOW.replace(hour=0)
    for minute in range(3 * 60):  # up for the first 3 hours of the day only
        log.log.alive((midnight + dt.timedelta(minutes=minute)).timestamp(), ours=True)
    log("1D20", midnight, EMR)
    answer = call(client, "find_trains")
    assert (answer["hours_so_far"], answer["hours_recorded"]) == (11, 3)  # 11:00 to 12:00 may still be unsaved


def test_busy_and_unusual(client, log):
    log("1Z50", NOW, place="Kettering")
    log("1Z50", NOW + dt.timedelta(minutes=6))
    busy = call(client, "get_busy_times", place="Kettering", kind="passenger")
    assert busy["place"] == "Kettering" and len(busy["trains_an_hour"]["Mon"]) == 24
    [train] = call(client, "get_unusual_trains")["trains"]
    assert train["headcode"] == "1Z50" and "One-off" in train["why"] and train["places"] == ["Kettering", "Desborough"]


def test_bad_arguments_are_explained(client, log):
    log("1D20", NOW, EMR)
    assert "place must be one of" in call(client, "find_trains", place="Leicester")
    assert "place must be one of" in call(client, "get_busy_times", place=["Corby"])
    assert "YYYY-MM-DD" in call(client, "find_trains", start="yesterday")
    assert "after" in call(client, "find_trains", start="2026-12-11")
    assert "shorter range" in call(client, "find_trains", start="2020-01-01")
    assert "whole number" in call(client, "get_unusual_trains", days=0)


def test_a_missing_or_broken_log_is_explained(client, tmp_path):
    assert "can't be found" in call(client, "find_trains")
    (tmp_path / passing_log.DB_NAME).write_text("not a database, just some text that is long enough to check")
    assert "could not be read" in call(client, "find_trains")
