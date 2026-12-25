#!/usr/bin/env python3
"""How busy each place on the map is, from the database passing_log.py writes.

    python3 busy.py                       # Desborough, from data/passings.db
    python3 busy.py --place Kettering     # another place
    python3 busy.py path/to/passings.db   # a copy from the server
    python3 busy.py --freight             # freight only (or --passenger)

Only hours the TD feed was up for (nearly) all of, with our own TD areas
heard from in every 10 minutes, count, so an outage reads as missing data,
not a quiet spell. Each weekday-and-hour figure is the
average over the hours of that kind we have. The web page's /api/busy serves
the same summary.
"""
from __future__ import annotations

import argparse
import datetime as dt
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

from passing_log import AREA_BLOCK_SECONDS, HOME, KINDS, PLACE_ORDER
from train_info import LONDON

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
# An hour counts if the feed was up for at least this many of its minutes:
# a reconnect of a minute or two still counts, a real outage doesn't.
COVERED_MINUTES = 57
# A day on the calendar counts as complete with this many covered hours (a
# clock-change day has 23 or 25). Below it, the day's total is only partial.
COMPLETE_DAY_HOURS = 22

GROUPS = {
    "all": sorted(set(KINDS.values()) | {"other"}),
    "passenger": ["express passenger", "stopping passenger", "passenger"],
    "freight": ["freight", "light engine"],
}


def _open(path: Path) -> sqlite3.Connection:
    # Read-only: the web container mounts the data folder read-only, and
    # reading never adds writes to the server's SSD.
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)


