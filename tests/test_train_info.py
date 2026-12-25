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
    """stops: (tiploc, kind, time[, public time]) with kind 'dep', 'pass' or 'arr'."""
    locations = []
    for i, (code, kind, when, *public) in enumerate(stops):
        loc = {"tiploc_code": code, "location_type": "LO" if i == 0 else "LT" if i == len(stops) - 1 else "LI",
               "arrival": None, "departure": None, "pass": None, "public_arrival": None, "public_departure": None}
        loc[{"dep": "departure", "pass": "pass", "arr": "arrival"}[kind]] = when
        if public:
            loc["public_arrival" if kind == "arr" else "public_departure"] = public[0]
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


def test_every_station_on_the_map_gets_a_time_whether_or_not_it_stops():
    store = store_from(schedule("C1", "1D53", [
        ("STPX", "dep", "1632", "1632"), ("KETR", "pass", "1721H"), ("MRKTHRB", "dep", "1733H", "1733"), ("NTNG", "arr", "1815", "1816")]))
    info = ti.TrainInfo(store)
    assert info.times("1D53", at("17:10")) == {"Kettering": "17:21", "Market Harborough": "17:33"}
    assert info.times("9X99", at("17:10")) == {}
    segments = wt.segment_maker.make_segments()
    next(iter(segments.values()))["trains"].append("1D53")
    info.times = lambda code, now=None, times=info.times: times(code, at("17:10"))
    info.describe = lambda code, now=None, describe=info.describe: describe(code, at("17:10"))
    assert wt.build_info_payload(segments, info)["1D53"]["at"] == {"Kettering": "17:21", "Market Harborough": "17:33"}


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


# --- stops ----------------------------------------------------------------

LUTON = tiploc("LUTON", "62011", "LUTON")
TO_CORBY = [("STPX", "dep", "2212", "2212"), ("LUTON", "dep", "2238H", "2238"), ("WLNGBRO", "dep", "2306", "2306"),
            ("KETR", "dep", "2314H", "2314"), ("KETRGNJ", "pass", "2318"), ("CORBY", "arr", "2324", "2324")]
WELLINGBOROUGH = tiploc("WLNGBRO", "61100", "WELLINGBOROUGH")


def corby_train():
    return ti.TrainInfo(store_from(LUTON, WELLINGBOROUGH, schedule("C30003", "1Y49", TO_CORBY)))


def test_stops_say_which_side_of_our_area_they_are():
    assert corby_train().stops("1Y49", at("23:00")) == [
        {"name": "London St Pancras", "time": "22:12", "where": "before"},
        {"name": "Luton", "time": "22:38", "where": "before"},
        {"name": "Wellingborough", "time": "23:06", "where": "Wellingborough"},
        {"name": "Kettering", "time": "23:14", "where": "Kettering"},
        {"name": "Corby", "time": "23:24", "where": "Corby"},
    ]
    assert corby_train().stops("9X99", at("23:00")) == []


def test_stops_nobody_can_use_are_left_out_of_a_passenger_train():
    # Booked to stand at Luton with no public time: a crew change, say.
    stops = [("STPX", "dep", "1632", "1632"), ("LUTON", "dep", "1700"), ("KETR", "dep", "1721H", "1721"), ("NTNG", "arr", "1815", "1815")]
    info = ti.TrainInfo(store_from(LUTON, schedule("C10001", "1D53", stops)))
    assert [s["name"] for s in info.stops("1D53", at("17:10"))] == ["London St Pancras", "Kettering", "Nottingham"]


def test_freight_keeps_every_booked_stop():
    # No public times at all, so the working times are used.
    stops = [("NTNG", "dep", "1500"), ("MRKTHRB", "pass", "1630"), ("KETR", "dep", "1650"), ("STPX", "arr", "1900")]
    info = ti.TrainInfo(store_from(schedule("F10001", "6M41", stops, atoc="ZZ")))
    assert info.stops("6M41", at("16:30")) == [
        {"name": "Nottingham", "time": "15:00", "where": "before"},
        {"name": "Kettering", "time": "16:50", "where": "Kettering"},
        {"name": "London St Pancras", "time": "19:00", "where": "after"},
    ]


def marked(stops):
    return [(s["name"], "passed" if s.get("passed") else "here" if s.get("here") else "") for s in stops]


def stops_when_in(berth, headcode="1Y49", info=None, when="23:00"):
    """The marked stops published for a train sitting in a signal berth."""
    segments = wt.segment_maker.make_segments()
    wt.to_segment({"descr": headcode, "to": berth}, segments)
    info = info or corby_train()
    info.describe = lambda code, now=None, describe=info.describe: describe(code, at(when))
    info.stops = lambda code, now=None, stops=info.stops: stops(code, at(when))
    return marked(wt.build_info_payload(segments, info)[headcode]["stops"])


