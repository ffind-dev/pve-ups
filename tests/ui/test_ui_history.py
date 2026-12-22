"""History, replay and simulation, plus one walk through every page in every language.

A smoke test on purpose: the numbers behind the chart are covered by tests/test_history.py,
the decisions of a simulated outage by tests/test_sim.py. Here it is about the page: does it
draw, does it ask for the right period, does it leave the real appliance alone.
"""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from ui_configs import base, cluster, pve
from ui_page import OLD

from app import history, trace
from app.ups import UpsState

HOUR = 3600


def _run(coro):
    """Playwright's sync API keeps a loop in this thread; a coroutine needs another one."""
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _two_ups():
    return base(ups=base()["ups"][:2], hosts=[pve(1)],
                notifications={"webhooks": [], "email": []},
                thresholds={"on_battery_seconds": None, "runtime_below_minutes": None,
                            "charge_below_percent": None, "on_battery_low": True})


def _samples(outage_at=None):
    """One sample a minute for three hours; ``outage_at``: ten minutes on battery from then."""
    now = int(time.time())
    rows = []
    for ups in ("ups1", "ups2"):
        for ts in range(now - 3 * HOUR, now, 60):
            out = outage_at is not None and ups == "ups1" and outage_at <= ts < outage_at + 600
            rows.append((ups, ts, "ON_BATTERY" if out else "ONLINE", int(out), int(out),
                         12 if out else 40, 55 if out else 100, 30))
    history.write(rows)
    return now


@pytest.fixture
def with_history(open_ui, appliance):
    def _open(outage_at=None, **kw):
        appliance.start(_two_ups())
        now = _samples(outage_at)
        ui = open_ui(**kw)
        ui.show("history")
        ui.wait_for(ui.chart_drawn, "the chart")
        return ui, now

    return _open


def _asked(ui):
    """The last period the page asked the server for."""
    return [p for m, p, _ in ui.requests if p.startswith("/api/history?")][-1].split("?")[1]


def test_range_and_zoom_decide_which_period_is_asked_for(with_history):
    ui, now = with_history()
    ui.pick_range("1h")
    ui.wait_for(lambda: _asked(ui) == "range=1h", "the last hour")
    ui.pick_range("6h")
    ui.wait_for(lambda: _asked(ui) == "range=6h", "the last six hours")
    assert not ui.visible("h_zoomreset")

    ui.drag_chart(0.6, 0.8)
    ui.wait_for(lambda: _asked(ui).startswith("from="), "the marked stretch")
    start, end = (int(part.split("=")[1]) for part in _asked(ui).split("&"))
    assert now - 6 * HOUR < start < end < now
    assert 0.1 * 6 * HOUR < end - start < 0.35 * 6 * HOUR
    ui.wait_for(lambda: ui.visible("h_zoomreset"), "the way back")
    ui.click("h_zoomreset")
    ui.wait_for(lambda: _asked(ui) == "range=6h", "the chosen range again")
    ui.wait_for(lambda: not ui.visible("h_zoomreset"), "no zoom any more")


def test_a_typed_period_is_shown_and_a_wrong_one_explained(with_history):
    ui, now = with_history()
    # The fields speak the appliance's wall clock; take both ends from what is on screen.
    start, end = ui.value("h_from"), ui.value("h_to")
    assert start < end
    ui.set("h_from", end).set("h_to", start)
    asked = _asked(ui)
    ui.click("h_apply")
    ui.wait_for(lambda: ui.t("hist.spanInvalid") in ui.text("h_note"), "the reason")
    assert _asked(ui) == asked
    ui.set("h_from", start).set("h_to", end)
    ui.click("h_apply")
    ui.wait_for(lambda: _asked(ui).startswith("from="), "the typed period")
    got = [int(part.split("=")[1]) for part in _asked(ui).split("&")]
    assert abs(got[1] - now) <= 120 and abs(got[1] - got[0] - 24 * HOUR) <= 120


def test_the_csv_holds_the_period_on_screen(with_history):
    ui, _ = with_history()
    ui.pick_range("1h")
    ui.wait_for(lambda: _asked(ui) == "range=1h", "the last hour")
    name, content = ui.download("h_csv")
    lines = content.decode("utf-8-sig").splitlines()
    assert name.endswith(".csv")
    assert 110 <= len(lines) <= 130, "one hour of two UPS plus the header"


def test_one_ups_or_all_of_them(with_history):
    ui, _ = with_history()
    for name in ("UPS-A", ui.t("hist.allUps"), "UPS-B"):
        ui.pick_history_ups(name)
        ui.wait_for(ui.chart_drawn, name)


def test_without_an_outage_the_page_says_so(with_history):
    ui, _ = with_history()
    ui.wait_for(lambda: ui.visible("h_noout"), "the sentence")
    assert ui.outages() == []


def test_history_can_be_switched_off(open_ui):
    ui = open_ui(base(history={"enabled": False, "retention_days": 90}))
    ui.wait_for(lambda: ui.header_status(), "the first status")
    assert not ui.view_offered("history") and ui.view_offered("simulation")


