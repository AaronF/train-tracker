import datetime as dt
import json

import pytest

import train_info as ti
import watch_trains as wt

LONDON = ti.LONDON


def tiploc(code, stanox, name):
    return json.dumps({"TiplocV1": {"transaction_type": "Create", "tiploc_code": code, "stanox": stanox,
                                    "tps_description": name, "description": None}})


def schedule(uid, headcode, stops, stp="P", start="2026-01-05", end="2026-12-11", days="1111100", atoc="EM"):
    """stops: (tiploc, kind, time) with kind 'dep', 'pass' or 'arr'."""
    locations = []
    for i, (code, kind, when) in enumerate(stops):
        loc = {"tiploc_code": code, "location_type": "LO" if i == 0 else "LT" if i == len(stops) - 1 else "LI",
               "arrival": None, "departure": None, "pass": None}
        loc[{"dep": "departure", "pass": "pass", "arr": "arrival"}[kind]] = when
        locations.append(loc)
    rec = {"CIF_train_uid": uid, "CIF_stp_indicator": stp, "transaction_type": "Create", "atoc_code": atoc,
           "schedule_start_date": start, "schedule_end_date": end, "schedule_days_runs": days,
           "schedule_segment": {"signalling_id": headcode, "schedule_location": locations}}
    if stp == "C":
        rec["schedule_segment"] = {}
    return json.dumps({"JsonScheduleV1": rec})


TIPLOCS = [
    tiploc("STPX", "87701", "ST PANCRAS INTERNATIONAL"),
    tiploc("KETRGNJ", "61006", "KETTERING NORTH JUNCTION"),
    tiploc("MRKTHRB", "59401", "MARKET HARBOROUGH"),
    tiploc("CORBY", "60011", "CORBY"),
    tiploc("KETR", "61009", "KETTERING"),
    tiploc("DESBORO", "59421", "DESBOROUGH"),
    tiploc("NTNG", "75001", "NOTTINGHAM"),
    tiploc("PADTON", "73000", "LONDON PADDINGTON"),
    tiploc("BRSTLTM", "81000", "BRISTOL TEMPLE MEADS"),
]
NORTH = [("STPX", "dep", "1632"), ("KETR", "dep", "1721H"), ("DESBORO", "pass", "1729"), ("NTNG", "arr", "1815")]


def store_from(*lines):
    store = ti.ScheduleStore()
    store.load(TIPLOCS + list(lines))
    return store


def at(hhmm, day="2026-11-30"):  # a Monday
    return dt.datetime.fromisoformat(f"{day}T{hhmm}:00").replace(tzinfo=LONDON)


# --- reading the schedule file --------------------------------------------

def test_keeps_only_trains_through_our_area():
    store = store_from(
        schedule("C10001", "1D53", NORTH),
        schedule("C20002", "1A01", [("PADTON", "dep", "1000"), ("BRSTLTM", "arr", "1140")]),
    )
    assert list(store.by_uid) == ["C10001"]


def test_names_are_tidied_and_times_read():
    s = store_from(schedule("C10001", "1D53", NORTH)).by_uid["C10001"][0]
    assert (s.origin, s.destination) == ("London St Pancras", "Nottingham")
    assert s.home_minutes == 17 * 60 + 29
    assert s.area_minutes == 17 * 60 + 21  # the half minute is dropped


def test_tidy_name_handles_brackets_and_abbreviations():
    assert ti.tidy_name("HOPE (EARLES SIDINGS) FHH") == "Hope (Earles Sidings) Fhh"
    assert ti.tidy_name("KETTERING NORTH JN") == "Kettering North Junction"
    assert ti.tidy_name("STOKE ON TRENT") == "Stoke on Trent"


def test_accepts_bytes_lines_as_read_from_gzip():
    store = ti.ScheduleStore()
    store.load([line.encode() for line in TIPLOCS + [schedule("C10001", "1D53", NORTH)]])
    assert len(store) == 1


def test_desborough_time_is_estimated_between_the_timing_points_either_side():
    # 8 minutes from Kettering North Jn (75.0 miles) to Market Harborough
    # (82.9); Desborough at 77.7 is about a third of the way.
    north = [("STPX", "dep", "1034"), ("KETR", "dep", "1130H"), ("KETRGNJ", "pass", "1132"), ("MRKTHRB", "arr", "1140"), ("NTNG", "arr", "1230")]
    south = [("NTNG", "dep", "1000"), ("MRKTHRB", "dep", "1050"), ("KETRGNJ", "pass", "1058"), ("KETR", "arr", "1100"), ("STPX", "arr", "1200")]
    corby = [("STPX", "dep", "1034"), ("KETR", "dep", "1130"), ("KETRGNJ", "pass", "1132"), ("CORBY", "arr", "1141")]
    store = store_from(schedule("C1", "1F07", north), schedule("C2", "1C30", south), schedule("C3", "1M10", corby))
    assert store.by_uid["C1"][0].home_minutes == 11 * 60 + 35
    assert store.by_uid["C2"][0].home_minutes == 10 * 60 + 55
    assert store.by_uid["C3"][0].home_minutes is None  # turns off for Corby before Desborough


# --- which schedule applies -----------------------------------------------

