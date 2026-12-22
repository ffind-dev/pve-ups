"""Signing in, and what the overview says in every state the appliance can be in.

The states are produced by a real Engine and its real snapshot(); only the UPS readings and
timers are put in place by hand. What is asserted is what an operator reads during an
outage: the one banner that matters most, and why a machine is or is not going down.
"""

from datetime import timedelta

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from ui_configs import base, cluster, pve
from ui_page import defect

from app import cluster as cluster_mod
from app import db, main, notify
from app import engine as engine_mod
from app.engine import _now
from app.ups import UpsState

LANGS = ["en", "de", "it"]


# --- putting the appliance into a state -----------------------------------------------------
def mains(engine, ups="ups1"):
    rt = engine.ups_rt[ups]
    rt.state = UpsState(reachable=True, answered=True, last_poll=_now(), power_source="mains",
                        battery_status="normal", runtime_remaining_min=42,
                        battery_charge_pct=97, load_pct=20, manufacturer="Maker", model="M1")
    rt.on_battery_since = rt.unreachable_since = rt.trigger_reason = None
    rt.triggered = rt.restored_unconfirmed = rt.alarm_active = False


def battery(engine, ups="ups1", since_s=60):
    mains(engine, ups)
    rt = engine.ups_rt[ups]
    rt.state.power_source = "battery"
    rt.on_battery_since = _now() - timedelta(seconds=since_s)


def silent(engine, ups="ups1", on_battery_s=None, confirmed=True):
    mains(engine, ups)
    rt = engine.ups_rt[ups]
    rt.state = UpsState(reachable=False, answered=False, last_poll=_now(), error="timeout")
    rt.unreachable_since = _now() - timedelta(seconds=60)
    rt.alarm_active = True
    if on_battery_s is not None:
        rt.on_battery_since = _now() - timedelta(seconds=on_battery_s)
        rt.restored_unconfirmed = not confirmed


def demand(engine, ups="ups1"):
    battery(engine, ups)
    rt = engine.ups_rt[ups]
    rt.triggered, rt.trigger_reason = True, "runtime below 10 min"


def going_down(engine, host="host1", **state):
    demand(engine)
    engine.shutdown_triggered = True
    engine.shutdown_reason = "UPS-A: runtime below 10 min"
    engine.triggered_at = _now()
    engine.host_states[host] = {"shutdown_state": "sent", **state}


def show(ui, engine):
    """Draw the overview from the engine as it is now."""
    engine._recompute_state()
    ui.goto()
    ui.show("dashboard")


def start(appliance, **changes):
    """Two UPS, one target behind both of them, everything on mains."""
    appliance.start(base(**{
        "ups": base()["ups"][:2],
        "hosts": [pve(1, ups_ids=["ups1", "ups2"], ups_policy="all")],
        "notifications": {"webhooks": [], "email": []},
        "thresholds": {"on_battery_seconds": 600}, **changes}))
    for ups in appliance.engine.ups_rt:
        mains(appliance.engine, ups)
    return appliance.engine


# --- the states, and what the page calls them -------------------------------------------------
def _reset(engine):
    for ups in engine.ups_rt:
        mains(engine, ups)
    engine.shutdown_triggered, engine.shutdown_reason = False, None
    engine.host_states.clear()
    engine.cfg.dry_run, engine.cfg.configured = False, True
    engine.cfg.thresholds.on_battery_seconds = 600
    engine.cfg.thresholds.comm_loss_shutdown_after_min = None


def _untimed(engine):
    engine.cfg.thresholds.on_battery_seconds = None
    battery(engine)


def _silent_with_limit(engine):
    engine.cfg.thresholds.comm_loss_shutdown_after_min = 10
    silent(engine)


def _dry(engine):
    engine.cfg.dry_run = True


def _unconfigured(engine):
    engine.cfg.dry_run, engine.cfg.configured = True, False


