"""Who each train on the map is: where it's from, where it's going, when it
is booked past Desborough and how late it is running.

The TD feed that drives the map only gives a four-character headcode. Two
more Network Rail sources, on the same account, fill in the rest:

- SCHEDULE: a daily file of timetabled trains (origin, destination, operator
  and a booked time at every timing point). Loaded into ScheduleStore, keeping
  only trains that pass through our area.
- Train Movements (TRUST): live reports of trains passing timing points, with
  minutes early or late. Activation messages also tie a running train to its
  schedule, which is the only link for freight, whose schedules carry no
  headcode.

TrainInfo joins the two and answers describe(headcode).

Formats are documented at https://wiki.openraildata.com (SCHEDULE, Schedule
Records, Train Movement, Train Activation).
"""
from __future__ import annotations

import base64
import datetime as dt
import gzip
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Iterable, Optional
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")

SCHEDULE_URL = "https://publicdatafeeds.networkrail.co.uk/ntrod/CifFileAuthenticate?type={type}&day=toc-full"
MOVEMENT_TOPIC = "/topic/TRAIN_MVT_ALL_TOC"

# Timing points on our lines, as TRUST location codes (STANOX).
HOME_STANOX = "59421"  # Desborough
AREA_STANOX = frozenset({
    "61100",  # Wellingborough
    "61010",  # Kettering South Jn
    "61009",  # Kettering
    "61006",  # Kettering North Jn
    HOME_STANOX,
    "59411",  # Braybrook
    "59401",  # Market Harborough
    "60011",  # Corby
})

# The stations among them, named as the map names them (passing_log.PLACES).
# A stop at one of these can be checked against where the train is on the map.
AREA_PLACES = {
    "61100": "Wellingborough",
    "61009": "Kettering",
    "59401": "Market Harborough",
    "60011": "Corby",
}

# Schedules give no time at Desborough: trains are booked at Kettering North
# Junction (or Kettering) and then Market Harborough. The Desborough time is
# estimated between those by distance, in miles from London St Pancras.
HOME_MILES = 77.7
SOUTH_OF_HOME = {"61006": 75.0, "61009": 72.0}  # Kettering North Jn, Kettering
NORTH_OF_HOME = {"59401": 82.9}  # Market Harborough

# Timetable names that read better another way on the board.
NAME_FIXES = {"St Pancras International": "London St Pancras"}

OPERATORS = {
    "EM": "East Midlands Railway",
    "XC": "CrossCountry",
    "TL": "Thameslink",
}

# A headcode is reused by different trains through the day, so a schedule only
# matches a train on the map if it is booked through our area about now.
MATCH_WINDOW = dt.timedelta(hours=3)
# Lateness reported longer ago than this is no longer worth showing.
DELAY_MAX_AGE_SECONDS = 2 * 60 * 60
ACTIVATION_MAX_AGE_SECONDS = 36 * 60 * 60


def parse_wtt_time(value: Optional[str]) -> Optional[int]:
    """'1146H' -> minutes after midnight (the H half-minute is dropped)."""
    if not value or len(value) < 4 or not value[:4].isdigit():
        return None
    return int(value[:2]) * 60 + int(value[2:4])


def clock(minutes: Optional[int]) -> str:
    return "" if minutes is None else f"{minutes // 60:02}:{minutes % 60:02}"


def tidy_name(raw: str) -> str:
    """'MARKET HARBOROUGH' -> 'Market Harborough'."""
    small = {"And", "On", "Of", "Le", "In", "Upon"}
    # capitalize() would leave "(earles" alone: the first character is a bracket.
    words = ["(" + w[1:].capitalize() if w.startswith("(") else w.capitalize() for w in raw.strip().split()]
    words = [w.lower() if i and w in small else w for i, w in enumerate(words)]
    name = " ".join(words)
    for short, full in ((" Jn", " Junction"), (" Sdgs", " Sidings"), (" Sdg", " Siding"), (" Intl", " International")):
        if name.endswith(short):
            name = name[: -len(short)] + full
    return NAME_FIXES.get(name, name)


