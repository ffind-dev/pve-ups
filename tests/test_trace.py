"""Outage replay (#59): what is recorded, what is not, and that it never costs battery."""

import asyncio
import json
import time

import pytest

from app import trace
from app.config import AppConfig, PveHostConfig, SnmpConfig, Thresholds
from app.engine import Engine
from app.ups import UpsState

SECRET = "s3cret-token-value"


def _engine(dry_run=True):
    cfg = AppConfig(
        dry_run=dry_run,
        ups=[SnmpConfig(id="a", host="10.0.0.9", name="UPS-A", community="private-comm")],
        hosts=[PveHostConfig(name="pve01", api_url="https://pve01.example:8006",
                             token_id="ups@pve!x", token_secret=SECRET, ups_ids=["a"])],
        thresholds=Thresholds(on_battery_low=True, on_battery_seconds=None,
                              runtime_below_minutes=None, charge_below_percent=None),
    )
    return Engine(cfg)


def _low(eng):
    eng.ups_rt["a"].state = UpsState(reachable=True, power_source="battery",
                                     battery_status="low")


def _mains(eng):
    eng.ups_rt["a"].state = UpsState(reachable=True, power_source="mains")


@pytest.mark.asyncio
async def test_an_outage_is_recorded_and_replays_with_its_stages(monkeypatch):
    from app import db
    monkeypatch.setattr(db, "log_event", lambda *a, **k: None)
    eng = _engine()
    _low(eng)

    await eng._evaluate()
    await eng._trace_flush(5)

    [o] = trace.list_outages()
    assert o["ended"] is None and o["shutdown"] and o["ups"] == ["a"]
    data = trace.get(o["id"])
    codes = [r["code"] for r in data["records"] if r["kind"] == "event"]
    assert 1003 in codes and 2004 in codes
    dry = next(r for r in data["records"] if r["code"] == 2004)
    assert dry["data"]["params"]["stage"] == 1 and dry["data"]["params"]["host"]

    # Mains back and the latches released: the outage is closed.
    _mains(eng)
    eng.reset()
    await eng._evaluate()
    await eng._trace_flush(5)
    [o] = trace.list_outages()
    assert o["ended"] is not None

    steps = trace.to_steps(trace.get(o["id"]))
    shot = next(s for s in steps["steps"] if s["code"] == 2004)
    key = eng.cfg.hosts[0].key
    assert shot["hosts"][key] == {"state": "down", "stage": 1}
    assert shot["ups"]["a"] == "triggered"
    assert steps["why"][0]["result"] == "down"
    assert steps["steps"][-1]["kind"] == "end"


@pytest.mark.asyncio
async def test_the_recorded_topology_carries_no_secret(monkeypatch):
    from app import db
    monkeypatch.setattr(db, "log_event", lambda *a, **k: None)
    eng = _engine()
    _low(eng)
    await eng._evaluate()
    await eng._trace_flush(5)

    raw = json.dumps(trace.get(trace.list_outages()[0]["id"]))
    for leak in (SECRET, "private-comm", "pve01.example", "api_url", "token"):
        assert leak not in raw, leak


@pytest.mark.asyncio
async def test_a_hanging_disk_costs_the_shutdown_at_most_the_flush_budget(monkeypatch):
    from app import db
    monkeypatch.setattr(db, "log_event", lambda *a, **k: None)

    def stuck(ops, path=None):
        time.sleep(3)

    monkeypatch.setattr(trace, "apply", stuck)
    eng = _engine()
    _low(eng)
    await eng._evaluate()  # queues and starts a write that hangs

    t0 = asyncio.get_running_loop().time()
    await eng._trace_flush(0.2)
    assert asyncio.get_running_loop().time() - t0 < 1.0


@pytest.mark.asyncio
async def test_after_a_restart_with_mains_back_the_outage_is_closed(monkeypatch):
    from app import db
    monkeypatch.setattr(db, "log_event", lambda *a, **k: None)
    started = time.time() - 600
    trace.apply([("open", int(started * 1000), started, {"ups": [], "hosts": []})])

    eng = _engine()
    _mains(eng)
    await eng._trace_resume()
    await eng._evaluate()
    await eng._trace_flush(5)

    [o] = trace.list_outages()
    assert o["ended"] is not None
    kinds = [r["kind"] for r in trace.get(o["id"])["records"]]
    assert "restart" in kinds


def test_prune_follows_the_history_retention():
    old = time.time() - 40 * 86400
    trace.apply([("open", int(old * 1000), old, {}), ("close", int(old * 1000), old + 60)])
    trace.apply([("prune", 30)])
    assert trace.list_outages() == []


@pytest.mark.asyncio
async def test_a_communication_loss_that_can_shut_down_is_recorded_from_its_start(monkeypatch):
    from app import db
    monkeypatch.setattr(db, "log_event", lambda *a, **k: None)
    eng = _engine()
    eng.cfg.thresholds.comm_loss_shutdown_after_min = 5
    _mains(eng)
    await eng._evaluate()                      # answering: nothing to record
    eng.ups_rt["a"].state = UpsState(reachable=False, error="timeout")
    eng.ups_rt["a"].state.last_poll = eng.started_at
    for _ in range(4):
        await eng._evaluate()
    await eng._trace_flush(5)

    [o] = trace.list_outages()
    codes = [r["code"] for r in trace.get(o["id"])["records"] if r["kind"] == "event"]
    assert 1010 in codes or 1012 in codes or 1017 in codes, codes