def test_find_matches_headcode_near_its_booked_time():
    store = store_from(schedule("C10001", "1D53", NORTH))
    assert store.find("1D53", at("17:10"))[0].uid == "C10001"
    assert store.find("1D53", at("09:00")) is None       # same headcode, wrong time of day
    assert store.find("1D53", at("17:10", "2026-12-05")) is None  # Saturday: doesn't run


def test_cancellation_and_overlay_beat_the_permanent_schedule():
    retimed = [("STPX", "dep", "1702"), ("KETR", "dep", "1751"), ("DESBORO", "pass", "1759"), ("NTNG", "arr", "1845")]
    store = store_from(
        schedule("C10001", "1D53", NORTH),
        schedule("C10001", "1D53", retimed, stp="O", start="2026-11-30", end="2026-11-30", days="1000000"),
        schedule("C10001", "", [], stp="C", start="2026-12-01", end="2026-12-01", days="0100000"),
    )
    assert store.running("C10001", dt.date(2026, 11, 30)).home_minutes == 17 * 60 + 59
    assert store.running("C10001", dt.date(2026, 12, 1)) is None
    assert store.running("C10001", dt.date(2026, 12, 2)).home_minutes == 17 * 60 + 29


def test_train_running_past_midnight_is_found_next_morning():
    late = [("STPX", "dep", "2335"), ("KETR", "dep", "0028"), ("DESBORO", "pass", "0036"), ("NTNG", "arr", "0120")]
    store = store_from(schedule("C30003", "1D99", late))
    found, run_date = store.find("1D99", at("00:30", "2026-12-01"))
    assert run_date == dt.date(2026, 11, 30)
    assert found.at(run_date, found.home_minutes) == at("00:36", "2026-12-01")


# --- joining live movements -----------------------------------------------

def movement(train_id, stanox, minutes, status):
    return {"header": {"msg_type": "0003"},
            "body": {"train_id": train_id, "loc_stanox": stanox, "timetable_variation": str(minutes),
                     "variation_status": status}}


def activation(train_id, uid, departs):
    return {"header": {"msg_type": "0001"},
            "body": {"train_id": train_id, "train_uid": uid, "origin_dep_timestamp": str(int(departs.timestamp() * 1000))}}


def test_describe_from_schedule_alone():
    info = ti.TrainInfo(store_from(schedule("C10001", "1D53", NORTH)))
    assert info.describe("1D53", at("17:10")) == {
        "from": "London St Pancras", "to": "Nottingham",
        "operator": "East Midlands Railway", "due": "17:29",
    }


def test_lateness_moves_the_expected_time():
    info = ti.TrainInfo(store_from(schedule("C10001", "1D53", NORTH)))
    now = at("17:23")
    info.on_messages([movement("871D53MX30", "61009", 4, "LATE")], now.timestamp())
    described = info.describe("1D53", now)
    assert (described["due"], described["expected"], described["late"]) == ("17:29", "17:33", 4)

    info.on_messages([movement("871D53MX30", "61009", 2, "EARLY")], now.timestamp())
    assert info.describe("1D53", now)["expected"] == "17:27"


def test_movements_elsewhere_and_off_route_are_ignored():
    info = ti.TrainInfo(store_from(schedule("C10001", "1D53", NORTH)))
    now = at("17:23")
    info.on_messages([movement("871D53MX30", "87701", 9, "LATE"), movement("871D53MX30", "61009", 0, "OFF ROUTE")], now.timestamp())
    assert "late" not in info.describe("1D53", now)


def test_activation_links_freight_with_no_headcode_in_its_schedule():
    freight = [("NTNG", "dep", "1500"), ("DESBORO", "pass", "1640"), ("KETR", "pass", "1648"), ("STPX", "arr", "1800")]
    info = ti.TrainInfo(store_from(schedule("F40004", "", freight, atoc="ZZ")))
    now = at("16:30")
    assert info.describe("6M41", now) is None
    info.on_messages([activation("756M41CA30", "F40004", at("15:00"))], now.timestamp())
    assert info.describe("6M41", now) == {"from": "Nottingham", "to": "London St Pancras", "due": "16:40"}


def test_unknown_train_with_only_lateness():
    info = ti.TrainInfo(store_from())
    now = at("12:00")
    info.on_messages([movement("870Z01MX30", "59421", 7, "LATE")], now.timestamp())
    assert info.describe("0Z01", now) == {"late": 7}
    assert info.describe("9X99", now) is None


@pytest.mark.parametrize("junk", [None, {}, "x", [None, 1, {"header": 1}, {"header": {}, "body": {}}]])
def test_junk_frames_are_tolerated(junk):
    ti.TrainInfo(store_from()).on_messages(junk)


# --- backend wiring --------------------------------------------------------

class _Frame:
    def __init__(self, body, subscription):
        self.body = json.dumps(body)
        self.headers = {"subscription": subscription}


def test_listener_routes_movements_and_td_frames_apart():
    segments = wt.segment_maker.make_segments()
    info = ti.TrainInfo(store_from(schedule("C10001", "1D53", NORTH)))
    listener = wt.Listener(None, "/topic/x", segments, info)

    listener.on_message(_Frame([movement("871D53MX30", "61009", 3, "LATE")], "mvt"))
    listener.on_message(_Frame([{"CA_MSG": {"area_id": "KG", "descr": "1D53", "to": "0021"}}], "td"))

    assert listener.frames == 1  # only the TD frame counts towards the status line
    assert info.messages == 1
    assert wt.build_info_payload(segments, info)["1D53"]["late"] == 3
