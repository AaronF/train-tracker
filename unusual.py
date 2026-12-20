#!/usr/bin/env python3
"""A log of the unusual trains through the map, from the database passing_log.py writes.

    python3 unusual.py                       # the last 30 days, from data/passings.db
    python3 unusual.py --days 90             # further back
    python3 unusual.py path/to/passings.db   # a copy from the server

The passings table has a row per train per place. Rows of one headcode close
together in time are one run of that train, and a run is unusual for one of
these reasons (REASONS):

- one-off: the headcode's second character is Z, which marks a special or a
  train planned at short notice (railtours, stock moves, diverted freight).
- test: Q on a passenger-class headcode (1Q, 2Q, 3Q), as on Network Rail's
  test and measurement trains.
- light engine: a locomotive running on its own (class 0).
- not in the timetable: no schedule matched a train that isn't freight.
  Diversions from other operators show up this way, as train_info.py only
  loads East Midlands Railway and freight. Freight is left out: plenty of
  ordinary freight goes unmatched, and its headcodes change too often to
  learn as regulars. Only counted at two places or more, so a mistyped
  headcode that never moved is left out.
- new route: a passenger train between two places no passenger train has run
  between on any other day in the previous 4 weeks. Only judged once the log
  has 2 weeks of history before the train, and not for test trains, whose
  routes are always new.

A train that keeps coming back stops being news: one whose route, or whose
headcode, ran on ROUTINE_DAYS other days in the previous 4 weeks is left out,
whatever its reason. The headcode catches an engineers' train that runs every
night to a different worksite. The web page's /api/unusual serves
the same log.
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import sqlite3
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

from busy import _open

REASONS = {
    "one-off": "One-off",
    "test": "Test train",
    "light engine": "Light engine",
    "unscheduled": "Not in the timetable",
    "new route": "New route",
}

# Rows of one headcode further apart than this are different runs: headcodes
# are reused through the day.
RUN_GAP_SECONDS = 2 * 60 * 60
# How far back a train is looked for, to tell a regular from a one-off.
LOOKBACK_DAYS = 28
# A train seen on this many other days in the lookback is a regular.
ROUTINE_DAYS = 4
# "New route" needs this much history before the train to mean anything.
WARM_UP_DAYS = 14
PASSENGER_CLASSES = "129"
FREIGHT_CLASSES = "4678"  # 5 is empty coaches, not freight
HEADCODE = re.compile(r"^[0-9][A-Z][0-9]{2}$")  # leaves out "****" and other berth fill-ins


def read_runs(path: Path) -> list[dict[str, Any]]:
    """Every run of every train in the file, oldest first."""
    if not path.exists():
        return []
    db = _open(path)
    try:
        if "place" not in {row[1] for row in db.execute("PRAGMA table_info(passings)")}:
            return []  # a file from before every place was logged
        rows = db.execute(
            "SELECT ts, time, date, headcode, kind, direction, operator, origin, destination, late, place"
            " FROM passings ORDER BY ts").fetchall()
    finally:
        db.close()

    runs: list[dict[str, Any]] = []
    open_runs: dict[str, dict[str, Any]] = {}
    for ts, time, date, headcode, kind, direction, operator, origin, destination, late, place in rows:
        if not HEADCODE.match(headcode):
            continue
        run = open_runs.get(headcode)
        if run is None or ts - run["last_ts"] > RUN_GAP_SECONDS:
            run = {"ts": ts, "time": time, "date": date, "headcode": headcode, "kind": kind,
                   "direction": direction, "operator": None, "origin": None, "destination": None,
                   "late": None, "places": [], "last_ts": ts}
            open_runs[headcode] = run
            runs.append(run)
        run["last_ts"] = ts
        # The schedule can be matched partway along, so take what any row knows.
        run["operator"] = run["operator"] or operator
        run["origin"] = run["origin"] or origin
        run["destination"] = run["destination"] or destination
        if late is not None:
            run["late"] = late
        if place not in run["places"]:
            run["places"].append(place)
    return runs


def _key(run: dict[str, Any]) -> tuple[str, ...]:
    """What makes two runs the same train: its route, or its headcode when no timetable matched.

    The route, not the headcode, because headcodes change with each timetable.
    """
    if run["origin"]:
        return run["headcode"][0], run["origin"], run["destination"] or ""
    return ("headcode", run["headcode"])


def _route(run: dict[str, Any]) -> Optional[tuple[str, str]]:
    if run["headcode"][0] in PASSENGER_CLASSES and run["origin"] and run["destination"]:
        return run["origin"], run["destination"]
    return None


def _other_days(dates: list[dt.date], day: dt.date) -> int:
    """How many of these sorted dates fall in the lookback before `day`."""
    return bisect_left(dates, day) - bisect_left(dates, day - dt.timedelta(days=LOOKBACK_DAYS))


def reasons(run: dict[str, Any]) -> list[str]:
    """Why this run might be unusual, before asking whether it is a regular."""
    headcode = run["headcode"]
    found = []
    if headcode[1] == "Z":
        found.append("one-off")
    if headcode[1] == "Q" and headcode[0] in "123":
        found.append("test")
    if headcode[0] == "0":
        found.append("light engine")
    if not run["origin"] and len(run["places"]) >= 2 and headcode[0] not in FREIGHT_CLASSES:
        found.append("unscheduled")
    return found


def find_unusual(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The unusual runs among these, oldest first, each with its reasons."""
    if not runs:
        return []
    days: dict[tuple[str, ...], set[dt.date]] = defaultdict(set)
    headcode_days: dict[str, set[dt.date]] = defaultdict(set)
    route_days: dict[tuple[str, str], set[dt.date]] = defaultdict(set)
    for run in runs:
        day = dt.date.fromisoformat(run["date"])
        days[_key(run)].add(day)
        headcode_days[run["headcode"]].add(day)
        if route := _route(run):
            route_days[route].add(day)
    seen = {k: sorted(v) for k, v in days.items()}
    headcode_seen = {k: sorted(v) for k, v in headcode_days.items()}
    route_seen = {k: sorted(v) for k, v in route_days.items()}
    first = dt.date.fromisoformat(runs[0]["date"])

    found = []
    for run in runs:
        day = dt.date.fromisoformat(run["date"])
        why = reasons(run)
        route = _route(run)
        if (route and "test" not in why and (day - first).days >= WARM_UP_DAYS
                and _other_days(route_seen[route], day) == 0):
            why.append("new route")
        if not why:
            continue
        if max(_other_days(seen[_key(run)], day), _other_days(headcode_seen[run["headcode"]], day)) >= ROUTINE_DAYS:
            continue
        found.append(dict(
            {k: v for k, v in run.items() if k != "last_ts"},
            reasons=why,
            labels=[REASONS[r] for r in why],
        ))
    return found


