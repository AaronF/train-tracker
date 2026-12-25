import datetime as dt
import json
import re
import sqlite3
from pathlib import Path

import pytest

import busy
import passing_log
import segment_maker
import watch_trains as wt
from train_info import LONDON


@pytest.fixture
def segments():
    return segment_maker.make_segments()


@pytest.fixture
def log(tmp_path, segments):
    return passing_log.PassingLog(tmp_path, segments)


def saved(log):
    if not log.path.exists():
        return []
    db = sqlite3.connect(log.path)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute("SELECT * FROM passings ORDER BY ts")]
    finally:
        db.close()


def at(*args):
    return dt.datetime(*args, tzinfo=LONDON).timestamp()


def seg_at(log, place, direction="down", line=None):
    return next(s for s, (p, l, d) in log.watched.items() if p == place and d == direction and (line is None or l == line))


def desborough(log, direction="down"):
    return seg_at(log, "Desborough", direction)


def test_places_match_the_map():
    # The UI's ROUTES name the berth each line passes each place in.
    js = (Path(__file__).resolve().parent.parent / "web" / "assets" / "src" / "js" / "lib" / "tracker.js").read_text()
    ui = {}
    for line, places in re.findall(r"line: '(line_\d)'.*?places: \{([^}]*)\}", js, re.S):
        ui[line] = dict(re.findall(r"'?([A-Za-z][A-Za-z ]*?)'?: '(\w+)'", places))
    assert ui == passing_log.PLACES


def test_every_place_is_found_on_its_lines(log):
    found = sorted((p, l) for p, l, _ in log.watched.values())
    assert found == sorted((p, l) for l, places in passing_log.PLACES.items() for p in places)
    assert sorted(passing_log.PLACE_ORDER) == sorted({p for places in passing_log.PLACES.values() for p in places})


def test_passing_is_held_until_flush(segments, log):
    wt.to_segment({"descr": "1D63", "to": "0191"}, segments)
    entered = wt.to_segment({"descr": "1D63", "from": "0191", "to": "0195"}, segments)
    info = {"operator": "East Midlands Railway", "from": "London St Pancras", "to": "Nottingham", "due": "08:14", "late": 3}
    assert log.entered("1D63", entered, info, at(2026, 12, 1, 8, 16, 30))
    assert saved(log) == []

    assert log.flush() == 1
    [row] = saved(log)
    assert row["time"] == "2026-12-01T08:16:30+00:00"
    assert (row["weekday"], row["hour"], row["direction"], row["kind"]) == ("Tue", 8, "down", "express passenger")
    assert (row["destination"], row["due"], row["late"]) == ("Nottingham", "08:14", 3)
    assert log.flush() == 0  # nothing new: no write


def test_unknown_train_saves_blanks(log):
    log.entered("6L45", desborough(log), when=at(2026, 12, 1, 2, 0))
    log.flush()
    [row] = saved(log)
    assert (row["operator"], row["late"]) == (None, None)


def test_segment_between_places_is_not_logged(segments, log):
    entered = wt.to_segment({"descr": "6Z76", "to": "0049"}, segments)  # south of Kettering
    assert entered and not log.entered("6Z76", entered)


def test_other_places_are_logged_without_desborough_booked_time(log):
    info = {"operator": "East Midlands Railway", "to": "Corby", "due": "08:14", "late": 2}
    assert log.entered("2C10", seg_at(log, "Kettering", "down", "line_3"), info, at(2026, 12, 1, 8, 5))
    assert log.entered("2C10", seg_at(log, "Corby", "down"), info, at(2026, 12, 1, 8, 12))
    log.flush()
    rows = [(r["place"], r["line"], r["due"], r["late"]) for r in saved(log)]
    assert rows == [("Kettering", "line_3", None, 2), ("Corby", "line_3", None, 2)]


def test_crossing_lines_at_a_place_counts_once(log):
    assert log.entered("6M50", seg_at(log, "Wellingborough", "down", "line_1"), when=at(2026, 12, 1, 3, 0))
    assert not log.entered("6M50", seg_at(log, "Wellingborough", "down", "line_3"), when=at(2026, 12, 1, 3, 1))


def test_old_file_is_upgraded_to_desborough_rows(tmp_path):
    db = sqlite3.connect(tmp_path / "passings.db")
    db.execute("CREATE TABLE passings (ts INTEGER NOT NULL, time TEXT NOT NULL, date TEXT NOT NULL, weekday TEXT NOT NULL, "
               "hour INTEGER NOT NULL, headcode TEXT NOT NULL, kind TEXT NOT NULL, direction TEXT NOT NULL, operator TEXT, "
               "origin TEXT, destination TEXT, due TEXT, late INTEGER)")
    db.execute("INSERT INTO passings VALUES (1, 't', 'd', 'Tue', 21, '1B96', 'express passenger', 'up', NULL, NULL, NULL, NULL, 1)")
    db.commit()
    db.close()
    # Before the backend upgrades it, the reader treats it as Desborough only.
    assert busy.read_hours(tmp_path / "passings.db", busy.GROUPS["all"], "Kettering") == (set(), {})

    passing_log.connect(tmp_path / "passings.db").close()
    db = sqlite3.connect(tmp_path / "passings.db")
    assert db.execute("SELECT place, line FROM passings").fetchall() == [("Desborough", "line_2")]


