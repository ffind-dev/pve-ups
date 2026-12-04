"""Tiny SQLite event log. Not user-editable; only the engine/UI append and read it.

Copyright 2026 Florian Finder
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

log = logging.getLogger("pve-usv.db")

DB_PATH = Path(os.environ.get("PVE_USV_DB", "/var/lib/pve-usv/events.db"))

# Severities used by the UI for colour coding.
INFO = "info"
WARNING = "warning"
CRITICAL = "critical"


def _connect(path: Path = DB_PATH) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


# Columns added after the first release, as (name, SQL type). Added in place by _migrate()
# on the first connection of a process, so an events.db from any earlier version keeps
# its rows; those simply have no code. Since 4.5.0: the fixed event code (app/events.py)
# and its structured parameters as JSON.
_ADDED_COLUMNS = (("code", "INTEGER"), ("params", "TEXT"))
_MIGRATED: set[str] = set()
# Files whose upgrade failed in this process (read-only, damaged, locked): tried once, then
# the event log carries on in the old layout instead of failing every write — or the start.
_MIGRATE_FAILED: set[str] = set()

_COLUMNS = "ts, severity, event, detail, code, params"
# The same columns for a file the upgrade could not reach: the new two read as empty.
_LEGACY_COLUMNS = "ts, severity, event, detail, NULL AS code, NULL AS params"


def _migrate(conn: sqlite3.Connection, path: Path) -> bool:
    """Add the newer columns once per process. True when the table has them.

    Never raises: the event log is how the appliance reports everything else, and before
    4.5.0 nothing at startup wrote to it — an upgrade that cannot run must not be what
    stops the service from starting, nor what silences the log afterwards.
    """
    key = str(path)
    if key in _MIGRATED:
        return True
    if key in _MIGRATE_FAILED:
        return False
    try:
        have = {r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()}
        if not have:
            return True  # created by init_db() with every column
        for name, kind in _ADDED_COLUMNS:
            if name in have:
                continue
            try:
                conn.execute(f"ALTER TABLE events ADD COLUMN {name} {kind}")
            except sqlite3.OperationalError as exc:
                # Another connection added it in between: that is the outcome we want.
                if "duplicate column" not in str(exc).lower():
                    raise
        conn.commit()
    except sqlite3.Error as exc:
        _MIGRATE_FAILED.add(key)
        log.warning("Event log upgrade failed, continuing without event codes: %s", exc)
        return False
    _MIGRATED.add(key)
    return True


def _cols(conn: sqlite3.Connection, path: Path) -> str:
    return _COLUMNS if _migrate(conn, path) else _LEGACY_COLUMNS


def init_db(path: Path = DB_PATH) -> None:
    with _connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                severity TEXT NOT NULL,
                event TEXT NOT NULL,
                detail TEXT,
                code INTEGER,
                params TEXT
            )
            """
        )
        conn.commit()
        _migrate(conn, path)


def log_event(event: str, detail: str = "", severity: str = INFO, path: Path = DB_PATH,
              *, code: Optional[int] = None, params: Optional[dict] = None) -> None:
    """Append one event. ``event`` may be an events.EventSubject, whose code and
    parameters are then stored with it unless given explicitly."""
    if code is None:
        code = getattr(event, "code", None)
    if params is None:
        params = getattr(event, "params", None)
    ts = datetime.now(timezone.utc).isoformat()
    try:
        params_json = json.dumps(params, default=str) if params else None
    except (TypeError, ValueError):
        params_json = None
    with _connect(path) as conn:
        if _migrate(conn, path):
            conn.execute(
                "INSERT INTO events (ts, severity, event, detail, code, params) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (ts, severity, str(event), detail, code if isinstance(code, int) else None,
                 params_json),
            )
        else:
            conn.execute(
                "INSERT INTO events (ts, severity, event, detail) VALUES (?, ?, ?, ?)",
                (ts, severity, str(event), detail),
            )
        conn.commit()


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    raw = d.get("params")
    try:
        d["params"] = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        d["params"] = {}
    return d


def recent_events(limit: int = 100, path: Path = DB_PATH) -> list[dict]:
    with _connect(path) as conn:
        cols = _cols(conn, path)
        rows = conn.execute(
            f"SELECT {cols} FROM events ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [_row(r) for r in rows]


def events_since(hours: int = 48, limit: int = 500, path: Path = DB_PATH) -> list[dict]:
    """Events from the last ``hours`` (newest first, capped at ``limit``).

    Timestamps are stored as ISO-8601 UTC strings, which sort lexicographically, so a
    plain string comparison against the cutoff is correct and index-friendly.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    with _connect(path) as conn:
        cols = _cols(conn, path)
        rows = conn.execute(
            f"SELECT {cols} FROM events "
            "WHERE ts >= ? ORDER BY id DESC LIMIT ?",
            (cutoff, limit),
        ).fetchall()
    return [_row(r) for r in rows]


def events_between(start: datetime, end: datetime, limit: int = 1000,
                   path: Path = DB_PATH) -> list[dict]:
    """Events from ``start`` to ``end`` (oldest first, capped at the newest ``limit``),
    for the markers on the History tab. Same string comparison as events_since()."""
    with _connect(path) as conn:
        cols = _cols(conn, path)
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM ("
            f"SELECT id, {cols} FROM events "
            "WHERE ts >= ? AND ts <= ? ORDER BY id DESC LIMIT ?) ORDER BY id",
            (start.isoformat(), end.isoformat(), limit),
        ).fetchall()
    return [_row(r) for r in rows]


def severity_counts_since(hours: int = 48, path: Path = DB_PATH) -> dict:
    """Count events per severity in the last ``hours`` (accurate regardless of any cap)."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    with _connect(path) as conn:
        rows = conn.execute(
            "SELECT severity, COUNT(*) AS n FROM events WHERE ts >= ? GROUP BY severity",
            (cutoff,),
        ).fetchall()
    counts = {INFO: 0, WARNING: 0, CRITICAL: 0}
    for r in rows:
        counts[r["severity"]] = r["n"]
    return counts


def clear_events(path: Path = DB_PATH) -> int:
    """Delete the whole event log (UI 'clear log' action). Returns rows removed."""
    with _connect(path) as conn:
        cur = conn.execute("DELETE FROM events")
        conn.commit()
        return cur.rowcount


def prune(keep: int = 5000, path: Path = DB_PATH) -> None:
    """Keep the table bounded."""
    with _connect(path) as conn:
        conn.execute(
            "DELETE FROM events WHERE id NOT IN "
            "(SELECT id FROM events ORDER BY id DESC LIMIT ?)",
            (keep,),
        )
        conn.commit()
