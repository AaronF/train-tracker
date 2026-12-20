import datetime as dt

import pytest

import passing_log
import segment_maker
import unusual
from train_info import LONDON


@pytest.fixture
def log(tmp_path):
    return passing_log.PassingLog(tmp_path, segment_maker.make_segments())


def seg_at(log, place, direction="down"):
    return next(s for s, (p, _, d) in log.watched.items() if p == place and d == direction)


def run(log, headcode, day, hour=10, places=("Wellingborough", "Kettering", "Desborough"), info=None):
    """One train along the line on 2026-12-`day`, a few minutes per place."""
    start = dt.datetime(2026, 12, 1, hour, tzinfo=LONDON) + dt.timedelta(days=day - 1)
    for i, place in enumerate(places):
        log.entered(headcode, seg_at(log, place), info, when=(start + dt.timedelta(minutes=6 * i)).timestamp())


def found(log, days=3660):
    log.flush(final=True)
    return [(t["headcode"], t["reasons"]) for t in unusual.load(log.path, days)["trains"]]


EMR = {"operator": "East Midlands Railway", "from": "London St Pancras", "to": "Sheffield"}
FREIGHT = {"from": "Bardon Hill", "to": "Angerstein Wharf"}


def test_a_run_is_one_entry_with_every_place(log):
    run(log, "1Z50", 5)
    log.flush(final=True)
    [train] = unusual.load(log.path)["trains"]
    assert train["places"] == ["Wellingborough", "Kettering", "Desborough"]
    assert train["labels"] == ["One-off", "Not in the timetable"]
    assert train["time"].startswith("2026-12-05T10:00")


def test_ordinary_trains_are_left_out(log):
    run(log, "1B31", 5, info=EMR)
    run(log, "6M20", 5, info=FREIGHT)
    assert found(log) == []


def test_each_reason(log):
    run(log, "6Z59", 2, info=FREIGHT)
    run(log, "1Q23", 2, info={"from": "Derby", "to": "Derby"})
    run(log, "0F59", 2, info={"from": "Leicester", "to": "Kettering"})
    run(log, "1Y99", 2)
    assert sorted(found(log)) == [("0F59", ["light engine"]), ("1Q23", ["test"]),
                                  ("1Y99", ["unscheduled"]), ("6Z59", ["one-off"])]


def test_6q_engineers_train_is_not_a_test_train(log):
    run(log, "6Q62", 2, info={"from": "Trent Sidings", "to": "Cricklewood"})
    assert found(log) == []


def test_unscheduled_freight_is_left_out(log):
    run(log, "4D31", 2)
    run(log, "6Z05", 2)  # still a one-off
    run(log, "0M79", 2)  # still a light engine
    run(log, "5Q73", 2)  # empty coaches aren't freight
    assert sorted(found(log)) == [("0M79", ["light engine", "unscheduled"]), ("5Q73", ["unscheduled"]),
                                  ("6Z05", ["one-off"])]


def test_unscheduled_train_seen_at_one_place_is_left_out(log):
    run(log, "1Y99", 2, places=("Wellingborough",))
    assert found(log) == []


def test_headcode_reused_later_in_the_day_is_two_runs(log):
    run(log, "0Z13", 5, hour=7)
    run(log, "0Z13", 5, hour=19)
    assert [h for h, _ in found(log)] == ["0Z13", "0Z13"]


def test_regular_drops_out_after_four_other_days(log):
    for day in range(1, 7):
        run(log, "0F59", day, info={"from": "Leicester", "to": "Kettering"})
    # Days 1 to 4 have fewer than 4 days before them; days 5 and 6 are a regular.
    assert len(found(log)) == 4


def test_same_headcode_to_a_new_place_each_night_is_a_regular(log):
    for day in range(1, 7):
        run(log, "6Z08", day, hour=21, info={"from": "Wellingborough", "to": f"Worksite {day}"})
    assert len(found(log)) == 4


def test_regular_is_judged_over_the_last_four_weeks_only(log):
    for day in range(1, 6):
        run(log, "0F59", day, info={"from": "Leicester", "to": "Kettering"})
    run(log, "0F59", 31, info={"from": "Leicester", "to": "Kettering"})
    assert len(found(log)) == 5  # day 5 is a regular; day 31 is news again


def test_new_passenger_route_after_warm_up(log):
    for day in range(1, 17):
        run(log, "1B31", day, info=EMR)
    run(log, "1B99", 16, info={"from": "London St Pancras", "to": "Scarborough"})
    run(log, "1B98", 3, info={"from": "London St Pancras", "to": "Skegness"})  # too early to judge
    assert found(log) == [("1B99", ["new route"])]


def test_test_train_is_not_also_a_new_route(log):
    for day in range(1, 17):
        run(log, "1B31", day, info=EMR)
    run(log, "1Q69", 16, info={"from": "South Croydon", "to": "Derby R.T.C."})
    assert found(log) == [("1Q69", ["test"])]


def test_window_counts_back_from_the_last_day_recorded(log):
    run(log, "1Z10", 1)
    run(log, "1Z20", 20)
    assert [h for h, _ in found(log, days=7)] == ["1Z20"]
    assert [h for h, _ in found(log, days=30)] == ["1Z20", "1Z10"]


def test_no_database_yet(tmp_path):
    log = unusual.load(tmp_path / "passings.db")
    assert log["trains"] == [] and log["first"] is None


def test_api_serves_the_log(log, monkeypatch):
    import app
    run(log, "1Z50", 5)
    log.flush(final=True)
    monkeypatch.setattr(app, "DATA_DIR", log.path.parent)
    client = app.app.test_client()
    assert [t["headcode"] for t in client.get("/api/unusual").get_json()["trains"]] == ["1Z50"]
    assert client.get("/api/unusual?days=0").status_code == 400
    assert client.get("/unusual").status_code == 200