def load(path: Path, days: int = 30) -> dict[str, Any]:
    """The log the web page shows: unusual runs from the last `days` days, newest first."""
    runs = read_runs(path)
    found = find_unusual(runs)
    if runs:
        since = (dt.date.fromisoformat(runs[-1]["date"]) - dt.timedelta(days=days - 1)).isoformat()
        found = [r for r in found if r["date"] >= since]
    return {
        "days": days,
        "first": runs[0]["date"] if runs else None,
        "last": runs[-1]["date"] if runs else None,
        "reasons": REASONS,
        "trains": found[::-1],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("db", nargs="?", default="data/passings.db")
    parser.add_argument("--days", type=int, default=30)
    args = parser.parse_args()

    log = load(Path(args.db), args.days)
    if not log["trains"]:
        print(f"No unusual trains in the last {args.days} days of {args.db}.")
        return
    date = None
    for train in log["trains"]:
        if train["date"] != date:
            date = train["date"]
            print(f"\n{dt.date.fromisoformat(date):%a %d %b %Y}")
        route = f"{train['origin']} to {train['destination']}" if train["origin"] else "no timetable"
        print(f"  {train['time'][11:16]}  {train['headcode']}  {train['kind']:<18} {route}"
              f"  [{', '.join(train['labels'])}]  {', '.join(train['places'])}")


if __name__ == "__main__":
    main()
