#!/usr/bin/env python3
"""How busy the line past Desborough is, from the database passing_log.py writes.

    python3 busy_report.py                       # data/passings.db
    python3 busy_report.py path/to/passings.db   # a copy from the server
    python3 busy_report.py --freight             # freight only (or --passenger)

Prints the average number of trains per day for each weekday, and for each
hour of each weekday. Averages are over the days that have any rows, so a
day the logger was down does not drag the numbers down.
"""
from __future__ import annotations

import argparse
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
FREIGHT = {"freight", "light engine"}
PASSENGER = {"express passenger", "stopping passenger", "passenger"}


def read_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    # Read-only, so running the report never writes to the server's disk.
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute("SELECT date, weekday, hour, kind FROM passings")]
    finally:
        db.close()


def summarise(rows: list[dict[str, Any]]) -> tuple[dict[str, int], dict[str, float], dict[tuple[str, int], float]]:
    """(days seen per weekday, trains a day per weekday, trains per (weekday, hour) a day)."""
    days: dict[str, set[str]] = defaultdict(set)
    per_day: dict[str, int] = defaultdict(int)
    per_hour: dict[tuple[str, int], int] = defaultdict(int)
    for row in rows:
        days[row["weekday"]].add(row["date"])
        per_day[row["weekday"]] += 1
        per_hour[(row["weekday"], int(row["hour"]))] += 1
    seen = {d: len(days[d]) for d in WEEKDAYS}
    daily = {d: per_day[d] / seen[d] for d in WEEKDAYS if seen[d]}
    hourly = {k: n / seen[k[0]] for k, n in per_hour.items()}
    return seen, daily, hourly


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("db", nargs="?", default="data/passings.db")
    kind = parser.add_mutually_exclusive_group()
    kind.add_argument("--freight", action="store_true")
    kind.add_argument("--passenger", action="store_true")
    args = parser.parse_args()

    rows = read_rows(Path(args.db))
    if args.freight:
        rows = [r for r in rows if r["kind"] in FREIGHT]
    elif args.passenger:
        rows = [r for r in rows if r["kind"] in PASSENGER]
    if not rows:
        print(f"No passings in {args.db} yet (rows are saved every 30 minutes).")
        return

    seen, daily, hourly = summarise(rows)
    print(f"{len(rows)} trains past Desborough, {min(r['date'] for r in rows)} to {max(r['date'] for r in rows)}\n")

    print("Trains a day")
    for day in WEEKDAYS:
        if seen[day]:
            print(f"  {day}  {daily[day]:5.0f}  {'#' * round(daily[day] / 4)}  ({seen[day]} days)")

    busiest = max(hourly.values())
    print("\nTrains an hour (hour starting; darker is busier)")
    print("       " + "".join(f"{h:>3}" for h in range(24)))
    shades = " .:-=+*#"
    for day in WEEKDAYS:
        if not seen[day]:
            continue
        cells = "".join(f"{shades[min(len(shades) - 1, round(hourly.get((day, h), 0) / busiest * (len(shades) - 1)))]:>3}"
                        for h in range(24))
        print(f"  {day}  {cells}")
    top = sorted(hourly.items(), key=lambda kv: -kv[1])[:5]
    print("\nBusiest hours: " + ", ".join(f"{d} {h:02}:00 ({n:.1f})" for (d, h), n in top))


if __name__ == "__main__":
    main()