def test_a_train_short_of_our_stations_has_only_passed_the_stops_before_the_area():
    # 0021: the first segment of the down fast, south of Wellingborough.
    assert stops_when_in("0021") == [
        ("London St Pancras", "passed"), ("Luton", "passed"), ("Wellingborough", ""), ("Kettering", ""), ("Corby", "")]


def test_a_train_in_a_station_is_here():
    assert stops_when_in("0053") == [  # Kettering, down fast
        ("London St Pancras", "passed"), ("Luton", "passed"), ("Wellingborough", "passed"), ("Kettering", "here"), ("Corby", "")]


def test_a_train_ending_its_run_in_the_other_platform_has_passed_the_rest():
    assert stops_when_in("3962") == [  # Corby, up slow
        ("London St Pancras", "passed"), ("Luton", "passed"), ("Wellingborough", "passed"), ("Kettering", "passed"), ("Corby", "here")]


def test_a_station_on_the_other_pair_of_lines_is_ahead_of_a_down_train():
    # Still on the down fast north of Wellingborough: Corby is only on the slow lines.
    assert stops_when_in("0042")[-2:] == [("Kettering", ""), ("Corby", "")]
    # On the down slow past Kettering, with Corby still to come.
    assert stops_when_in("3951")[-3:] == [("Wellingborough", "passed"), ("Kettering", "passed"), ("Corby", "")]


def test_an_up_train_counts_the_other_way():
    from_corby = [("CORBY", "dep", "0700", "0700"), ("KETR", "dep", "0710", "0710"), ("WLNGBRO", "dep", "0718", "0718"), ("STPX", "arr", "0815", "0815")]
    info = ti.TrainInfo(store_from(WELLINGBOROUGH, schedule("C40004", "1P10", from_corby)))
    # 0044: up fast between Kettering and Wellingborough.
    assert stops_when_in("0044", "1P10", info, "07:12") == [
        ("Corby", "passed"), ("Kettering", "passed"), ("Wellingborough", ""), ("London St Pancras", "")]


def test_a_train_with_no_schedule_has_no_stops():
    info = ti.TrainInfo(store_from())
    info.on_messages([movement("870Z01MX30", "59421", 7, "LATE")], now=at("12:00").timestamp())
    segments = wt.segment_maker.make_segments()
    wt.to_segment({"descr": "0Z01", "to": "0021"}, segments)
    assert "stops" not in wt.build_info_payload(segments, info).get("0Z01", {})


# --- the next booked train --------------------------------------------------

SOUTH_VIA_HOME = [("NTNG", "dep", "0800"), ("MRKTHRB", "pass", "0830"), ("KETR", "dep", "0840"), ("STPX", "arr", "0930")]
NORTH_VIA_HOME = [("STPX", "dep", "1632"), ("KETR", "dep", "1720"), ("MRKTHRB", "pass", "1730"), ("NTNG", "arr", "1815")]


def test_next_train_is_the_first_booked_past_desborough_after_now():
    info = ti.TrainInfo(store_from(schedule("C10001", "1D53", NORTH_VIA_HOME), schedule("C10002", "1B20", SOUTH_VIA_HOME),
                                   schedule("F10001", "", NORTH_VIA_HOME, atoc="ZZ"), WELLINGBOROUGH))
    found = info.next_home(at("12:00"))
    assert (found["headcode"], found["from"], found["to"]) == ("1D53", "London St Pancras", "Nottingham")
    assert found["due"].startswith("2026-11-30T17:2")
    # After the last one of the day it is tomorrow's first.
    assert info.next_home(at("20:00"))["due"].startswith("2026-12-01T08:3")


def test_next_train_skips_days_with_no_service():
    # Friday evening, with the timetable weekdays only and Monday cancelled.
    info = ti.TrainInfo(store_from(schedule("C10002", "1B20", SOUTH_VIA_HOME),
                                   schedule("C10002", "", [], stp="C", start="2026-12-07", end="2026-12-07")))
    assert info.next_home(at("20:00", "2026-12-04"))["due"].startswith("2026-12-08T08:3")
    assert ti.TrainInfo(store_from()).next_home(at("20:00")) is None


def test_next_train_after_midnight_can_be_yesterdays():
    late = [("STPX", "dep", "2315"), ("KETR", "dep", "0010"), ("MRKTHRB", "pass", "0020"), ("NTNG", "arr", "0100")]
    info = ti.TrainInfo(store_from(schedule("C10003", "1D99", late)))
    assert info.next_home(at("00:01", "2026-12-01"))["due"].startswith("2026-12-01T00:1")


def test_next_payload_says_which_way(monkeypatch):
    info = ti.TrainInfo(store_from(schedule("C10002", "1B20", SOUTH_VIA_HOME)))
    monkeypatch.setattr(info, "next_home", lambda now=None, real=info.next_home: real(at("07:00")))
    payload = wt.build_next_payload(info)
    assert payload["direction"] == "up" and payload["headcode"] == "1B20" and "at" not in payload
    monkeypatch.setattr(info, "next_home", lambda now=None: None)
    assert wt.build_next_payload(info) == {}