def estimate_home_minutes(timed: dict[str, tuple[int, dict[str, Any]]]) -> Optional[int]:
    """Booked time past Desborough, from the timing points either side.

    `timed` maps STANOX -> (position in the schedule, location record) for
    the area timing points this train is booked at.
    """
    south = next((code for code in SOUTH_OF_HOME if code in timed), None)
    north = next((code for code in NORTH_OF_HOME if code in timed), None)
    if not south or not north:
        return None  # e.g. a Corby train: it never comes this way

    def leaving(loc: dict[str, Any]) -> Optional[int]:
        return parse_wtt_time(loc.get("pass") or loc.get("departure") or loc.get("arrival"))

    def reaching(loc: dict[str, Any]) -> Optional[int]:
        return parse_wtt_time(loc.get("pass") or loc.get("arrival") or loc.get("departure"))

    span = NORTH_OF_HOME[north] - SOUTH_OF_HOME[south]
    if timed[south][0] < timed[north][0]:  # northbound
        start, finish = leaving(timed[south][1]), reaching(timed[north][1])
        share = (HOME_MILES - SOUTH_OF_HOME[south]) / span
    else:
        start, finish = leaving(timed[north][1]), reaching(timed[south][1])
        share = (NORTH_OF_HOME[north] - HOME_MILES) / span
    if start is None or finish is None:
        return None
    return round(start + ((finish - start) % (24 * 60)) * share) % (24 * 60)


class Schedule:
    """One timetabled train, as much of it as the board needs."""

    __slots__ = ("uid", "stp", "start", "end", "days", "headcode", "atoc", "origin", "destination",
                 "departs", "area_minutes", "home_minutes", "place_minutes", "stops")

    def __init__(self, uid: str, stp: str, start: dt.date, end: dt.date, days: str, headcode: str = "",
                 atoc: str = "", origin: str = "", destination: str = "", departs: Optional[int] = None,
                 area_minutes: Optional[int] = None, home_minutes: Optional[int] = None,
                 place_minutes: Optional[dict[str, int]] = None,
                 stops: tuple[tuple[str, Optional[int], str], ...] = ()):
        self.uid = uid
        self.stp = stp  # C cancelled, N short-term new, O overlay, P permanent
        self.start = start
        self.end = end
        self.days = days  # seven characters, Monday first, '1' = runs
        self.headcode = headcode
        self.atoc = atoc
        self.origin = origin
        self.destination = destination
        self.departs = departs  # minutes after midnight at the origin
        self.area_minutes = area_minutes  # first booked time in our area
        self.home_minutes = home_minutes  # booked (estimated) time past Desborough
        # The same at each station on the map it is booked through, stopping or not.
        self.place_minutes = place_minutes or {}
        # Where it calls, in order: (name, minutes after midnight, where). `where`
        # is "before" or "after" our area, the place's name on the map for a
        # station in it, or "" for anywhere else in it.
        self.stops = stops

    def runs_on(self, day: dt.date) -> bool:
        return self.start <= day <= self.end and self.days[day.weekday()] == "1"

    def at(self, run_date: dt.date, minutes: Optional[int]) -> Optional[dt.datetime]:
        """Clock time of `minutes` for the run that set off on run_date."""
        if minutes is None:
            return None
        # A time earlier than the departure means the train has run past midnight.
        days = 1 if self.departs is not None and minutes < self.departs else 0
        midnight = dt.datetime.combine(run_date + dt.timedelta(days=days), dt.time(), tzinfo=LONDON)
        return midnight + dt.timedelta(minutes=minutes)