def _our_areas_sent(db: sqlite3.Connection, covered: set[int]) -> set[int]:
    """Drop hours when the feed ran but our TD areas went quiet in any 10-minute block.

    Hours from before area_coverage was recorded keep the feed-only check.
    """
    try:
        blocks = {b for (b,) in db.execute("SELECT block FROM area_coverage")}
    except sqlite3.OperationalError:  # a file from before it was added
        return covered
    if not blocks:
        return covered
    per_hour = 3600 // AREA_BLOCK_SECONDS
    since = -(-min(blocks) // per_hour)  # the first hour recorded from its start
    return {h for h in covered
            if h < since or all(h * per_hour + i in blocks for i in range(per_hour))}


def read_hours(path: Path, kinds: list[str], place: str = HOME) -> tuple[set[int], dict[int, int]]:
    """(UTC hours since 1970 the feed covered, trains of these kinds at this place in each UTC hour)."""
    if not path.exists():
        return set(), {}
    db = _open(path)
    try:
        try:
            covered = {h for (h,) in db.execute(
                "SELECT minute / 60 FROM coverage GROUP BY minute / 60 HAVING COUNT(*) >= ?", (COVERED_MINUTES,))}
        except sqlite3.OperationalError:  # no coverage table yet
            return set(), {}
        covered = _our_areas_sent(db, covered)
        marks = ",".join("?" * len(kinds))
        if "place" in {row[1] for row in db.execute("PRAGMA table_info(passings)")}:
            where, args = f"kind IN ({marks}) AND place = ?", [*kinds, place]
        elif place == HOME:  # a file from before every place was logged
            where, args = f"kind IN ({marks})", kinds
        else:
            return covered, {}
        trains = dict(db.execute(f"SELECT ts / 3600, COUNT(*) FROM passings WHERE {where} GROUP BY ts / 3600", args))
    finally:
        db.close()
    return covered, trains


def summarise(covered: set[int], trains: dict[int, int]) -> dict[str, Any]:
    """The summary the report and the web page show."""
    hours: dict[tuple[int, int], int] = defaultdict(int)  # (weekday, hour) -> hours seen
    counts: dict[tuple[int, int], int] = defaultdict(int)  # (weekday, hour) -> trains
    date_hours: dict[dt.date, int] = defaultdict(int)  # local date -> hours covered
    date_trains: dict[dt.date, int] = defaultdict(int)  # local date -> trains in those hours
    for utc_hour in covered:
        # UK time is UTC or UTC+1, so a UTC hour is exactly one local hour.
        local = dt.datetime.fromtimestamp(utc_hour * 3600, tz=LONDON)
        key = (local.weekday(), local.hour)
        hours[key] += 1
        counts[key] += trains.get(utc_hour, 0)
        date_hours[local.date()] += 1
        date_trains[local.date()] += trains.get(utc_hour, 0)

    def avg(day: int, hour: int) -> Optional[float]:
        seen = hours.get((day, hour))
        return round(counts[(day, hour)] / seen, 2) if seen else None

    cells = [[{"avg": avg(d, h), "hours": hours.get((d, h), 0)} for h in range(24)] for d in range(7)]
    days = []
    for d, name in enumerate(WEEKDAYS):
        known = [c["avg"] for c in cells[d] if c["avg"] is not None]
        days.append({
            "weekday": name,
            "avg": round(sum(known), 1) if known else None,
            "complete": len(known) == 24,  # otherwise only part of the day is known
        })
    ranked = sorted(((c["avg"], d, h) for d, row in enumerate(cells) for h, c in enumerate(row) if c["avg"]), reverse=True)
    dates = sorted(date_hours)
    # One entry per day with any data, for the calendar through the year.
    calendar = [{"date": d.isoformat(), "trains": date_trains[d], "hours": date_hours[d],
                 "complete": date_hours[d] >= COMPLETE_DAY_HOURS} for d in dates]
    return {
        "hours_covered": len(covered),
        "trains": sum(trains.get(h, 0) for h in covered),
        "first": dates[0].isoformat() if dates else None,
        "last": dates[-1].isoformat() if dates else None,
        "weekdays": WEEKDAYS,
        "cells": cells,
        "days": days,
        "busiest": [{"weekday": WEEKDAYS[d], "hour": h, "avg": a} for a, d, h in ranked[:5]],
        "calendar": calendar,
    }


def load(path: Path, group: str = "all", place: str = HOME) -> dict[str, Any]:
    covered, trains = read_hours(path, GROUPS[group], place)
    return dict(summarise(covered, trains), group=group, place=place, places=PLACE_ORDER)


def recent(path: Path, place: str = HOME, limit: int = 20) -> list[dict[str, Any]]:
    """The last trains recorded at a place, newest first. A train is saved up to 5 minutes after it passes."""
    if not path.exists():
        return []
    db = _open(path)
    try:
        rows = db.execute("SELECT time, headcode, direction, origin, destination, late FROM passings"
                          " WHERE place = ? ORDER BY ts DESC LIMIT ?", (place, limit)).fetchall()
    except sqlite3.OperationalError:  # nothing saved yet, or a file from before every place was logged
        return []
    finally:
        db.close()
    return [dict(zip(("time", "headcode", "direction", "from", "to", "late"), row)) for row in rows]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("db", nargs="?", default="data/passings.db")
    parser.add_argument("--place", choices=PLACE_ORDER, default=HOME)
    kind = parser.add_mutually_exclusive_group()
    kind.add_argument("--freight", action="store_const", dest="group", const="freight", default="all")
    kind.add_argument("--passenger", action="store_const", dest="group", const="passenger")
    args = parser.parse_args()

    s = load(Path(args.db), args.group, args.place)
    if not s["hours_covered"]:
        print(f"No complete hours in {args.db} yet (rows are saved every 2 minutes).")
        return
    print(f"{s['trains']} trains at {s['place']} in {s['hours_covered']} hours of data, {s['first']} to {s['last']}\n")

    print("Trains a day")
    for day in s["days"]:
        if day["avg"] is not None:
            note = "" if day["complete"] else "  (part of the day only)"
            print(f"  {day['weekday']}  {day['avg']:5.0f}  {'#' * round(day['avg'] / 4)}{note}")

    busiest = max(c["avg"] or 0 for row in s["cells"] for c in row) or 1
    print("\nTrains an hour (hour starting; darker is busier, blank is no data)")
    print("       " + "".join(f"{h:>3}" for h in range(24)))
    shades = ".:-=+*#"
    for name, row in zip(WEEKDAYS, s["cells"]):
        cells = "".join(f"{'' if c['avg'] is None else shades[min(len(shades) - 1, int(c['avg'] / busiest * len(shades)))]:>3}"
                        for c in row)
        print(f"  {name}  {cells}")
    print("\nBusiest hours: " + ", ".join(f"{b['weekday']} {b['hour']:02}:00 ({b['avg']:.1f})" for b in s["busiest"]))


if __name__ == "__main__":
    main()
