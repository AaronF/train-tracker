import json
import re
import socket
import threading
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

import segment_maker
import watch_trains as wt

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def segments():
    return segment_maker.make_segments()


def seg_with(segments, signal):
    return next(sid for sid, seg in segments.items() if signal in seg["signals"])


def trains_at(segments, signal):
    return segments[seg_with(segments, signal)]["trains"]


# --- segment layout -------------------------------------------------------

def test_no_signal_in_two_segments(segments):
    counts = Counter(sig for seg in segments.values() for sig in seg["signals"])
    assert [s for s, n in counts.items() if n > 1] == []


def test_every_line_is_drawn_by_the_ui():
    # The UI names each line either as a container id in index.html or in the
    # JS that lays out the lines; a line it never mentions would go undrawn.
    ui = (ROOT / "web" / "index.html").read_text() + (ROOT / "web" / "assets" / "src" / "js" / "lib" / "tracker.js").read_text()
    missing = [line for line in segment_maker.load_lines() if not re.search(rf"['\"]{line}['\"]", ui)]
    assert missing == []


def test_line_payloads_cover_every_segment(segments):
    payloads = wt.build_line_payloads(segments)
    assert sum(len(p) for p in payloads.values()) == len(segments)
    assert set(payloads) == set(segment_maker.load_lines())


# --- train movement -------------------------------------------------------

def test_train_steps_into_segment(segments):
    wt.to_segment({"descr": "1A23", "from": "0019", "to": "0021"}, segments)
    assert trains_at(segments, "0021") == ["1A23"]


def test_train_moves_between_segments(segments):
    wt.to_segment({"descr": "1A23", "to": "0021"}, segments)
    wt.to_segment({"descr": "1A23", "from": "0021", "to": "0023"}, segments)
    assert trains_at(segments, "0021") == []
    assert trains_at(segments, "0023") == ["1A23"]


def test_train_leaving_mapped_area_is_removed(segments):
    wt.to_segment({"descr": "1A23", "to": "0021"}, segments)
    wt.to_segment({"descr": "1A23", "from": "0021", "to": "9999"}, segments)
    assert all("1A23" not in seg["trains"] for seg in segments.values())


def test_cancel_with_only_from_removes_train(segments):
    wt.to_segment({"descr": "1A23", "to": "0021"}, segments)
    wt.to_segment({"descr": "1A23", "from": "0021"}, segments)
    assert trains_at(segments, "0021") == []


def test_new_train_replaces_stale_occupant(segments):
    wt.to_segment({"descr": "OLD1", "to": "0021"}, segments)
    wt.to_segment({"descr": "NEW1", "to": "0021"}, segments)
    assert trains_at(segments, "0021") == ["NEW1"]


def test_action_without_descr_is_ignored(segments):
    wt.to_segment({"to": "0021"}, segments)
    assert trains_at(segments, "0021") == []


# --- TD batch filtering ---------------------------------------------------

def test_extract_keeps_only_our_areas_and_c_class():
    batch = [
        {"CA_MSG": {"area_id": "KG", "descr": "1A23", "from": "0019", "to": "0021"}},
        {"CA_MSG": {"area_id": "ZZ", "descr": "9Z99", "to": "0021"}},
        {"SF_MSG": {"area_id": "KG", "address": "01", "data": "ff"}},
        {"CC_MSG": {"area_id": "WG", "descr": "2B34", "to": "0023"}},
    ]
    descrs = [a["descr"] for a in wt.extract_actions_from_td_batch(batch)]
    assert descrs == ["1A23", "2B34"]


@pytest.mark.parametrize("bad", [None, {}, "x", [None, 1, "x"]])
def test_extract_tolerates_junk(bad):
    assert wt.extract_actions_from_td_batch(bad) == []


# --- status line ----------------------------------------------------------

class _Conn:
    def __init__(self, up):
        self.up = up

    def is_connected(self):
        return self.up


def test_status_line_counts_and_resets(caplog, segments):
    listener = wt.Listener(_Conn(True), "/topic/x", segments)
    listener.frames, listener.moves = 12, 3
    with caplog.at_level("INFO"):
        wt.log_status(_Conn(True), _Conn(True), listener)
    assert "td_frames=12 our_moves=3" in caplog.text
    assert caplog.records[-1].levelname == "INFO"
    assert (listener.frames, listener.moves) == (0, 0)