class ScheduleStore:
    """Schedules for trains through our area, from one or more SCHEDULE files."""

    def __init__(self, area_stanox: Iterable[str] = AREA_STANOX, home_stanox: str = HOME_STANOX):
        self.area_stanox = frozenset(area_stanox)
        self.home_stanox = home_stanox
        self.by_uid: dict[str, list[Schedule]] = {}
        self.by_headcode: dict[str, set[str]] = {}

    def __len__(self) -> int:
        return sum(1 for versions in self.by_uid.values() for s in versions if s.stp != "C")

    def load(self, lines: Iterable[Any]) -> int:
        """Read one SCHEDULE file (newline-delimited JSON). Returns schedules kept.

        TIPLOC records (location codes and names) come before the schedules
        that use them, so one pass is enough.
        """
        names: dict[str, str] = {}
        area: dict[str, str] = {}  # TIPLOC -> STANOX, for our timing points
        cancellations: list[Schedule] = []
        kept = 0

        for line in lines:
            if isinstance(line, bytes):
                line = line.decode("utf-8", "replace")
            if '"TiplocV1"' in line:
                rec = json.loads(line)["TiplocV1"]
                code = (rec.get("tiploc_code") or "").strip()
                names[code] = tidy_name(rec.get("tps_description") or rec.get("description") or code)
                stanox = (rec.get("stanox") or "").strip()
                if stanox in self.area_stanox:
                    area[code] = stanox
                continue
            if '"JsonScheduleV1"' not in line:
                continue
            # Cheap test before the costly parse: most trains never come near us.
            is_cancellation = '"CIF_stp_indicator":"C"' in line or '"CIF_stp_indicator": "C"' in line
            if not is_cancellation and not any(f'"{code}"' in line for code in area):
                continue

            rec = json.loads(line)["JsonScheduleV1"]
            if (rec.get("transaction_type") or "Create").lower() != "create":
                continue
            schedule = self._build(rec, names, area)
            if schedule is None:
                continue
            if schedule.stp == "C":
                cancellations.append(schedule)
                continue
            self._add(schedule)
            kept += 1

        # A cancellation carries no locations, so only keep those for trains we hold.
        for schedule in cancellations:
            if schedule.uid in self.by_uid:
                self._add(schedule)

        if not area:
            logging.warning("schedule_no_area_locations: file had no TIPLOC records for our timing points")
        return kept

    def _build(self, rec: dict[str, Any], names: dict[str, str], area: dict[str, str]) -> Optional[Schedule]:
        try:
            start = dt.date.fromisoformat(rec["schedule_start_date"])
            end = dt.date.fromisoformat(rec["schedule_end_date"])
        except (KeyError, TypeError, ValueError):
            return None
        days = rec.get("schedule_days_runs") or "0000000"
        uid = (rec.get("CIF_train_uid") or "").strip()
        stp = rec.get("CIF_stp_indicator") or "P"
        if not uid or len(days) != 7:
            return None
        if stp == "C":
            return Schedule(uid, stp, start, end, days)

        segment = rec.get("schedule_segment") or {}
        locations = segment.get("schedule_location") or []
        if len(locations) < 2:
            return None

        area_minutes = None
        timed: dict[str, tuple[int, dict[str, Any]]] = {}
        in_area = []  # positions in the schedule of our timing points
        for position, loc in enumerate(locations):
            stanox = area.get(loc.get("tiploc_code"))
            if stanox is None:
                continue
            in_area.append(position)
            if area_minutes is None:
                area_minutes = parse_wtt_time(loc.get("pass") or loc.get("departure") or loc.get("arrival"))
            timed.setdefault(stanox, (position, loc))
        if area_minutes is None:
            return None
        if self.home_stanox in timed:  # booked there outright (not seen in practice)
            home_loc = timed[self.home_stanox][1]
            home_minutes = parse_wtt_time(home_loc.get("pass") or home_loc.get("departure") or home_loc.get("arrival"))
        else:
            home_minutes = estimate_home_minutes(timed)

        first, last = locations[0], locations[-1]
        return Schedule(
            uid, stp, start, end, days,
            headcode=(segment.get("signalling_id") or "").strip(),
            atoc=rec.get("atoc_code") or "",
            origin=names.get(first.get("tiploc_code"), first.get("tiploc_code") or ""),
            destination=names.get(last.get("tiploc_code"), last.get("tiploc_code") or ""),
            departs=parse_wtt_time(first.get("departure")),
            area_minutes=area_minutes,
            home_minutes=home_minutes,
            place_minutes=self._place_minutes(timed),
            stops=self._stops(locations, names, area, in_area[0], in_area[-1]),
        )

    @staticmethod
    def _place_minutes(timed: dict[str, tuple[int, dict[str, Any]]]) -> dict[str, int]:
        """When the train is booked at each of our stations: the public time if it has one."""
        found = {}
        for stanox, place in AREA_PLACES.items():
            loc = timed.get(stanox, (0, {}))[1]
            minutes = parse_wtt_time(loc.get("public_departure") or loc.get("pass") or loc.get("departure")
                                     or loc.get("public_arrival") or loc.get("arrival"))
            if minutes is not None:
                found[place] = minutes
        return found

    @staticmethod
    def _stops(locations: list[dict[str, Any]], names: dict[str, str], area: dict[str, str],
               first_in_area: int, last_in_area: int) -> tuple[tuple[str, Optional[int], str], ...]:
        """Where the train calls, with the time a passenger would be given.

        A passenger train's timetable also has stops nobody can use (to change
        crew, or wait for a path). Those have no public time and are left out.
        Freight has no public times at all, so every booked stop is kept.
        """
        advertised = bool(locations[0].get("public_departure"))
        stops = []
        for position, loc in enumerate(locations):
            ends = position in (0, len(locations) - 1)
            public = loc.get("public_departure") or loc.get("public_arrival")
            if not ends and (loc.get("pass") or (advertised and not public)):
                continue
            if position == len(locations) - 1:
                when = loc.get("public_arrival") or loc.get("arrival")
            else:
                when = loc.get("public_departure") or loc.get("departure") or loc.get("public_arrival") or loc.get("arrival")
            code = loc.get("tiploc_code") or ""
            if position < first_in_area:
                where = "before"
            elif position > last_in_area:
                where = "after"
            else:
                where = AREA_PLACES.get(area.get(code, ""), "")
            stops.append((names.get(code, code), parse_wtt_time(when), where))
        return tuple(stops)

    def _add(self, schedule: Schedule) -> None:
        self.by_uid.setdefault(schedule.uid, []).append(schedule)
        if schedule.headcode:
            self.by_headcode.setdefault(schedule.headcode, set()).add(schedule.uid)

    def running(self, uid: str, run_date: dt.date) -> Optional[Schedule]:
        """The version of a train that applies on a date, or None if it doesn't run.

        Of the versions valid that day the lowest indicator letter wins:
        a cancellation (C) or overlay (O) beats the permanent schedule (P).
        """
        valid = [s for s in self.by_uid.get(uid, []) if s.runs_on(run_date)]
        if not valid:
            return None
        best = min(valid, key=lambda s: s.stp)
        return None if best.stp == "C" else best

    def find(self, headcode: str, now: dt.datetime) -> Optional[tuple[Schedule, dt.date]]:
        """The train with this headcode booked through our area closest to now."""
        best = None
        today = now.astimezone(LONDON).date()
        for uid in self.by_headcode.get(headcode, ()):
            for run_date in (today, today - dt.timedelta(days=1)):
                schedule = self.running(uid, run_date)
                if schedule is None or schedule.headcode != headcode:
                    continue
                gap = abs(schedule.at(run_date, schedule.area_minutes) - now)
                if gap <= MATCH_WINDOW and (best is None or gap < best[0]):
                    best = (gap, schedule, run_date)
        return (best[1], best[2]) if best else None


    def next_home(self, now: dt.datetime) -> Optional[tuple[Schedule, dt.datetime]]:
        """The next train booked past Desborough after `now`, and when, up to a week ahead.

        Only trains with a headcode, which leaves out freight: many freight
        paths are booked every day and used only when there is a load.
        """
        best: Optional[tuple[Schedule, dt.datetime]] = None
        today = now.astimezone(LONDON).date()
        for ahead in range(-1, 8):  # yesterday's trains can still be to come after midnight
            run_date = today + dt.timedelta(days=ahead)
            if best and best[1].date() < run_date:
                break  # a train is never due before the day it sets off
            for uid, versions in self.by_uid.items():
                if not any(s.headcode and s.home_minutes is not None for s in versions):
                    continue
                schedule = self.running(uid, run_date)
                if schedule is None or not schedule.headcode:
                    continue
                due = schedule.at(run_date, schedule.home_minutes)
                if due and due > now and (best is None or due < best[1]):
                    best = (schedule, due)
        return best


