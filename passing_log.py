"""A row for every train at each named place on the map, for working out busy times.

A train is counted at a place when it steps into the segment that holds that
place on its line: Wellingborough and Kettering on all four lines, Desborough
and Market Harborough on the fast pair, Corby on the slow pair.

It also records each minute the TD feed was sending (the coverage table), so
an outage reads as missing data rather than as a quiet spell.

Rows are held in memory and saved to a SQLite file (data/passings.db) in one
transaction every FLUSH_SECONDS, and when the backend stops. That keeps writes
to the server's SSD to a few dozen a day. A crash loses at most the rows not
yet saved. busy.py summarises the file.
"""
from __future__ import annotations

import datetime as dt
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

from train_info import LONDON

# The berth each line passes each place in. Keep in step with `places` in
# web/assets/src/js/main.js (a test checks they match).
PLACES = {
    "line_1": {"Wellingborough": "0027", "Kettering": "0053", "Desborough": "0195", "Market Harborough": "0209"},
    "line_2": {"Wellingborough": "0028", "Kettering": "0054", "Desborough": "0194", "Market Harborough": "0214"},
    "line_3": {"Wellingborough": "6063", "Kettering": "0057", "Corby": "3975"},
    "line_4": {"Wellingborough": "6066", "Kettering": "0059", "Corby": "3962"},
}
# Down runs away from London, up towards it.
DIRECTIONS = {"line_1": "down", "line_2": "up", "line_3": "down", "line_4": "up"}
# South to north, for menus.
PLACE_ORDER = ["Wellingborough", "Kettering", "Desborough", "Market Harborough", "Corby"]
# train_info's booked time is for Desborough, so it is only saved there.
HOME = "Desborough"