def test_status_line_warns_when_feed_silent(caplog, segments):
    listener = wt.Listener(_Conn(True), "/topic/x", segments)
    with caplog.at_level("INFO"):
        wt.log_status(_Conn(True), _Conn(True), listener)
    assert caplog.records[-1].levelname == "WARNING"


def test_status_line_warns_about_unreadable_frames(caplog, segments):
    listener = wt.Listener(_Conn(True), "/topic/x", segments)
    listener.on_message(SimpleNamespace(headers={"subscription": "td"}, body='type": "SF"}}]'))
    assert (listener.frames, listener.bad, listener.bad_streak) == (1, 1, 1)
    with caplog.at_level("INFO"):
        wt.log_status(_Conn(True), _Conn(True), listener)
    assert "bad_frames=1" in caplog.text
    assert caplog.records[-1].levelname == "WARNING"
    listener.on_message(SimpleNamespace(headers={"subscription": "td"}, body="[]"))
    assert listener.bad_streak == 0


# --- reconnecting ---------------------------------------------------------

TD_BATCH = json.dumps([{"SF_MSG": {"msg_type": "SF", "area_id": "X0", "time": "1", "address": "%02x" % i, "data": "40"}}
                       for i in range(60)])


@pytest.fixture
def feed(monkeypatch):
    """A stand-in for Network Rail on this machine: says hello, then sends TD batches without stopping."""
    def send_batches(client):
        try:
            got = b""
            while b"\x00" not in got:  # the CONNECT frame
                got += client.recv(4096)
            client.sendall(b"CONNECTED\nversion:1.1\nheart-beat:200,0\n\n\x00")
            while True:
                client.sendall(("MESSAGE\nsubscription:td\nmessage-id:1\ndestination:/topic/x\n"
                                "content-length:%d\n\n%s\x00" % (len(TD_BATCH), TD_BATCH)).encode())
                time.sleep(0.02)
        except OSError:
            pass

    def accept():
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=send_batches, args=(client,), daemon=True).start()

    server = socket.create_server(("127.0.0.1", 0))
    host, port = server.getsockname()
    monkeypatch.setattr(wt, "HOST", host)
    monkeypatch.setattr(wt, "PORT", port)
    monkeypatch.setattr(wt, "HEARTBEATS_MS", (0, 200))  # gives up after 0.3s of silence
    threading.Thread(target=accept, daemon=True).start()
    yield
    server.close()


class _StallsOnce(wt.Listener):
    """Takes a second over its fifth frame, long enough for the heartbeat to time out."""
    def on_message(self, frame):
        super().on_message(frame)
        if self.frames == 5:
            time.sleep(1.0)


def _run(listener, seconds, conn=None):
    retry = wt.new_retry_state()
    end = time.time() + seconds
    while time.time() < end:
        conn = wt.ensure_stomp_connection(conn, listener, retry)
        time.sleep(0.05)
    return conn


def test_feed_still_readable_after_reconnect(feed, segments):
    # 2026-12-14: the map went empty for six hours with the connection "up",
    # every frame cut in pieces. This is one way to get there: a heartbeat
    # timeout closes the socket while the reader thread is busy, the same
    # Connection is connected again, and the old thread wakes up and reads
    # the new socket as well.
    listener = _StallsOnce(None, "/topic/x", segments)
    conn = _run(listener, 2.5)
    try:
        assert conn.is_connected()
        assert listener.frames > 30  # it did reconnect and carry on
        assert listener.bad == 0
    finally:
        wt.close_stomp_connection(conn)


def test_garbled_feed_is_dropped_and_reconnected(feed, segments, caplog):
    listener = wt.Listener(None, "/topic/x", segments)
    first = _run(listener, 0.5)
    listener.bad_streak = wt.GARBLED_FRAMES
    second = _run(listener, 0.5, first)
    try:
        assert second is not first
        assert not first.is_connected() and second.is_connected()
        assert "stomp_garbled" in caplog.text
        assert listener.bad_streak == 0
    finally:
        wt.close_stomp_connection(second)