class TrainInfo:
    """Live picture of the trains near us, fed by Train Movements messages."""

    def __init__(self, store: Optional[ScheduleStore] = None, area_stanox: Iterable[str] = AREA_STANOX):
        self.store = store or ScheduleStore()
        self.area_stanox = frozenset(area_stanox)
        self._lock = threading.Lock()
        # TRUST train id -> (schedule uid, run date, seen at). Kept only for
        # trains whose schedule passes through our area.
        self._activations: dict[str, tuple[str, dt.date, float]] = {}
        # headcode -> (minutes late, negative if early; TRUST train id; seen at)
        self._delays: dict[str, tuple[int, str, float]] = {}
        self.messages = 0

    def replace_store(self, store: ScheduleStore) -> None:
        with self._lock:
            self.store = store

    def on_messages(self, batch: Any, now: Optional[float] = None) -> None:
        """Take one frame from the Train Movements topic: a list of messages."""
        if not isinstance(batch, list):
            return
        now = time.time() if now is None else now
        with self._lock:
            for message in batch:
                if not isinstance(message, dict):
                    continue
                header, body = message.get("header"), message.get("body")
                if not isinstance(header, dict) or not isinstance(body, dict):
                    continue
                self.messages += 1
                kind = header.get("msg_type")
                if kind == "0001":
                    self._activation(body, now)
                elif kind == "0003":
                    self._movement(body, now)

    def _activation(self, body: dict[str, Any], now: float) -> None:
        train_id = body.get("train_id") or ""
        uid = (body.get("train_uid") or "").strip()
        if len(train_id) != 10 or uid not in self.store.by_uid:
            return
        try:
            departs = dt.datetime.fromtimestamp(int(body["origin_dep_timestamp"]) / 1000, tz=LONDON)
        except (KeyError, TypeError, ValueError):
            return
        self._activations[train_id] = (uid, departs.date(), now)

    def _movement(self, body: dict[str, Any], now: float) -> None:
        train_id = body.get("train_id") or ""
        if len(train_id) != 10 or body.get("loc_stanox") not in self.area_stanox:
            return
        status = body.get("variation_status")
        if status == "OFF ROUTE":
            return
        try:
            minutes = int(body.get("timetable_variation") or 0)
        except (TypeError, ValueError):
            return
        # Characters 3 to 6 of a TRUST train id are the headcode.
        self._delays[train_id[2:6]] = (-minutes if status == "EARLY" else minutes, train_id, now)

    def prune(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            self._activations = {k: v for k, v in self._activations.items() if now - v[2] < ACTIVATION_MAX_AGE_SECONDS}
            self._delays = {k: v for k, v in self._delays.items() if now - v[2] < DELAY_MAX_AGE_SECONDS}

    def describe(self, headcode: str, now: Optional[dt.datetime] = None) -> Optional[dict[str, Any]]:
        """What we know about the train showing this headcode, for the UI."""
        now = now or dt.datetime.now(tz=LONDON)
        with self._lock:
            match, delay = self._current(headcode, now)
            if match is None and delay is None:
                return None

            info: dict[str, Any] = {}
            if match:
                schedule, run_date = match
                info["from"] = schedule.origin
                info["to"] = schedule.destination
                if schedule.atoc in OPERATORS:
                    info["operator"] = OPERATORS[schedule.atoc]
                due = schedule.at(run_date, schedule.home_minutes)
                if due:
                    info["due"] = due.strftime("%H:%M")
                    if delay:
                        info["expected"] = (due + dt.timedelta(minutes=delay[0])).strftime("%H:%M")
            if delay:
                info["late"] = delay[0]
            return info

    def next_home(self, now: Optional[dt.datetime] = None) -> Optional[dict[str, Any]]:
        """The next train booked past Desborough, for when none is about."""
        with self._lock:
            store = self.store  # replaced whole, never changed, so safe to read outside the lock
        found = store.next_home(now or dt.datetime.now(tz=LONDON))
        if found is None:
            return None
        schedule, due = found
        return {"headcode": schedule.headcode, "from": schedule.origin, "to": schedule.destination,
                "due": due.isoformat(timespec="minutes"),
                "at": {place: clock(minutes) for place, minutes in schedule.place_minutes.items()}}

    def stops(self, headcode: str, now: Optional[dt.datetime] = None) -> list[dict[str, Any]]:
        """Where the train showing this headcode calls, in order.

        Each is {name, time, where}, `where` as in Schedule.stops: it says
        which side of our area a stop is, or which station on the map it is,
        so the caller can tell which the train has passed.
        """
        now = now or dt.datetime.now(tz=LONDON)
        with self._lock:
            match, _ = self._current(headcode, now)
        if match is None:
            return []
        return [{"name": name, "time": clock(minutes), "where": where} for name, minutes, where in match[0].stops]

    def times(self, headcode: str, now: Optional[dt.datetime] = None) -> dict[str, str]:
        """The booked time at each station on the map for the train showing this headcode."""
        now = now or dt.datetime.now(tz=LONDON)
        with self._lock:
            match, _ = self._current(headcode, now)
        return {place: clock(minutes) for place, minutes in match[0].place_minutes.items()} if match else {}

    def _current(self, headcode: str, now: dt.datetime) -> tuple[Optional[tuple[Schedule, dt.date]], Optional[tuple[int, str, float]]]:
        """The schedule and the latest lateness report for a headcode. Call with the lock held."""
        delay = self._delays.get(headcode)
        if delay and now.timestamp() - delay[2] > DELAY_MAX_AGE_SECONDS:
            delay = None
        return self._match(headcode, now, delay[1] if delay else None), delay

    def _match(self, headcode: str, now: dt.datetime, moving_id: Optional[str]) -> Optional[tuple[Schedule, dt.date]]:
        # An activation names the exact schedule; prefer the train we have
        # actually seen moving here, then any activated train with this headcode.
        ids = [moving_id] if moving_id in self._activations else []
        ids += [tid for tid in self._activations if tid[2:6] == headcode and tid not in ids]
        best = None
        for train_id in ids:
            uid, run_date, _ = self._activations[train_id]
            schedule = self.store.running(uid, run_date)
            if schedule is None:
                continue
            if train_id == moving_id:
                return schedule, run_date
            gap = abs(schedule.at(run_date, schedule.area_minutes) - now)
            if gap <= MATCH_WINDOW and (best is None or gap < best[0]):
                best = (gap, schedule, run_date)
        if best:
            return best[1], best[2]
        return self.store.find(headcode, now)


# --- Downloading the daily schedule files -----------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def open_schedule_file(file_type: str, username: str, password: str, timeout: int = 60) -> Any:
    """Open one SCHEDULE file as a stream of JSON lines.

    Network Rail checks the login, then redirects to a short-lived storage
    URL. The login must not be sent on to that second address, so the
    redirect is followed by hand.
    """
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    request = urllib.request.Request(SCHEDULE_URL.format(type=file_type), headers={"Authorization": f"Basic {token}"})
    try:
        response = urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)
    except urllib.error.HTTPError as err:
        location = err.headers.get("Location") if err.code in (301, 302, 303, 307) else None
        if not location:
            raise
        response = urllib.request.urlopen(location, timeout=timeout)
    return gzip.GzipFile(fileobj=response)