def test_step_within_a_segment_is_not_a_new_entry(segments):
    wt.to_segment({"descr": "1D63", "to": "0192"}, segments)
    assert wt.to_segment({"descr": "1D63", "from": "0192", "to": "0195"}, segments) is None


def test_same_train_again_soon_counts_once(log):
    home = desborough(log, "up")
    assert log.entered("6L45", home, when=at(2026, 12, 1, 2, 0))
    assert not log.entered("6L45", home, when=at(2026, 12, 1, 2, 3))
    assert log.entered("6L45", home, when=at(2026, 12, 1, 5, 0))  # a later run with the same headcode
    log.flush()
    assert [r["kind"] for r in saved(log)] == ["freight", "freight"]


def test_flush_waits_for_the_interval(tmp_path, segments, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(passing_log.time, "monotonic", lambda: clock[0])
    log = passing_log.PassingLog(tmp_path, segments, flush_seconds=1800)
    log.entered("1A01", desborough(log), when=at(2026, 12, 1, 9, 0))

    clock[0] += 1799
    log.flush_if_due()
    assert saved(log) == []
    clock[0] += 1
    log.flush_if_due()
    assert len(saved(log)) == 1


def test_failed_save_keeps_rows_for_next_time(tmp_path, segments):
    blocker = tmp_path / "file"
    blocker.write_text("")
    log = passing_log.PassingLog(blocker / "data", segments)
    log.entered("1A01", desborough(log), when=at(2026, 12, 1, 9, 0))
    assert log.flush() == 0

    blocker.unlink()
    assert log.flush() == 1


def cover(log, start, hours):
    """Mark every minute of `hours` hours from `start` as covered."""
    for minute in range(int(start // 60), int(start // 60) + hours * 60):
        log.alive(minute * 60 + 1)


def test_alive_minutes_are_saved_once(log):
    log.alive(at(2026, 12, 1, 9, 0, 5))
    log.alive(at(2026, 12, 1, 9, 0, 50))
    log.alive(at(2026, 12, 1, 9, 1, 0))
    log.flush()
    log.alive(at(2026, 12, 1, 9, 1, 30))  # same minute again in a later batch
    log.flush()
    db = sqlite3.connect(log.path)
    assert db.execute("SELECT COUNT(*) FROM coverage").fetchone() == (2,)


def test_summary_averages_over_covered_hours(log):
    home = desborough(log)
    # Two Tuesdays, 08:00-10:00 covered on the 1st, 08:00-09:00 on the 8th.
    cover(log, at(2026, 12, 1, 8, 0), 2)
    cover(log, at(2026, 12, 8, 8, 0), 1)
    for day, hour, code in [(1, 8, "1A01"), (1, 8, "1A02"), (1, 9, "1A03"), (8, 8, "1A04"), (8, 9, "1A05")]:
        log.entered(code, home, when=at(2026, 12, day, hour, 30))
    log.flush()

    s = busy.load(log.path)
    tue = s["cells"][1]
    assert tue[8] == {"avg": 1.5, "hours": 2}
    assert tue[9] == {"avg": 1.0, "hours": 1}  # 1A05 fell in an hour the feed didn't cover
    assert tue[10] == {"avg": None, "hours": 0}
    assert s["days"][1] == {"weekday": "Tue", "avg": 2.5, "complete": False}
    assert (s["hours_covered"], s["trains"], s["first"], s["last"]) == (3, 4, "2026-12-01", "2026-12-08")
    assert s["busiest"][0] == {"weekday": "Tue", "hour": 8, "avg": 1.5}


def test_hour_with_an_outage_does_not_count(log):
    start = at(2026, 12, 1, 8, 0)
    for minute in range(int(start // 60), int(start // 60) + 50):  # feed down for the last 10 minutes
        log.alive(minute * 60)
    log.flush()
    assert busy.load(log.path)["hours_covered"] == 0


def test_summary_uses_uk_hours_in_summer(log):
    cover(log, at(2026, 7, 1, 8, 0), 1)  # 08:00 BST is 07:00 UTC
    log.flush()
    assert busy.load(log.path)["cells"][2][8]["hours"] == 1


def test_freight_filter(log):
    home = desborough(log)
    cover(log, at(2026, 12, 1, 8, 0), 1)
    log.entered("1A01", home, when=at(2026, 12, 1, 8, 10))
    log.entered("6L45", home, when=at(2026, 12, 1, 8, 20))
    log.flush()
    assert busy.load(log.path, "freight")["trains"] == 1
    assert busy.load(log.path, "passenger")["trains"] == 1
    assert busy.load(log.path)["trains"] == 2


def test_place_filter(log):
    cover(log, at(2026, 12, 1, 8, 0), 1)
    log.entered("1A01", desborough(log), when=at(2026, 12, 1, 8, 10))
    log.entered("1A01", seg_at(log, "Kettering", "down", "line_1"), when=at(2026, 12, 1, 8, 5))
    log.entered("2C01", seg_at(log, "Kettering", "up", "line_4"), when=at(2026, 12, 1, 8, 20))
    log.flush()
    assert busy.load(log.path, place="Kettering")["trains"] == 2
    assert busy.load(log.path)["trains"] == 1  # Desborough by default
    assert busy.load(log.path, place="Corby")["trains"] == 0


def test_summary_with_no_database_yet(tmp_path):
    assert busy.load(tmp_path / "passings.db")["hours_covered"] == 0


def test_api_serves_the_summary(log, monkeypatch):
    import app
    cover(log, at(2026, 12, 1, 8, 0), 1)
    log.flush()
    monkeypatch.setattr(app, "DATA_DIR", log.path.parent)
    client = app.app.test_client()
    assert client.get("/api/busy?kind=freight").get_json()["hours_covered"] == 1
    assert client.get("/api/busy?kind=nonsense").status_code == 400
    assert client.get("/api/busy?place=Kettering").get_json()["place"] == "Kettering"
    assert client.get("/api/busy?place=Nowhere").status_code == 400
    assert client.get("/busy").status_code == 200


def test_listener_logs_passing_with_td_time(segments, log):
    listener = wt.Listener(conn=None, destination="", segments=segments, passings=log)

    class Frame:
        headers = {}
        body = ('[{"CA_MSG": {"area_id": "KG", "descr": "1D63", "from": "0191", "to": "0195", '
                f'"time": "{int(at(2026, 12, 1, 8, 16) * 1000)}"}}}}]')

    listener.on_message(Frame())
    log.flush()
    [row] = saved(log)
    assert (row["headcode"], row["time"]) == ("1D63", "2026-12-01T08:16:00+00:00")


# --- renames in place -------------------------------------------------------

def replay(listener, steps, start):
    """Feed TD steps one frame each, a minute apart from `start`."""
    for i, (msg, step) in enumerate(steps):
        body = {msg: dict(step, area_id="KG", time=str(int((start + 60 * i) * 1000)))}

        class Frame:
            headers = {}

        Frame.body = json.dumps([body])
        listener.on_message(Frame())


def test_headcode_renamed_twice_in_place_is_dropped(segments, log):
    # 1Y03 turned short at Kettering on 2 Dec: renamed 1H03, then 1H10, in berth 0059.
    listener = wt.Listener(conn=None, destination="", segments=segments, passings=log)
    start = at(2026, 12, 2, 7, 36)
    replay(listener, [
        ("CA_MSG", {"descr": "1Y03", "from": "6090", "to": "0059"}),
        ("CC_MSG", {"descr": "1H03", "to": "0059"}),
        ("CC_MSG", {"descr": "1H10", "to": "0059"}),
        ("CA_MSG", {"descr": "1H10", "from": "0059", "to": "0072"}),
    ], start)
    log.flush(final=True)
    assert [(r["headcode"], r["place"]) for r in saved(log)] == [("1Y03", "Kettering"), ("1H10", "Kettering")]


def test_corby_turnround_keeps_arrival_and_departure(segments, log):
    listener = wt.Listener(conn=None, destination="", segments=segments, passings=log)
    replay(listener, [
        ("CA_MSG", {"descr": "1Y05", "from": "3957", "to": "3959"}),
        ("CA_MSG", {"descr": "1Y05", "from": "3959", "to": "3973"}),  # arrives in the platform
        ("CC_MSG", {"descr": "1H12", "to": "3973"}),                  # renamed for the trip back
        ("CA_MSG", {"descr": "1H12", "from": "3962", "to": "3958"}),  # leaves
    ], at(2026, 12, 2, 8, 0))
    log.flush(final=True)
    assert [r["headcode"] for r in saved(log) if r["place"] == "Corby"] == ["1Y05", "1H12"]


def test_renamed_row_is_held_then_saved(segments, log):
    corby = seg_at(log, "Corby", "up")
    t = at(2026, 12, 2, 8, 0)
    log.entered("1H12", corby, when=t, renamed_in=True)
    assert log.flush(now=t + 60) == 0          # held: a second rename could still drop it
    assert log.flush(now=t + passing_log.HOLD_SECONDS) == 1
    assert [r["headcode"] for r in saved(log)] == ["1H12"]


def test_final_flush_saves_held_rows(segments, log):
    t = at(2026, 12, 2, 8, 0)
    log.entered("1H12", seg_at(log, "Corby", "up"), when=t, renamed_in=True)
    assert log.flush(final=True, now=t + 1) == 1


def test_calendar_marks_complete_and_partial_days(log):
    home = desborough(log)
    cover(log, at(2026, 12, 2, 0, 0), 24)   # a whole day
    cover(log, at(2026, 12, 3, 6, 0), 5)    # only 06:00-11:00
    log.entered("1A01", home, when=at(2026, 12, 2, 8, 0))
    log.entered("1A02", home, when=at(2026, 12, 2, 17, 0))
    log.entered("1A03", home, when=at(2026, 12, 3, 7, 0))
    log.entered("1A04", home, when=at(2026, 12, 3, 20, 0))  # outside the covered hours: not counted
    log.flush(final=True)
    assert busy.load(log.path)["calendar"] == [
        {"date": "2026-12-02", "trains": 2, "hours": 24, "complete": True},
        {"date": "2026-12-03", "trains": 1, "hours": 5, "complete": False},
    ]


# --- our own TD areas going quiet ----------------------------------------

def heartbeats(log, start, hours, every=120, skip=()):
    """Our areas send something every `every` seconds, except in the 10-minute blocks listed in skip."""
    for t in range(int(start), int(start) + hours * 3600, every):
        if (t - int(start)) // passing_log.AREA_BLOCK_SECONDS not in skip:
            log.alive(t, ours=True)


def test_hour_our_areas_went_quiet_does_not_count(log):
    # 12 Dec 2026: the feed ran all day, but our areas sent almost nothing.
    start = at(2026, 12, 7, 8, 0)
    cover(log, start, 3)
    heartbeats(log, start, 3, skip={8})  # 09:20-09:30 silent
    log.flush()
    db = sqlite3.connect(log.path)
    assert db.execute("SELECT COUNT(*) FROM area_coverage").fetchone() == (17,)
    s = busy.load(log.path)
    assert s["hours_covered"] == 2
    assert s["cells"][0][9]["hours"] == 0


def test_heartbeats_a_minute_or_two_apart_keep_quiet_nights(log):
    start = at(2026, 12, 7, 2, 0)
    cover(log, start, 2)
    heartbeats(log, start, 2, every=100)  # WG's longest measured gap
    log.flush()
    assert busy.load(log.path)["hours_covered"] == 2


def test_hours_before_area_coverage_began_use_the_feed_alone(log):
    cover(log, at(2026, 12, 7, 8, 0), 3)
    heartbeats(log, at(2026, 12, 7, 9, 30), 2)  # recording starts mid-way through 09:00
    log.flush()
    assert busy.load(log.path)["hours_covered"] == 3


def test_a_heartbeat_frame_from_our_area_marks_the_block(segments, log):
    listener = wt.Listener(conn=None, destination="", segments=segments, passings=log)

    def send(area):
        class Frame:
            headers = {}
            body = json.dumps([{"CT_MSG": {"area_id": area, "report_time": "1335", "time": "1"}}])
        listener.on_message(Frame())
        log.flush()
        return sqlite3.connect(log.path).execute("SELECT COUNT(*) FROM area_coverage").fetchone()[0]

    assert send("SX") == 0  # another area: the feed is up, but that says nothing about ours
    assert send("KG") == 1


def test_recent_trains_newest_first(log, monkeypatch):
    log.entered("1D20", desborough(log), {"from": "London St Pancras", "to": "Sheffield", "late": 3}, when=at(2026, 12, 7, 10, 5))
    log.entered("6M20", desborough(log, "up"), when=at(2026, 12, 7, 10, 9))
    log.entered("1Y03", seg_at(log, "Corby"), when=at(2026, 12, 7, 10, 10))
    log.flush(final=True)
    assert [(t["headcode"], t["time"][11:16], t["direction"]) for t in busy.recent(log.path)] == [
        ("6M20", "10:09", "up"), ("1D20", "10:05", "down")]
    assert busy.recent(log.path)[1]["to"] == "Sheffield"
    assert len(busy.recent(log.path, limit=1)) == 1
    assert busy.recent(log.path.parent / "none.db") == []

    import app as web
    monkeypatch.setattr(web, "DATA_DIR", log.path.parent)
    client = web.app.test_client()
    assert [t["headcode"] for t in client.get("/api/recent?place=Corby").get_json()["trains"]] == ["1Y03"]
    assert client.get("/api/recent?place=Leicester").status_code == 400


def test_old_map_links_open_the_map_view():
    import app as web
    assert web.app.test_client().get("/map").headers["Location"] == "/?view=map"
