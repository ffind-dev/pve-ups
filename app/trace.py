"""Outage replay (#59): a structured record of how each real outage was decided.

The event log says what happened in words, and the history holds per-UPS samples; neither
is enough to redraw the power-feed diagram minute by minute afterwards. This module keeps
what is: per outage, the topology as it was when the outage began (no URLs, tokens or
other secrets — only ids, names, feeds and order), and a list of records — every event
with its code and parameters, and the UPS, host and cluster states whenever they change.

The engine decides WHEN (Engine._trace_*) and hands the work to a background thread,
exactly like the history: nothing on the shutdown path waits for a disk. The one
exception is a short, bounded flush right before the appliance's own host is shut down,
because nothing after that stage would ever be written.

A file of its own (trace.db, next to history.db) so two writer threads never contend for
one SQLite lock, and a damaged trace can never touch the history or the event log.

Everything here is synchronous and opens its own connection per call, like history.py.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable, Optional

from . import db

TRACE_PATH = db.DB_PATH.parent / "trace.db"

# Text fields are capped: a record is a step of a replay, not an archive of the body.
MAX_TEXT = 2000
# An open outage older than this is not resumed after a restart; it is closed instead.
RESUME_MAX_AGE_S = 24 * 3600


def _path(path: Optional[Path]) -> Path:
    return path if path is not None else TRACE_PATH


def exists(path: Optional[Path] = None) -> bool:
    """Whether a trace.db is there at all. Never raises."""
    try:
        return _path(path).exists()
    except OSError:
        return False


def _connect(path: Optional[Path] = None) -> sqlite3.Connection:
    p = _path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE IF NOT EXISTS outages ("
        " id INTEGER PRIMARY KEY,"          # started, in ms — chosen by the engine
        " started REAL NOT NULL,"
        " ended REAL,"
        " topology TEXT NOT NULL,"
        " shutdown INTEGER NOT NULL DEFAULT 0)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS records ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " outage INTEGER NOT NULL,"
        " ts REAL NOT NULL,"
        " kind TEXT NOT NULL,"
        " code INTEGER,"
        " data TEXT)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS records_outage ON records (outage, id)")
    return conn


def _dumps(value: Any) -> str:
    return json.dumps(value, default=str, separators=(",", ":"))


def apply(ops: Iterable[tuple], path: Optional[Path] = None) -> None:
    """Write a batch of operations, in order, in one transaction.

    ("open", id, started, topology) · ("record", id, ts, kind, code, data) ·
    ("close", id, ended) · ("shutdown", id) · ("prune", days)
    """
    with _connect(path) as conn:
        for op in ops:
            kind = op[0]
            if kind == "open":
                _, oid, started, topology = op
                conn.execute(
                    "INSERT OR IGNORE INTO outages (id, started, topology) VALUES (?, ?, ?)",
                    (oid, started, _dumps(topology)),
                )
            elif kind == "record":
                _, oid, ts, rkind, code, data = op
                conn.execute(
                    "INSERT INTO records (outage, ts, kind, code, data) VALUES (?, ?, ?, ?, ?)",
                    (oid, ts, rkind, code, _dumps(data)),
                )
            elif kind == "close":
                _, oid, ended = op
                conn.execute("UPDATE outages SET ended = ? WHERE id = ? AND ended IS NULL",
                             (ended, oid))
            elif kind == "shutdown":
                conn.execute("UPDATE outages SET shutdown = 1 WHERE id = ?", (op[1],))
            elif kind == "prune":
                cutoff = time.time() - int(op[1]) * 86400
                old = [r[0] for r in conn.execute(
                    "SELECT id FROM outages WHERE started < ?", (cutoff,)).fetchall()]
                for oid in old:
                    conn.execute("DELETE FROM records WHERE outage = ?", (oid,))
                    conn.execute("DELETE FROM outages WHERE id = ?", (oid,))
                # Records whose outage is gone — the history was cleared while one was
                # still being recorded — would otherwise never be removed.
                conn.execute(
                    "DELETE FROM records WHERE outage NOT IN (SELECT id FROM outages)"
                )
        conn.commit()


def open_outage(path: Optional[Path] = None) -> Optional[dict]:
    """The newest outage that was never closed, if it is recent enough to resume."""
    try:
        with _connect(path) as conn:
            row = conn.execute(
                "SELECT id, started FROM outages WHERE ended IS NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    return {"id": row["id"], "started": row["started"]}


def list_outages(start: float = 0, end: Optional[float] = None,
                 path: Optional[Path] = None) -> list[dict]:
    end = end if end is not None else time.time() + 86400
    with _connect(path) as conn:
        rows = conn.execute(
            "SELECT id, started, ended, shutdown, topology FROM outages "
            "WHERE started <= ? AND (ended IS NULL OR ended >= ?) ORDER BY id",
            (end, start),
        ).fetchall()
    out = []
    for r in rows:
        try:
            topo = json.loads(r["topology"])
        except (TypeError, ValueError):
            topo = {}
        out.append({
            "id": r["id"], "started": r["started"], "ended": r["ended"],
            "shutdown": bool(r["shutdown"]),
            "ups": [u.get("id") for u in topo.get("ups", [])],
        })
    return out


def get(oid: int, path: Optional[Path] = None) -> Optional[dict]:
    """One outage with its topology and every record, oldest first (the export)."""
    with _connect(path) as conn:
        o = conn.execute("SELECT * FROM outages WHERE id = ?", (oid,)).fetchone()
        if o is None:
            return None
        recs = conn.execute(
            "SELECT ts, kind, code, data FROM records WHERE outage = ? ORDER BY id", (oid,)
        ).fetchall()
    records = []
    for r in recs:
        try:
            data = json.loads(r["data"]) if r["data"] else {}
        except (TypeError, ValueError):
            data = {}
        records.append({"ts": r["ts"], "kind": r["kind"], "code": r["code"], "data": data})
    try:
        topology = json.loads(o["topology"])
    except (TypeError, ValueError):
        topology = {}
    return {"id": o["id"], "started": o["started"], "ended": o["ended"],
            "shutdown": bool(o["shutdown"]), "topology": topology, "records": records}


def clear(path: Optional[Path] = None) -> None:
    with _connect(path) as conn:
        conn.execute("DELETE FROM records")
        conn.execute("DELETE FROM outages")
        conn.commit()


# --- turning a recorded outage into player steps ------------------------------------
# Event codes that move a UPS in the diagram — the state records come once per poll, the
# events at the moment itself.
_UPS_BY_CODE = {1001: "battery", 1002: "mains", 1003: "triggered", 1012: "lost",
                1013: "lost", 1011: "mains"}
# Event codes that change a cluster chip at the moment they are written.
_CLUSTER_BY_CODE = {3201: ("mode", "partial"), 3202: ("mode", "full"), 3203: ("mode", "full"),
                    3001: ("prep", "running"), 3002: ("prep", "done"),
                    3003: ("prep", "failed"), 3004: ("prep", "dry_run")}
# Event codes that move a host in the diagram. The rest only add a line to the log.
_HOST_DOWN = {2001, 2004}       # shutdown sent; dry-run "would be sent"
_HOST_FAILED = {2003}
_HOST_BACK = {2005}             # aborted: the feeds recovered


def to_steps(outage: dict) -> dict:
    """The recorded outage in the player format of app/simulate.py (#58).

    Steps are the events, in order, each with the diagram as it was at that moment —
    UPS and cluster states from the state records, host states from the state records
    and from the shutdown events themselves (which carry the stage).
    """
    topo = outage.get("topology") or {}
    started = float(outage.get("started") or 0)
    ups_state = {u["id"]: "mains" for u in topo.get("ups", []) if u.get("id")}
    host_state: dict[str, dict] = {
        h["key"]: {"state": "up", "stage": None} for h in topo.get("hosts", []) if h.get("key")
    }
    clusters: dict[str, dict] = {}
    reasons: dict[str, str] = {}
    # Every host that went down during the outage, with its stage. The diagram at the end
    # may show it "up" again (re-armed, mains back); the table says what happened.
    went_down: dict[str, Optional[int]] = {}
    steps: list[dict] = []

    def snap(ts: float, kind: str, code: Optional[int], **data: Any) -> None:
        steps.append({
            "t": round(ts - started, 1), "kind": kind, "code": code,
            "ups": dict(ups_state),
            "hosts": {k: dict(v) for k, v in host_state.items()},
            "clusters": {k: dict(v) for k, v in clusters.items()},
            "data": data,
        })

    last_ts = started
    for rec in outage.get("records", []):
        ts = float(rec.get("ts") or started)
        last_ts = max(last_ts, ts)
        data = rec.get("data") or {}
        if rec["kind"] == "state":
            for uid, st in (data.get("ups") or {}).items():
                ups_state[uid] = st
            for key, st in (data.get("hosts") or {}).items():
                host_state.setdefault(key, {"state": "up", "stage": None})
                # A shutdown event already said "down" with its stage; a state record from
                # the same poll must not take the stage away again.
                if not (host_state[key]["state"] == "down" and st == "down"):
                    host_state[key]["state"] = st
            for name, chip in (data.get("clusters") or {}).items():
                # A state record never takes back what an event of the same poll said.
                merged = dict(clusters.get(name, {}))
                for k, v in chip.items():
                    if v or k not in merged:
                        merged[k] = v
                clusters[name] = merged
            continue
        if rec["kind"] == "event":
            code = rec.get("code")
            params = data.get("params") or {}
            uid = params.get("ups")
            if uid in ups_state and code in _UPS_BY_CODE:
                new = _UPS_BY_CODE[code]
                if new == "lost" and ups_state[uid] in ("triggered", "lost_triggered"):
                    new = "lost_triggered"
                ups_state[uid] = new
            cname = params.get("cluster")
            if cname and code in _CLUSTER_BY_CODE:
                field_, value = _CLUSTER_BY_CODE[code]
                clusters.setdefault(cname, {"mode": "", "prep": ""})[field_] = value
            key = params.get("host")
            if key in host_state:
                if code in _HOST_DOWN:
                    host_state[key] = {"state": "down", "stage": params.get("stage")}
                    went_down[key] = params.get("stage")
                    if params.get("reason"):
                        reasons[key] = str(params["reason"])
                elif code in _HOST_FAILED:
                    host_state[key]["state"] = "due"
                elif code in _HOST_BACK:
                    host_state[key] = {"state": "up", "stage": None}
            snap(ts, "event", code, text=data.get("subject", ""),
                 detail=data.get("body", ""), severity=data.get("severity", ""),
                 duration_s=params.get("duration_s"))
            continue
        if rec["kind"] == "restart":
            snap(ts, "restart", None)
    snap(last_ts if outage.get("ended") is None else float(outage["ended"]), "end", None)

    names = {u["id"]: u.get("name") or u["id"] for u in topo.get("ups", [])}
    why = []
    for h in topo.get("hosts", []):
        st = host_state.get(h["key"], {})
        down = h["key"] in went_down or st.get("state") == "down"
        # Due but not down: triggered and waiting for its stage, or every attempt failed.
        # Not "still waiting for a UPS" — its feeds are what made it due.
        due = not down and st.get("state") == "due"
        why.append({
            "key": h["key"], "name": h.get("name", h["key"]), "feeds": h.get("feeds", []),
            "policy": h.get("policy", "all"), "result": "down" if down else "stays",
            "stage": went_down.get(h["key"], st.get("stage")),
            "reason": reasons.get(h["key"], ""),
            "cluster": h.get("cluster", ""), "this_host": bool(h.get("this_host")),
            "due": due,
            # Only the feeds it is still waiting for: a triggered one is not.
            "waiting": [] if down or due else [
                {"ups": f, "state": ups_state.get(f, "mains")} for f in h.get("feeds", [])
                if ups_state.get(f, "mains") not in ("triggered", "lost_triggered")
            ],
        })
    return {
        "ups": [{"id": u["id"], "name": names[u["id"]]} for u in topo.get("ups", [])],
        "hosts": [{"key": h["key"], "name": h.get("name", h["key"]),
                   "feeds": h.get("feeds", []), "this_host": bool(h.get("this_host")),
                   "site": h.get("site", ""), "cluster": h.get("cluster", "")}
                  for h in topo.get("hosts", [])],
        "steps": steps,
        "why": why,
        "warnings": [],
        "replay": {"started": started, "ended": outage.get("ended"),
                   "version": topo.get("version", ""), "dry_run": topo.get("dry_run")},
    }