def load_store(file_types: Iterable[str], username: str, password: str) -> ScheduleStore:
    store = ScheduleStore()
    for file_type in file_types:
        started = time.time()
        with open_schedule_file(file_type, username, password) as lines:
            kept = store.load(lines)
        logging.info("schedule_loaded file=%s kept=%s seconds=%.0f", file_type, kept, time.time() - started)
    return store


def keep_schedules_fresh(info: TrainInfo, file_types: list[str], username: str, password: str,
                         retry_seconds: int = 30 * 60) -> None:
    """Thread body: load the schedule files now, then again each morning.

    The files are published around 06:00, so a fresh copy is taken once the
    clock passes 06:30 on a day we haven't loaded yet.
    """
    loaded_for: Optional[dt.date] = None
    while True:
        now = dt.datetime.now(tz=LONDON)
        # Before 06:30 the newest file is still yesterday's.
        wanted = now.date() if (now.hour, now.minute) >= (6, 30) else now.date() - dt.timedelta(days=1)
        if loaded_for is None or wanted > loaded_for:
            try:
                info.replace_store(load_store(file_types, username, password))
                loaded_for = wanted
            except Exception as exc:  # network, login, bad file: try again later
                logging.error("schedule_load_failed error=%s", exc)
                time.sleep(retry_seconds)
                continue
        info.prune()
        time.sleep(10 * 60)