def test_late_cancel_from_previous_td_does_not_remove_train(segments):
    # Real sequence at Desborough (KG -> WG handover), seen on every train in
    # the 2025-07-31 capture: WG steps the train on, then KG cancels its own
    # copy of the train in the berth it has already left.
    wt.to_segment({"descr": "6D28", "from": "0191", "to": "0195"}, segments)   # KG
    wt.to_segment({"descr": "6D28", "from": "0195", "to": "W201"}, segments)   # KG
    wt.to_segment({"descr": "6D28", "from": "K195", "to": "0201"}, segments)   # WG
    wt.to_segment({"descr": "6D28", "from": "0201", "to": "0205"}, segments)   # WG
    wt.to_segment({"descr": "6D28", "from": "W201"}, segments)                 # KG cancel
    assert trains_at(segments, "0205") == ["6D28"]


# Real sequences from the 2025-07-31 capture that used to leave trains off the map.

def test_line_4_kettering_x098_is_on_the_map(segments):
    # 46 trains: 0072 -> X098 (median 150s there) -> next step reported from 6098.
    wt.to_segment({"descr": "1H44", "from": "0093", "to": "0072"}, segments)
    wt.to_segment({"descr": "1H44", "from": "0072", "to": "X098"}, segments)
    assert trains_at(segments, "X098") == ["1H44"]
    wt.to_segment({"descr": "1H44", "from": "6098", "to": "6090"}, segments)
    assert trains_at(segments, "6090") == ["1H44"]


def test_line_3_berth_6065_is_on_the_map(segments):
    wt.to_segment({"descr": "1Y39", "from": "6063", "to": "6064"}, segments)
    wt.to_segment({"descr": "1Y39", "from": "6064", "to": "6065"}, segments)
    assert trains_at(segments, "6065") == ["1Y39"]


# --- off-map diagnostics --------------------------------------------------

def test_mid_route_gap_is_logged_with_berths_and_duration(caplog, segments, monkeypatch):
    wt.OFF_MAP.clear()
    monkeypatch.setattr(wt, "OFF_MAP_LOG_MIN_GAP_SECONDS", 0)
    with caplog.at_level("INFO"):
        wt.to_segment({"descr": "1D61", "area_id": "KG", "from": "0081", "to": "0191"}, segments)
        wt.to_segment({"descr": "1D61", "area_id": "KG", "from": "0191", "to": "9999"}, segments)
        wt.to_segment({"descr": "1D61", "area_id": "KG", "from": "9999", "to": "0195"}, segments)
    assert "train_gap train=1D61 left=SEG09" in caplog.text and "via=KG:9999" in caplog.text
    assert "1D61" not in wt.OFF_MAP


def test_leaving_at_the_end_of_a_line_is_not_a_gap(caplog, segments):
    wt.OFF_MAP.clear()
    with caplog.at_level("INFO"):
        wt.to_segment({"descr": "1D61", "area_id": "WG", "from": "0216", "to": "0221"}, segments)
        wt.to_segment({"descr": "1D61", "area_id": "WG", "from": "0221", "to": "0225"}, segments)
    assert "train_gap" not in caplog.text and wt.OFF_MAP == {}


def test_gap_too_short_to_see_is_not_logged(caplog, segments):
    wt.OFF_MAP.clear()
    with caplog.at_level("INFO"):
        wt.to_segment({"descr": "6X13", "area_id": "KG", "from": "6082", "to": "6079"}, segments)
        wt.to_segment({"descr": "6X13", "area_id": "KG", "from": "6079", "to": "X057"}, segments)
        wt.to_segment({"descr": "6X13", "area_id": "KG", "from": "X057", "to": "0057"}, segments)
    assert "train_gap" not in caplog.text


def test_1d61_through_berth_0193_stays_on_line_1(segments):
    # 1D61 vanished just before Desborough on 2026-11-30; 0193 is the likely
    # berth between 0191 and 0195 that wasn't mapped.
    wt.to_segment({"descr": "1D61", "from": "0081", "to": "0191"}, segments)
    wt.to_segment({"descr": "1D61", "from": "0191", "to": "0193"}, segments)
    assert trains_at(segments, "0193") == ["1D61"]
    assert segments[seg_with(segments, "0193")]["name"] == "line_1"