# state -> (how it comes about, banner state and severity, the header's word)
STATES = {
    "mains": (mains, None, "chip.mains"),
    "battery, no timer": (_untimed, ("battery", "warn"), "chip.battery"),
    "battery, counting": (battery, ("battery", "warn"), "chip.battery"),
    "one of two demands it": (demand, ("battery", "warn"), "chip.battery"),
    "shutting down": (going_down, ("triggered", "crit"), "chip.trig"),
    "silent": (silent, ("unreachable", "warn"), "chip.unreach"),
    "silent, counting": (lambda e: silent(e, on_battery_s=60),
                         ("unreachable-countdown", "warn"), "chip.unreach"),
    "silent, limited": (_silent_with_limit, ("unreachable-comm-loss", "warn"), "chip.unreach"),
    "silent, unconfirmed": (lambda e: silent(e, on_battery_s=60, confirmed=False),
                            ("held", "warn"), "chip.unreach"),
    "dry-run": (_dry, ("dry-run", "warn"), "chip.mains"),
    "dry-run before the setup": (_unconfigured, None, "chip.mains"),
}


@pytest.mark.parametrize("lang", LANGS)
def test_every_state_has_its_banner(lang, open_ui, appliance):
    engine = start(appliance)
    ui = open_ui(lang=lang)
    seen = {}
    for name, (enter, _, _) in STATES.items():
        _reset(engine)
        enter(engine)
        show(ui, engine)
        banner = ui.banner()
        seen[name] = (banner and (banner.state, banner.severity), ui.header_status())
    assert seen == {name: (banner, ui.t(chip)) for name, (_, banner, chip) in STATES.items()}


# --- the numbers and reasons behind the banner ----------------------------------------------------
def _seconds(text):
    import re

    return [int(n) for n in re.findall(r"(\d+) s\b", text)]


def test_the_countdown_is_on_the_banner_and_on_the_ups(open_ui, appliance):
    engine = start(appliance, hosts=[pve(1)])
    battery(engine, since_s=100)
    engine._recompute_state()
    ui = open_ui()
    [left] = _seconds(ui.banner().text)
    assert 480 <= left <= 500
    assert ui.t("ups.countdown") in ui.ups_status("UPS-A")
    assert ui.t("ups.countdown") not in ui.ups_status("UPS-B")
    assert _seconds(ui.fact("countdown")) and ui.t("state.engine.ON_BATTERY") in ui.fact("state")


def test_a_target_waiting_for_its_second_ups_is_explained(open_ui, appliance):
    engine = start(appliance)
    demand(engine)
    engine._recompute_state()
    ui = open_ui()
    assert ui.t("banner.outageTriggered", m=1) in ui.banner().text
    assert "runtime below 10 min" in ui.ups_status("UPS-A")
    target = ui.target_status("pve01")
    assert ui.t("state.shutdown.idle") in target and ui.t("hosts.policyAnd") in target
    assert ui.t("common.no") in ui.fact("triggered")


def test_a_running_shutdown_names_the_reason_and_each_target(open_ui, appliance):
    engine = start(appliance, hosts=[pve(1), pve(2)])
    going_down(engine, "host1")
    engine.host_states["host2"] = {"shutdown_state": "failed", "last_error": "401 no such token"}
    engine._recompute_state()
    ui = open_ui()
    assert ui.banner().text == ui.t("banner.trig", reason="UPS-A: runtime below 10 min")
    assert ui.t("state.engine.SHUTTING_DOWN") in ui.fact("state")
    assert ui.fact("triggered") == ui.t("common.yes")
    assert ui.fact("reason") == "UPS-A: runtime below 10 min"
    assert ui.t("state.shutdown.sent") in ui.target_status("pve01")
    failed = ui.target_status("pve02")
    assert ui.t("state.shutdown.failed") in failed and "401 no such token" in failed


def test_the_worst_state_wins_the_banner(open_ui, appliance):
    engine = start(appliance)
    engine.cfg.dry_run = True
    going_down(engine)
    silent(engine, "ups2")
    ui = open_ui()
    order = []
    # Take away the worst one at a time; the next has to surface.
    for relief in (
        lambda: None,
        lambda: (setattr(engine, "shutdown_triggered", False), engine.host_states.clear()),
        lambda: mains(engine, "ups1"),
        lambda: mains(engine, "ups2"),
        lambda: setattr(engine.cfg, "dry_run", False),
    ):
        relief()
        show(ui, engine)
        banner = ui.banner()
        order.append(banner and banner.state)
    assert order == ["triggered", "battery", "unreachable", "dry-run", None]


