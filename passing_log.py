"""A row for every train at each named place on the map, for working out busy times.

A train is counted at a place when it steps into the segment that holds that
place on its line: Wellingborough and Kettering on all four lines, Desborough
and Market Harborough on the fast pair, Corby on the slow pair.

It also records each minute the TD feed was sending (the coverage table), and
each 10-minute block our own TD areas sent anything, heartbeats included
(area_coverage), so an outage of the whole feed or of just our areas reads as
missing data rather than as a quiet spell.

Rows are held in memory and saved to a SQLite file (data/passings.db) in one
transaction every FLUSH_SECONDS (2 minutes), and when the backend stops: one
small write instead of one per train, about 720 a day, tens of GB a year at
most on the server's SSD. A crash or power cut loses at most the rows not yet
saved. busy.py summarises the file.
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
# web/assets/src/js/lib/tracker.js (a test checks they match).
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
CREATE TABLE IF NOT EXISTS area_coverage (
    block INTEGER PRIMARY KEY      -- 10-minute blocks since 1970, UTC, when KG or WG sent anything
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
FLUSH_SECONDS = 2 * 60
# A headcode that appears by renaming the train in a platform and is renamed
# again without moving never ran anywhere (1Y03 -> 1H03 -> 1H10 at Kettering,
# 1H03 probably mistyped, renamed again after 95 seconds). Its row is held
# this long so a second rename can drop it; one that outlives this is saved.
HOLD_SECONDS = 3 * 60
# Our TD areas' heartbeats come every minute or two (measured 13 Dec 2026:
# WG 58-100 s apart, KG similar), too irregular to expect one every minute,
# but a 10-minute block without one means their data stopped.
AREA_BLOCK_SECONDS = 10 * 60
# If saving keeps failing (missing mount, full disk), stop holding rows
# beyond this many, about two weeks' worth, rather than grow without limit.
MAX_PENDING = 20000


def booked_direction(at: dict[str, str]) -> Optional[str]:
    """Which way a train is going by its timetable, from its times (HH:MM) at our places."""
    places = [p for p in PLACE_ORDER if at.get(p)]
    if len(places) < 2:
        return None
    south, north = (int(at[p][:2]) * 60 + int(at[p][3:]) for p in (places[0], places[-1]))
    return "down" if (north - south) % (24 * 60) < 12 * 60 else "up"  # it may run past midnight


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
        # headcode -> (row, segment, when) for rows that began with a rename in place
        self._interim: dict[str, tuple[tuple[Any, ...], str, float]] = {}
        self._pending: list[tuple[Any, ...]] = []
        self._minutes: set[int] = set()
        self._last_minute = -1
        self._blocks: set[int] = set()
        self._last_block = -1
        self._lock = threading.Lock()  # entered() runs on the STOMP thread, flush() on the main one
        self._next_flush = time.monotonic() + flush_seconds

    def entered(self, headcode: str, seg_id: str, info: Optional[dict[str, Any]] = None,
                when: Optional[float] = None, renamed_in: bool = False) -> bool:
        """Call when a train steps into a new segment. True if a passing was recorded.

        renamed_in: the train got here by a headcode change in place, so the
        row may yet be dropped by renamed_in_place().
        """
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
            if renamed_in:
                self._interim[headcode] = (row, seg_id, when)
        return True

    def renamed_in_place(self, seg_id: str, old_headcodes: list[str]) -> None:
        """Call when trains in a segment are renamed without moving. Any of them
        that itself only arrived by a rename there never ran: drop its row."""
        with self._lock:
            for headcode in old_headcodes:
                interim = self._interim.get(headcode)
                if interim is None or interim[1] != seg_id:
                    continue
                del self._interim[headcode]
                if any(row is interim[0] for row in self._pending):
                    self._pending = [row for row in self._pending if row is not interim[0]]
                    logging.info("passing_dropped headcode=%s place=%s reason=renamed_in_place",
                                 headcode, self.watched[seg_id][0])

    def alive(self, when: Optional[float] = None, ours: bool = False) -> None:
        """Call for every TD frame: marks this minute as covered.

        ours: the frame carried a message from our own TD areas, which marks
        its 10-minute block in area_coverage too. Each area sends a heartbeat
        every minute or two even with no trains about, so a block with
        nothing means our areas' data stopped while the rest of the feed ran.
        """
        t = time.time() if when is None else when
        minute = int(t // 60)
        block = int(t // AREA_BLOCK_SECONDS) if ours else self._last_block
        if minute == self._last_minute and block == self._last_block:  # called many times a second; skip the lock
            return
        with self._lock:
            if minute != self._last_minute:
                self._minutes.add(minute)
                self._last_minute = minute
            if block != self._last_block:
                self._blocks.add(block)
                self._last_block = block

    def flush_if_due(self) -> None:
        if time.monotonic() >= self._next_flush:
            self.flush()

    def flush(self, final: bool = False, now: Optional[float] = None) -> int:
        """Save the rows held in memory. Returns how many were saved.

        Rows from a rename in place younger than HOLD_SECONDS wait for the
        next flush, unless this is the final one.
        """
        self._next_flush = time.monotonic() + self.flush_seconds
        now = time.time() if now is None else now
        with self._lock:
            if final:
                self._interim = {}
            else:
                self._interim = {h: v for h, v in self._interim.items() if now - v[2] < HOLD_SECONDS}
            held = [v[0] for v in self._interim.values()]
            rows = [row for row in self._pending if not any(row is h for h in held)]
            self._pending = [row for row in self._pending if any(row is h for h in held)]
            minutes, self._minutes = self._minutes, set()
            blocks, self._blocks = self._blocks, set()
        if not rows and not minutes and not blocks:
            return 0
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = connect(self.path)
            try:
                with db:  # one transaction
                    db.executemany(f"INSERT INTO passings ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})", rows)
                    db.executemany("INSERT OR IGNORE INTO coverage (minute) VALUES (?)", [(m,) for m in sorted(minutes)])
                    db.executemany("INSERT OR IGNORE INTO area_coverage (block) VALUES (?)", [(b,) for b in sorted(blocks)])
            finally:
                db.close()
        except (OSError, sqlite3.Error) as exc:  # keep the map running; try again next time
            logging.error("passing_log_failed rows=%s error=%s", len(rows), exc)
            with self._lock:
                self._pending = (rows + self._pending)[-MAX_PENDING:]
                self._minutes |= minutes
                self._blocks |= blocks
            return 0
        logging.info("passing_log_saved rows=%s minutes=%s", len(rows), len(minutes))
        return len(rows)
