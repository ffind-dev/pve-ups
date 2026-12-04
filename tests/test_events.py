"""Fixed event codes (app/events.py): every event has one, every code is documented."""

import ast
import re
import sqlite3
from pathlib import Path

import pytest

from app import db, events
from app.events import CATALOG, EV, EventSubject

ROOT = Path(__file__).resolve().parent.parent
EMITTERS = {"_emit", "_hint", "_log_quiet", "log_event"}
# The plumbing itself passes a subject through; everything else must name a catalog entry.
FORWARDERS = {"_emit", "_hint", "_log_quiet", "log_event"}


def _is_ev_ref(node: ast.AST) -> bool:
    """``EV.X`` or ``(EV.X if cond else EV.Y)``."""
    if isinstance(node, ast.Attribute):
        return isinstance(node.value, ast.Name) and node.value.id == "EV"
    if isinstance(node, ast.IfExp):
        return _is_ev_ref(node.body) and _is_ev_ref(node.orelse)
    return False


def _is_ev_call(node: ast.AST, ev_names: set[str]) -> bool:
    if not isinstance(node, ast.Call):
        return False
    return _is_ev_ref(node.func) or (
        isinstance(node.func, ast.Name) and node.func.id in ev_names
    )


def _call_name(node: ast.Call) -> str:
    f = node.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def _emit_sites():
    for path in sorted((ROOT / "app").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            # Local names bound to a catalog entry (``full_ev = EV.A if c else EV.B``) and
            # local names bound to a catalog subject (``subject = EV.X(...)``).
            ev_names, subjects, other = set(), set(), set()
            for node in ast.walk(fn):
                if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(
                    node.targets[0], ast.Name
                ):
                    name = node.targets[0].id
                    if _is_ev_ref(node.value):
                        ev_names.add(name)
            for node in ast.walk(fn):
                if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(
                    node.targets[0], ast.Name
                ):
                    name = node.targets[0].id
                    (subjects if _is_ev_call(node.value, ev_names) else other).add(name)
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and _call_name(node) in EMITTERS and node.args:
                    yield path.name, fn.name, node, ev_names, subjects - other


def test_every_event_carries_a_catalog_code():
    """No event goes out with a bare string — and none with an unparenthesised
    ``EV.A if c else EV.B(...)``, which calls only the second entry."""
    bad = []
    seen = 0
    for fname, func, node, ev_names, subject_vars in _emit_sites():
        first = node.args[0]
        if func in FORWARDERS and isinstance(first, (ast.Name, ast.Starred)):
            continue
        seen += 1
        ok = _is_ev_call(first, ev_names) or (
            isinstance(first, ast.Name) and first.id in subject_vars
        )
        if not ok:
            bad.append(f"{fname}:{node.lineno} in {func}()")
    assert seen > 70, "the scan found suspiciously few events"
    assert not bad, "events without a code:\n" + "\n".join(bad)


def test_codes_are_in_their_ranges_and_unique():
    assert len(CATALOG) == len({d.key for d in CATALOG.values()})
    for code, d in CATALOG.items():
        assert 1000 <= code < 6000, code
        assert d.title and d.key.isupper()
    assert not set(CATALOG) & events.RETIRED


@pytest.mark.parametrize("manual", ["manual.html", "handbuch.html"])
def test_every_code_is_explained_in_both_manuals(manual):
    html = (ROOT / "app" / "web" / manual).read_text(encoding="utf-8")
    anchors = {int(m) for m in re.findall(r'id="ev-(\d{4})"', html)}
    missing = sorted(set(CATALOG) - anchors)
    stale = sorted(anchors - set(CATALOG))
    assert not missing, f"{manual} does not explain: {missing}"
    assert not stale, f"{manual} explains codes that do not exist: {stale}"


def test_subject_stays_a_plain_string_for_everyone_downstream():
    s = EV.UPS_ON_BATTERY("Power outage — UPS-A on battery", ups="a", host=None)
    assert s == "Power outage — UPS-A on battery"
    assert isinstance(s, str) and s.code == 1001
    assert s.params == {"ups": "a"}, "empty parameters are dropped"
    assert events.code_of("plain") is None and events.params_of("plain") == {}


def test_event_log_stores_code_and_params(tmp_path):
    path = tmp_path / "events.db"
    db.init_db(path)
    db.log_event(EV.HOST_SHUTDOWN_SENT("Host pve01: shutdown sent", host="h1"), "x",
                 db.WARNING, path)
    db.log_event("plain", "y", db.INFO, path)
    newest, older = db.recent_events(path=path)
    assert newest["code"] is None and newest["params"] == {}
    assert older["code"] == 2001 and older["params"] == {"host": "h1"}
    assert older["event"] == "Host pve01: shutdown sent"


def test_an_event_log_from_before_the_codes_is_migrated_in_place(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT "
                 "NULL, severity TEXT NOT NULL, event TEXT NOT NULL, detail TEXT)")
    conn.execute("INSERT INTO events (ts, severity, event, detail) VALUES "
                 "('2026-01-01T00:00:00+00:00', 'info', 'old', '')")
    conn.commit()
    conn.close()

    db.log_event(EV.STATE_RESET("State reset"), "", db.INFO, path)

    rows = db.recent_events(path=path)
    assert [r["event"] for r in rows] == ["State reset", "old"]
    assert rows[0]["code"] == 5005 and rows[1]["code"] is None


@pytest.mark.asyncio
async def test_the_code_reaches_the_webhook(monkeypatch):
    from app import notify
    from app.config import AppConfig
    from app.engine import Engine

    sent = []

    async def fake_notify(cfg, subject, body, payload, severity="info", hint=False):
        sent.append(subject)

    monkeypatch.setattr(notify, "notify", fake_notify)
    monkeypatch.setattr(db, "log_event", lambda *a, **k: None)
    eng = Engine(AppConfig())

    await eng._emit(EV.TEST_SHUTDOWN("Test shutdown executed"), "b", db.WARNING)

    assert sent == ["[PVE-UPS] Test shutdown executed"]
    assert events.code_of(sent[0]) == 2010
    facts = dict(notify._facts({}, sent[0]))
    assert facts["Event"] == "2010"
    assert notify._render_json(sent[0], "b", "warning", {})["json"]["event_code"] == 2010