def test_a_held_timer_wins_over_a_running_one(open_ui, appliance):
    engine = start(appliance)
    silent(engine, "ups1", on_battery_s=60, confirmed=False)
    silent(engine, "ups2", on_battery_s=60)
    ui = open_ui()
    assert ui.banner().state == "held" and "UPS-A" in ui.banner().text
    assert "UPS-B" not in ui.banner().text


def test_the_overview_follows_the_appliance_by_itself(open_ui, appliance):
    engine = start(appliance)
    ui = open_ui()
    assert ui.banner() is None and ui.t("ups.srcMains") in ui.ups_status("UPS-A")
    battery(engine)
    ui.wait_for(lambda: ui.banner() is not None, "the outage without a reload")
    assert ui.t("ups.srcBattery") in ui.ups_status("UPS-A")


def test_the_readings_of_a_ups_are_shown(open_ui, appliance):
    engine = start(appliance)
    rt = engine.ups_rt["ups1"]
    rt.state.power_w, rt.state.power_estimated = 180, True
    rt.state.input_voltage, rt.state.test_result = 231.5, "Done and passed"
    text = open_ui().ups_status("UPS-A")
    for part in ("97 %", "42 min", "20 %", "180 W", "231.5 V", "Done and passed", "Maker M1"):
        assert part in text, part


# --- entries that cannot work -----------------------------------------------------------------------
def test_an_empty_appliance_says_what_is_missing(open_ui, appliance):
    appliance.start({"configured": False, "dry_run": True})
    ui = open_ui()
    text = ui.overview_text()
    assert ui.t("ups.none") in text and ui.t("hosts.none") in text
    assert ui.banner() is None


def test_entries_that_can_never_work_are_marked(open_ui, appliance):
    start(appliance,
          ups=[base()["ups"][0], {"id": "ups2", "name": "UPS-B", "type": "snmp", "host": ""}],
          hosts=[pve(1), pve(2, token_id=""), pve(3, ups_ids=["gone"])])
    ui = open_ui()
    assert ui.t("ups.incomplete") in ui.ups_status("UPS-B")
    assert ui.t("ups.incomplete") not in ui.ups_status("UPS-A")
    assert ui.t("hosts.incomplete") in ui.target_status("pve02")
    stale = ui.target_status("pve03")
    assert ui.t("hosts.staleFeed") in stale and "gone" in stale
    good = ui.target_status("pve01")
    assert ui.t("hosts.incomplete") not in good and ui.t("hosts.staleFeed") not in good


def test_what_the_self_test_found_is_next_to_the_target(open_ui, appliance):
    engine = start(appliance, hosts=[pve(1), pve(2, this_host=True)])
    engine.host_states["host1"] = {"node_state": "wrong", "last_test_error": "token expired"}
    ui = open_ui()
    text = ui.target_status("pve01")
    assert ui.t("nodest.wrong") in text and "token expired" in text
    assert ui.t("hosts.thisChipTitle") in ui.target_status("pve02")
    assert ui.t("hosts.thisChipTitle") not in text


# --- cluster --------------------------------------------------------------------------------------------
def _cluster_engine(appliance, **info):
    appliance.start(cluster(cluster_guest_stop=True))
    engine = appliance.engine
    mains(engine)
    for n in (1, 2, 3):
        engine.host_states[f"host{n}"] = {"cluster_name": "lab"}
    engine.cluster_states["lab"] = cluster_mod.ClusterInfo(**{
        "reachable": True, "is_cluster": True, "name": "lab", "nodes": ["pve01", "pve02", "pve03"],
        "nodes_online": 3, "ha_armed_state": "armed", **info})
    return engine