# Live sequences recorded 2026-11-30 ~18:15. Each TD also tracks its copy of
# the other TD's berths near the boundary (WG: K081, K191; KG: W214, W218).
# A step or interpose into a copy the map doesn't know is not the train
# leaving the map.

def _replay_never_vanishes(segments, steps):
    for step in steps:
        wt.to_segment(step, segments)
        on_map = any("X" in seg["trains"] for seg in segments.values())
        assert on_map, f"train vanished after {step}"


def test_1d63_wg_copy_berths_before_desborough_keep_train(segments):
    steps = [
        {"area_id": "KG", "from": "0067", "to": "0081"},
        {"area_id": "WG", "to": "K081"},                    # interpose into WG's copy
        {"area_id": "KG", "from": "0081", "to": "0191"},
        {"area_id": "WG", "from": "K081", "to": "K191"},    # WG copy steps on
        {"area_id": "KG", "from": "0191", "to": "0195"},
        {"area_id": "WG", "from": "K191", "to": "K195"},
    ]
    _replay_never_vanishes(segments, [dict(s, descr="X") for s in steps])
    assert trains_at(segments, "0195") == ["X"]


def test_1c77_kg_copy_berths_near_market_harborough_keep_train(segments):
    steps = [
        {"area_id": "WG", "from": "0224", "to": "0218"},
        {"area_id": "KG", "to": "W218"},                    # interpose into KG's copy
        {"area_id": "KG", "from": "W218", "to": "W214"},
        {"area_id": "WG", "from": "0218", "to": "0214"},
        {"area_id": "KG", "from": "W214", "to": "W208"},
    ]
    _replay_never_vanishes(segments, [dict(s, descr="X") for s in steps])
    assert trains_at(segments, "W208") == ["X"]


def test_kettering_x096_is_on_the_map(segments):
    # 1C01 / 6Z76 in the 2025-07-31 capture: 0072 or 0070 -> X096, then the
    # next step is reported from 6096 (same pattern as X098 / 6098).
    wt.to_segment({"descr": "6Z76", "from": "0071", "to": "0070"}, segments)
    wt.to_segment({"descr": "6Z76", "from": "0070", "to": "X096"}, segments)
    assert trains_at(segments, "X096") == ["6Z76"]


# --- stale descriptions ---------------------------------------------------

def test_train_that_never_moves_is_dropped_after_an_hour(segments, caplog):
    # 12-13 Dec 2026: descriptions left in Down Fast berths through an
    # engineering closure stayed on the map for over a day.
    wt.LAST_MOVED.clear()
    wt.to_segment({"descr": "1F57", "area_id": "KG", "to": "0021"}, segments)
    start = wt.LAST_MOVED["1F57"]
    assert wt.drop_stale(segments, now=start + 3599) == []
    with caplog.at_level("INFO"):
        assert wt.drop_stale(segments, now=start + 3601) == ["1F57"]
    assert trains_at(segments, "0021") == []
    assert "train_stale" in caplog.text and "train=1F57" in caplog.text
    assert "1F57" not in wt.LAST_MOVED


def test_a_step_resets_the_clock(segments):
    wt.LAST_MOVED.clear()
    wt.to_segment({"descr": "1D93", "to": "0021"}, segments)
    wt.LAST_MOVED["1D93"] -= 3000
    wt.to_segment({"descr": "1D93", "from": "0021", "to": "0023"}, segments)
    assert wt.drop_stale(segments, now=wt.LAST_MOVED["1D93"] + 1000) == []
    assert trains_at(segments, "0023") == ["1D93"]


def test_dropped_train_comes_back_when_it_moves(segments):
    wt.LAST_MOVED.clear()
    wt.to_segment({"descr": "6M92", "to": "0021"}, segments)
    wt.drop_stale(segments, now=wt.LAST_MOVED["6M92"] + 3601)
    wt.to_segment({"descr": "6M92", "from": "0021", "to": "0023"}, segments)
    assert trains_at(segments, "0023") == ["6M92"]
