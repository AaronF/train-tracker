import datetime as dt
import sqlite3

import pytest

import busy_report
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


def test_desborough_is_found_on_both_fast_lines(log):
    assert sorted(log.homes.values()) == ["down", "up"]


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
    log.entered("6L45", next(iter(log.homes)), when=at(2026, 12, 1, 2, 0))
    log.flush()
    [row] = saved(log)
    assert (row["operator"], row["late"]) == (None, None)


def test_other_segments_are_not_logged(segments, log):
    entered = wt.to_segment({"descr": "6Z76", "to": "0053"}, segments)
    assert not log.entered("6Z76", entered)


def test_step_within_a_segment_is_not_a_new_entry(segments):
    wt.to_segment({"descr": "1D63", "to": "0192"}, segments)
    assert wt.to_segment({"descr": "1D63", "from": "0192", "to": "0195"}, segments) is None


def test_same_train_again_soon_counts_once(log):
    home = next(s for s, d in log.homes.items() if d == "up")
    assert log.entered("6L45", home, when=at(2026, 12, 1, 2, 0))
    assert not log.entered("6L45", home, when=at(2026, 12, 1, 2, 3))
    assert log.entered("6L45", home, when=at(2026, 12, 1, 5, 0))  # a later run with the same headcode
    log.flush()
    assert [r["kind"] for r in saved(log)] == ["freight", "freight"]


def test_flush_waits_for_the_interval(tmp_path, segments, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(passing_log.time, "monotonic", lambda: clock[0])
    log = passing_log.PassingLog(tmp_path, segments, flush_seconds=1800)
    log.entered("1A01", next(iter(log.homes)), when=at(2026, 12, 1, 9, 0))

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
    log.entered("1A01", next(iter(log.homes)), when=at(2026, 12, 1, 9, 0))
    assert log.flush() == 0

    blocker.unlink()
    assert log.flush() == 1


def test_report_averages_over_days_seen(log):
    home = next(iter(log.homes))
    for day, hour, code in [(1, 8, "1A01"), (1, 8, "1A02"), (1, 9, "1A03"), (8, 8, "1A04")]:  # two Tuesdays
        log.entered(code, home, when=at(2026, 12, day, hour, 0))
    log.flush()
    seen, daily, hourly = busy_report.summarise(busy_report.read_rows(log.path))
    assert seen["Tue"] == 2
    assert daily["Tue"] == 2.0
    assert hourly[("Tue", 8)] == 1.5


def test_report_with_no_database_yet(tmp_path):
    assert busy_report.read_rows(tmp_path / "passings.db") == []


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