def test_a_cluster_left_prepared_offers_the_way_back(open_ui, appliance, devices):
    engine = _cluster_engine(appliance, ha_armed_state="disarmed", ceph_flags={"noout": True})
    devices.answer("/api/cluster/restore", {"ok": True, "message": "Cluster lab restored."})
    ui = open_ui()
    text = ui.fact("clusters")
    assert ui.t("cluster.cephFlags", flags="noout") in text
    assert ui.t("cluster.haDisarmed", state="disarmed") in text
    assert "lab" in ui.target_status("pve01")
    assert ui.visible("restoreClusterBtn")
    ui.answer(True, lambda: ui.click("restoreClusterBtn"))
    ui.wait_for(lambda: "Cluster lab restored." in ui.fact("action"), "the result")

    # Not while the nodes are going down: it would arm HA again underneath the shutdown.
    going_down(engine)
    show(ui, engine)
    assert not ui.visible("restoreClusterBtn")
    _reset(engine)
    engine.cluster_states["lab"].ceph_flags = {}
    engine.cluster_states["lab"].ha_armed_state = "armed"
    show(ui, engine)
    assert not ui.visible("restoreClusterBtn")


def test_an_appliance_that_would_lose_its_own_guest_is_warned_about(open_ui, appliance):
    engine = _cluster_engine(appliance, guests_read=True)
    ui = open_ui()
    assert ui.t("cluster.selfUnknown") in ui.fact("clusters")
    engine.cluster_states["lab"].self_guest_on_ceph = True
    engine.cluster_states["lab"].quorate = False
    show(ui, engine)
    assert ui.t("cluster.selfOnCeph") in ui.fact("clusters")
    assert ui.t("cluster.noQuorum") in ui.fact("clusters")


# --- notifications, version, deployment -----------------------------------------------------------------
def test_a_failing_webhook_is_visible_on_the_overview(open_ui, appliance):
    appliance.start(base())
    ui = open_ui()
    assert not ui.fact("notifications")
    notify.DELIVERY["webhook1"] = {"ok": False, "at": None, "error": "HTTP 403"}
    ui.goto()
    assert ui.t("notif.deadChip", n=1) in ui.fact("notifications")


@defect("a failing e-mail target is only marked in the settings, not on the overview")
def test_a_failing_email_target_is_visible_on_the_overview(open_ui, appliance):
    appliance.start(base())
    notify.MAIL_DELIVERY["email1"] = {"ok": False, "at": None, "error": "relay denied"}
    assert open_ui().fact("notifications")


def test_a_new_version_asks_for_a_reload(open_ui, appliance, monkeypatch):
    ui = open_ui(base())
    assert ui.reload_note() == ""
    monkeypatch.setattr(engine_mod, "__version__", "9.9.9")
    ui.wait_for(ui.reload_note, "the reload note")
    assert ui.t("reload.newVersion", v="9.9.9") in ui.reload_note()
    loads = ui.sent("GET", "/")
    ui.reload_page()
    ui.wait_request("GET", "/", loads)
    ui.wait_ready()
    ui.next_status()
    assert ui.reload_note() == ""


@pytest.mark.parametrize("deployment", ["lxc", "docker"])
def test_docker_has_no_fields_that_need_the_agent(deployment, open_ui, appliance):
    docker = deployment == "docker"
    if docker:
        appliance.docker()
    ui = open_ui(base(ntp_server="ntp.example")).open_settings()
    for field in ("ntp_server", "tz_timezone", "updateBtn"):
        assert ui.visible(field) is not docker, field
    for note in ("sysDockerNote", "updDockerNote"):
        assert ui.visible(note) is docker, note
    # Hidden, not forgotten.
    assert ui.payload()["ntp_server"] == "ntp.example"


def test_the_log_shows_device_text_as_text(open_ui, appliance):
    nasty = "<img src=x onerror=alert(1)>"
    ups = {**base()["ups"][0], "name": f"UPS {nasty}"}
    appliance.start(base(ups=[ups], hosts=[pve(1, name=f"pve{nasty}")]))
    db.log_event("Poll failed", f"answered {nasty}", db.WARNING)
    ui = open_ui()
    ui.wait_for(lambda: any(nasty in e for e in ui.events()), "the event")
    assert nasty in ui.overview_text()
    ui.open_settings()
    assert nasty in ui.card("ups", "ups1").title() and nasty in ui.card("target").title()