DB_NAME = "passings.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS passings (
    ts          INTEGER NOT NULL,  -- seconds since 1970, UTC
    time        TEXT    NOT NULL,  -- local (UK) time, ISO 8601 with offset
    date        TEXT    NOT NULL,  -- local date, YYYY-MM-DD
    weekday     TEXT    NOT NULL,  -- Mon ... Sun
    hour        INTEGER NOT NULL,  -- local hour, 0-23
    headcode    TEXT    NOT NULL,
    kind        TEXT    NOT NULL,  -- express passenger, freight, ...
    direction   TEXT    NOT NULL,  -- down (away from London) or up
    operator    TEXT,
    origin      TEXT,
    destination TEXT,
    due         TEXT,              -- booked time past Desborough, HH:MM
    late        INTEGER,           -- minutes late at the last report, negative if early
    place       TEXT    NOT NULL DEFAULT 'Desborough',
    line        TEXT               -- line_1 ... line_4 (segments.json)
);
CREATE INDEX IF NOT EXISTS passings_ts ON passings (ts);
CREATE TABLE IF NOT EXISTS coverage (
    minute INTEGER PRIMARY KEY     -- minutes since 1970, UTC, when TD frames arrived
);
"""

COLUMNS = ["ts", "time", "date", "weekday", "hour", "headcode", "kind", "direction",
           "operator", "origin", "destination", "due", "late", "place", "line"]

# The first character of a headcode says what sort of train it is.
KINDS = {
    "0": "light engine",
    "1": "express passenger",
    "2": "stopping passenger",
    "3": "special",
    "4": "freight",
    "5": "empty coaches",
    "6": "freight",
    "7": "freight",
    "8": "freight",
    "9": "passenger",
}

# A train stepping between berths inside a place's segment, bouncing out and
# back, or crossing from fast to slow line there, is still one visit.
REPEAT_SECONDS = 15 * 60
FLUSH_SECONDS = 30 * 60
# If saving keeps failing (missing mount, full disk), stop holding rows
# beyond this many, about two weeks' worth, rather than grow without limit.
MAX_PENDING = 20000


def place_segments(segments: dict[str, Any]) -> dict[str, tuple[str, str, str]]:
    """SEGxx -> (place, line, direction), for the segments that hold a place."""
    found = {}
    for seg_id, seg in segments.items():
        line = seg["name"]
        for place, berth in PLACES.get(line, {}).items():
            if berth in seg["signals"]:
                found[seg_id] = (place, line, DIRECTIONS[line])
    return found


def connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    # Files from before every place was logged hold only Desborough, on the
    # fast lines: line_1 down, line_2 up.
    have = {row[1] for row in db.execute("PRAGMA table_info(passings)")}
    if "place" not in have:
        with db:
            db.execute("ALTER TABLE passings ADD COLUMN place TEXT NOT NULL DEFAULT 'Desborough'")
            db.execute("ALTER TABLE passings ADD COLUMN line TEXT")
            db.execute("UPDATE passings SET line = CASE direction WHEN 'down' THEN 'line_1' ELSE 'line_2' END")
    db.execute("CREATE INDEX IF NOT EXISTS passings_place_ts ON passings (place, ts)")
    return db


class PassingLog:
    def __init__(self, data_dir: Path, segments: dict[str, Any], flush_seconds: float = FLUSH_SECONDS):
        self.path = Path(data_dir) / DB_NAME
        self.watched = place_segments(segments)
        self.flush_seconds = flush_seconds
        self._last: dict[tuple[str, str, str], float] = {}
        self._pending: list[tuple[Any, ...]] = []
        self._minutes: set[int] = set()
        self._last_minute = -1
        self._lock = threading.Lock()  # entered() runs on the STOMP thread, flush() on the main one
        self._next_flush = time.monotonic() + flush_seconds

    def entered(self, headcode: str, seg_id: str, info: Optional[dict[str, Any]] = None,
                when: Optional[float] = None) -> bool:
        """Call when a train steps into a new segment. True if a passing was recorded."""
        watched = self.watched.get(seg_id)
        if watched is None:
            return False
        place, line, direction = watched
        when = time.time() if when is None else when
        key = (headcode, place, direction)
        info = info or {}
        local = dt.datetime.fromtimestamp(when, tz=LONDON)
        row = (
            int(when), local.isoformat(timespec="seconds"), local.date().isoformat(), local.strftime("%a"),
            local.hour, headcode, KINDS.get(headcode[:1], "other"), direction,
            info.get("operator"), info.get("from"), info.get("to"),
            info.get("due") if place == HOME else None, info.get("late"), place, line,
        )
        with self._lock:
            if when - self._last.get(key, float("-inf")) < REPEAT_SECONDS:
                return False
            self._last = {k: t for k, t in self._last.items() if when - t < REPEAT_SECONDS}
            self._last[key] = when
            self._pending.append(row)
            if len(self._pending) > MAX_PENDING:
                del self._pending[0]
        return True

    def alive(self, when: Optional[float] = None) -> None:
        """Call for every TD frame: marks this minute as covered."""
        minute = int((time.time() if when is None else when) // 60)
        if minute == self._last_minute:  # called many times a second; skip the lock
            return
        self._last_minute = minute
        with self._lock:
            self._minutes.add(minute)

    def flush_if_due(self) -> None:
        if time.monotonic() >= self._next_flush:
            self.flush()

    def flush(self) -> int:
        """Save the rows held in memory. Returns how many were saved."""
        self._next_flush = time.monotonic() + self.flush_seconds
        with self._lock:
            rows, self._pending = self._pending, []
            minutes, self._minutes = self._minutes, set()
        if not rows and not minutes:
            return 0
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = connect(self.path)
            try:
                with db:  # one transaction
                    db.executemany(f"INSERT INTO passings ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})", rows)
                    db.executemany("INSERT OR IGNORE INTO coverage (minute) VALUES (?)", [(m,) for m in sorted(minutes)])
            finally:
                db.close()
        except (OSError, sqlite3.Error) as exc:  # keep the map running; try again next time
            logging.error("passing_log_failed rows=%s error=%s", len(rows), exc)
            with self._lock:
                self._pending = (rows + self._pending)[-MAX_PENDING:]
                self._minutes |= minutes
            return 0
        logging.info("passing_log_saved rows=%s minutes=%s", len(rows), len(minutes))
        return len(rows)