async def _real_outage(engine):
    """Let the real engine see an outage and its end, so that it records one (dry-run)."""
    engine.ups_rt["ups2"].state = UpsState(reachable=True, power_source="mains")
    engine.ups_rt["ups1"].state = UpsState(reachable=True, power_source="battery",
                                           battery_status="low")
    await engine._evaluate()
    await engine._trace_flush(5)
    engine.ups_rt["ups1"].state = UpsState(reachable=True, power_source="mains")
    engine.reset()
    await engine._evaluate()
    await engine._trace_flush(5)


@pytest.mark.parametrize("lang", ["en", "de"])
def test_a_recorded_outage_can_be_replayed(lang, open_ui, appliance):
    cfg = _two_ups()
    cfg["dry_run"] = True
    appliance.start(cfg)
    _run(_real_outage(appliance.engine))
    [recorded] = trace.list_outages()
    _samples(outage_at=int(recorded["started"]) - 300)

    ui = open_ui(lang=lang)
    ui.show("history")
    ui.wait_for(lambda: ui.outages() and ui.t("hist.replay") in ui.outages()[0], "the recording")
    [row] = ui.outages()
    assert "UPS-A" in row and "12 min" in row and "55 %" in row and ui.t("hist.yes") in row
    text = ui.open_replay()
    assert "pve01" in text and ui.t("hist.replayDry") in text
    name, content = ui.download("h_replay_export")
    assert b"pve01" in content and b"token-1" not in content, name
    ui.click("h_replay_close")
    assert not ui.replay_open()


# --- simulation ------------------------------------------------------------------------------------
@pytest.mark.parametrize("lang", ["en", "it"])
def test_a_simulated_outage_runs_to_the_end_and_touches_nothing(lang, open_ui, appliance):
    appliance.start(_two_ups())
    engine = appliance.engine
    engine.ups_rt["ups1"].state = UpsState(reachable=True, power_source="mains",
                                           battery_status="normal", runtime_remaining_min=20)
    events = len(appliance.events())
    ui = open_ui(lang=lang)
    ui.show("simulation")
    ui.sim_set("ups1", "battery")
    ui.click("simRunBtn")
    ui.wait_for(lambda: ui.visible("simLive"), "a running simulation")
    ui.wait_for(lambda: ui.sim_results(), "the first result")
    [result] = ui.sim_results()
    assert "pve01" in result and "UPS-A" in result

    def forward():
        ui.click("simNextBtn")
        ui.settle()
        return ui.t("sim.result.stays") not in ui.sim_results()[0] and any(
            "pve01" in step for step in ui.sim_steps())

    ui.wait_for(forward, "the target going down")
    assert ui.text("simClock") != "T+0:00"
    ui.click("simEndBtn")
    ui.wait_for(lambda: ui.visible("simRunBtn") and not ui.visible("simLive"), "the end")
    assert ui.sim_steps() == []

    assert engine.shutdown_triggered is False and engine.host_states == {}
    assert len(appliance.events()) == events, "the simulation wrote to the real log"


def test_nothing_to_simulate_without_a_ups(open_ui, appliance):
    appliance.start({"configured": True, "dry_run": True})
    ui = open_ui()
    ui.show("simulation")
    ui.wait_for(lambda: not ui.enabled("simRunBtn"), "a disabled start button")


# --- every page, every language --------------------------------------------------------------------------
@pytest.mark.parametrize("lang", ["en", "de", "it"])
def test_every_page_is_clean(lang, open_ui, appliance):
    """open_ui() fails the test on script errors, missing texts and foreign requests."""
    cfg = cluster(cluster_guest_stop=True, cluster_ceph=True)
    cfg["ups"] = base()["ups"]
    cfg["hosts"] += base()["hosts"][1:]
    for n, host in enumerate(cfg["hosts"], 1):
        host["id"] = f"host{n}"
    cfg["notifications"] = base()["notifications"]
    appliance.start(cfg)
    _samples()
    ui = open_ui(lang=lang)
    for view in ("history", "simulation", "dashboard"):
        ui.show(view)
    ui.next_status()
    ui.open_settings()
    for kind in ("ups", "target", "webhook", "email"):
        for entry in ui.ids(kind):
            assert ui.card(kind, entry).title()
            ui.card(kind, entry).open()
        ui.add_entry(kind).open()


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [
    pytest.param(390, marks=pytest.mark.xfail(
        OLD, strict=True, reason="4.7 can be scrolled sideways on a phone")),
    768, 1280, 1600])
def test_no_page_is_wider_than_the_window(width, scheme, open_ui, appliance):
    # German: the longest words of the three languages.
    ui = open_ui(base(), lang="de", viewport={"width": width, "height": 900},
                 color_scheme=scheme)
    wide = []
    for view in ("dashboard", "history", "simulation", "settings"):
        ui.show(view)
        if view == "settings":
            for kind in ("ups", "target", "webhook", "email"):
                ui.card(kind, ui.ids(kind)[0]).open()
                wide += [f"{view}/{kind}"] * (ui.overflow() > 0)
        else:
            wide += [view] * (ui.overflow() > 0)
    assert wide == []