def test_the_log_can_be_filtered(open_ui, appliance):
    appliance.start(base())
    db.log_event("First thing", "about UPS-A", db.INFO)
    db.log_event("Second thing", "about UPS-B", db.INFO)
    ui = open_ui()
    ui.wait_for(lambda: len(ui.events()) >= 2, "the log")
    ui.set("evFilter", "ups-b second")
    ui.wait_for(lambda: len(ui.events()) == 1, "the filtered log")
    assert "Second thing" in ui.events()[0]
    ui.set("evFilter", "nothing like it")
    ui.wait_for(lambda: ui.events() == [ui.t("events.noMatch")], "no match")


# --- signing in -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("lang", LANGS)
def test_signing_in_and_out(lang, open_ui):
    ui = open_ui(base(), lang=lang, login=False, password_hash=main.pwd_ctx.hash("correct"))
    ui.expect_http_errors = True
    assert ui.screen() == "login" and not ui.view_offered("settings")
    ui.login("wrong")
    assert ui.login_error()
    assert ui.screen() == "login" and not ui.view_offered("settings")
    ui.login("correct")
    ui.wait_for(lambda: ui.screen() == "dashboard", "the overview")
    assert ui.view_offered("settings")
    ui.logout()
    ui.wait_for(lambda: ui.screen() == "login", "the sign-in page")
    assert not ui.view_offered("settings")


def test_the_first_start_asks_for_a_password(open_ui, appliance):
    ui = open_ui(base(), login=False, password_hash="")
    ui.expect_http_errors = True
    assert ui.screen() == "firstrun"
    ui.set_first_password("short")
    assert ui.first_run_error() and not appliance.cfg.ui_password_hash
    ui.set_first_password("long enough")
    ui.wait_for(lambda: ui.screen() == "login", "the sign-in page")
    ui.login("long enough")
    ui.wait_for(lambda: ui.screen() == "dashboard", "the overview")


def test_settings_without_a_session_lead_back_to_the_login(open_ui):
    ui = open_ui(base())
    ui.expect_http_errors = True
    ui.page.context.clear_cookies()
    ui.request_view("settings")
    ui.wait_for(lambda: ui.screen() == "login", "the sign-in page")


@pytest.mark.parametrize("n, fits", [(4, True), (6, True), (9, False)])
def test_the_state_of_a_target_stays_in_view_with_many_ups(n, fits, open_ui, appliance):
    """More columns than fit scroll between the target and its state, which stay put."""
    first = base()["ups"][0]
    ups = [{**first, "id": f"ups{i}", "name": f"Serverraum {i}"} for i in range(1, n + 1)]
    engine = start(appliance, ups=ups)
    battery(engine)
    ui = open_ui(lang="de")
    show(ui, engine)
    seen = ui.page.evaluate("""() => {
      const s = document.querySelector("#dashboard .supply"), box = s.parentElement;
      const inside = (sel) => { const a = s.querySelector(sel).getBoundingClientRect(),
        b = box.getBoundingClientRect(); return a.left >= b.left - 1 && a.right <= b.right + 1; };
      const both = () => inside(".line:not(.top) > .who") && inside(".line:not(.top) > .state");
      const start = both(); box.scrollLeft = 9999;
      return { fits: s.scrollWidth <= box.clientWidth, start, end: both() };
    }""")
    assert seen["fits"] is fits
    assert seen["start"] and seen["end"]


@pytest.mark.parametrize("n, wide", [(6, False), (9, True)])
def test_a_large_screen_is_used_when_there_are_many_ups(n, wide, open_ui, appliance):
    first = base()["ups"][0]
    start(appliance, ups=[{**first, "id": f"ups{i}", "name": f"USV {i}"} for i in range(1, n + 1)])
    ui = open_ui(viewport={"width": 1920, "height": 900})
    width = "() => document.querySelector('main').clientWidth"
    fits = "() => { const s = document.querySelector('#dashboard .supply'); return s.scrollWidth <= s.parentElement.clientWidth; }"
    ui.show("dashboard")
    assert (ui.page.evaluate(width) > 1800) is wide
    assert ui.page.evaluate(fits)
    ui.show("history")
    assert ui.page.evaluate(width) > 1800
    ui.show("settings")  # forms and text keep their readable width
    assert ui.page.evaluate(width) < 1300
