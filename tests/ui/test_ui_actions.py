"""Buttons that do something: they ask first where it hurts, and send what is on screen."""

import json

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from ui_configs import GUESTS, base, cluster, host_answer, pve, ups_answer

from app import cluster as cluster_mod
from app import db, history, main
from app.config import AppConfig


# --- the eight questions --------------------------------------------------------------------
def _import_file(ui):
    ui.open_settings()
    backup = json.dumps(base(dry_run=True)).encode()
    return lambda: ui.choose_file("importFile", "backup.json", backup)


def _update_file(ui):
    ui.open_settings()
    return lambda: ui.choose_file("updateFile", "pve-usv-9.9.9.tar.gz", b"package")


def _power_off_test(ui):
    card = ui.open_settings().card("ups", "ups2").click("u_poff_check")
    ui.wait_for(lambda: card.visible("u_poff_test"), "the test is offered")
    return lambda: card.click("u_poff_test")


def _new_key(ui):
    card = ui.open_settings().card("target", "host3")
    return lambda: card.click("h_ssh_gen")


def _clear_history(ui):
    ui.open_settings()
    return lambda: ui.click("hist_clear")


# question -> (what leads up to it and triggers it, the request it stands for)
QUESTIONS = {
    "confirm.testShutdown": (lambda ui: lambda: ui.click("testShutdownBtn"),
                             ("POST", "/api/test/shutdown")),
    "confirm.restoreCluster": (lambda ui: lambda: ui.click("restoreClusterBtn"),
                               ("POST", "/api/cluster/restore")),
    "confirm.clearLog": (lambda ui: lambda: ui.click("clearLogBtn"), ("DELETE", "/api/events")),
    "confirm.clearHistory": (_clear_history, ("DELETE", "/api/history")),
    "confirm.import": (_import_file, ("POST", "/api/config/import")),
    "confirm.update": (_update_file, ("POST", "/api/update/upload")),
    "confirm.powerOffTest": (_power_off_test, ("POST", "/api/test/ups/power-off")),
    "host.sshGenConfirm": (_new_key, ("POST", "/api/ssh/keygen")),
}
UPLOADED = {"ok": True, "job_id": "job-1", "package": "pve-usv-9.9.9.tar.gz",
            "package_version": "9.9.9", "running_version": main.__version__, "same_version": False}


def _disarmed_cluster(engine):
    engine.cluster_states["lab"] = cluster_mod.ClusterInfo(
        reachable=True, is_cluster=True, name="lab", nodes=["pve01"], nodes_online=1,
        ha_armed_state="disarmed", ceph_flags={"noout": True})


def _answer_everything(devices):
    devices.answer("/api/test/shutdown", {"ok": True, "message": "Test (dry-run): order pve01."})
    devices.answer("/api/cluster/restore", {"ok": True, "message": "Cluster lab restored."})
    devices.answer("/api/update/upload", UPLOADED)
    devices.answer("/api/test/ups/power-off/check", {
        "message": "Ready.", "commands": ["shutdown.return"], "test_available": True})
    devices.answer("/api/test/ups/power-off", {"ok": True, "message": "Stopped.", "stopped": True})
    devices.answer("/api/ssh/keygen", {"private_key": "@generated:r", "public_key": "ssh-ed25519 A",
                                       "fingerprint": "SHA256:x"})


@pytest.mark.parametrize("key", QUESTIONS)
def test_a_question_is_asked_and_no_means_no(key, open_ui, appliance, devices):
    lead_up, request = QUESTIONS[key]
    _answer_everything(devices)
    appliance.start(base())
    _disarmed_cluster(appliance.engine)
    db.log_event("kept", "a line of the log", db.INFO)
    ui = open_ui()
    action = lead_up(ui)
    stored = appliance.stored()

    assert ui.answer(False, action) == ui.t(key)
    ui.settle()
    assert ui.sent(*request) == 0
    assert appliance.stored() == stored
    assert any(e["event"] == "kept" for e in appliance.events())

    ui.answer(True, action)
    ui.wait_request(*request, 0)
    assert ui.sent(*request) == 1


def test_the_questions_are_translated(open_ui, appliance):
    appliance.start(base())
    for lang in ("de", "it"):
        ui = open_ui(lang=lang)
        assert ui.answer(False, lambda: ui.click("clearLogBtn")) == ui.t("confirm.clearLog")


def test_clearing_the_log_and_the_history_empties_them(open_ui, appliance):
    import time

    ui = open_ui(base())
    db.log_event("old line", "", db.INFO)
    history.write([("ups1", int(time.time()) - 60, "ONLINE", 0, 0, 40, 100, 20)])
    ui.answer(True, lambda: ui.click("clearLogBtn"))
    ui.wait_for(lambda: not any("old line" in e for e in ui.events()), "an empty log")
    assert not any(e["event"] == "old line" for e in appliance.events())
    ui.open_settings()
    ui.answer(True, lambda: ui.click("hist_clear"))
    ui.wait_for(lambda: history.info()["oldest"] is None, "an empty history")


def test_actions_report_what_came_of_them(open_ui, appliance, devices):
    ui = open_ui(base())
    ui.expect_http_errors = True
    devices.answer("/api/test/shutdown", {"ok": True, "message": "Test (dry-run): order pve01."})
    ui.answer(True, lambda: ui.click("testShutdownBtn"))
    ui.wait_for(lambda: "order pve01" in ui.fact("action"), "the result of the test")
    for ok, sign in ((True, "✓"), (False, "✗")):
        devices.answer("/api/selftest/run", {"ok": ok, "message": f"Self-test says {ok}."})
        ui.click("selftestBtn")
        ui.wait_for(lambda: f"says {ok}" in ui.fact("action"), "the result of the self-test")
        assert ui.fact("action").startswith(sign)
    devices.answer("/api/selftest/run", {"detail": "Not during an outage."}, status=409)
    ui.click("selftestBtn")
    ui.wait_for(lambda: "Not during an outage." in ui.fact("action"), "the refusal")
    ui.click("resetBtn")
    ui.wait_request("POST", "/api/reset", 0)


# --- test buttons send the form ----------------------------------------------------------------------
def test_every_test_button_sends_what_the_form_holds_now(open_ui, devices):
    devices.answer("/api/test/ups", ups_answer())
    devices.answer("/api/test/host", host_answer())
    devices.answer("/api/test/webhook", {"ok": True, "message": "HTTP 200."})
    devices.answer("/api/test/email", {"ok": True, "message": "Accepted."})
    devices.answer("/api/test/ups/power-off/check", {
        "message": "Ready.", "commands": [], "test_available": False})
    ui = open_ui(base()).open_settings()
    snmp = ui.card("ups", "ups1").set_all(u_host="192.0.2.77", u_community="typed", o_obs="50")
    nut = ui.card("ups", "ups2").set_all(u_ups_name="other", u_nut_pass="typed", u_poff_delay="90")
    api = ui.card("target", "host1").set_all(h_url="https://192.0.2.99:8006", h_token_secret="typed")
    ssh = ui.card("target", "host3").set_all(h_ssh_port="2200", h_ssh_user="typed")
    hook = ui.card("webhook", "webhook1").set_all(w_url="https://chat.example/typed",
                                                  w_auth_value="typed")
    mail = ui.card("email", "email1").set_all(m_to="typed@example.com", m_pass="typed")

    assert snmp.click("u_test").message() == ui.t("probe.ok", src="mains", batt="normal",
                                                  min=42, pct=97)
    nut.click("u_poff_check")
    ui.wait_for(lambda: nut.text("u_poff_msg") == "Ready.", "power-off check")
    assert not nut.visible("u_poff_test"), "offered although the UPS cannot do it"
    for card, button in ((api, "h_test"), (ssh, "h_test"), (hook, "w_test"), (mail, "m_test")):
        assert card.click(button).message().startswith("✓")

    sent = ui.payload()
    assert devices.sent("/api/test/ups") == [sent["ups"][0]]
    assert devices.sent("/api/test/ups/power-off/check") == [sent["ups"][1]]
    assert devices.sent("/api/test/host") == [sent["hosts"][0], sent["hosts"][2]]
    assert devices.sent("/api/test/webhook") == [sent["notifications"]["webhooks"][0]]
    assert devices.sent("/api/test/email") == [sent["notifications"]["email"][0]]


def test_a_failed_test_says_why(open_ui, devices):
    ui = open_ui(base()).open_settings()
    ui.expect_http_errors = True
    devices.answer("/api/test/ups", {**ups_answer(), "reachable": False, "error": "timeout",
                                     "probe": None})
    assert ui.card("ups", "ups1").click("u_test").message() == ui.t("probe.fail", err="timeout")
    devices.answer("/api/test/host", host_answer(ok=False, message="401 no such token."))
    assert "✗ 401 no such token." in ui.card("target", "host1").click("h_test").message()
    devices.answer("/api/test/webhook", {"detail": "No webhook URL configured."}, status=400)
    assert "No webhook URL configured." in ui.card("webhook", "webhook1").click("w_test").message()
    devices.answer("/api/test/email", {"ok": False, "message": "Relay denied."})
    assert "✗ Relay denied." in ui.card("email", "email1").click("m_test").message()


def test_a_cluster_check_that_found_trouble_opens_its_details(open_ui, devices):
    info = {"name": "lab", "reachable": True, "is_cluster": True, "ha_disarmed": False,
            "missing_privileges": ["Sys.Console"], "entries": [
                {"name": "/cluster/status", "status": "ok", "value": "3 nodes", "error": None},
                {"name": "/cluster/ha/status/current", "status": "denied", "value": "",
                 "error": "403"}]}
    devices.answer("/api/test/host", host_answer(cluster=info))
    ui = open_ui(cluster()).open_settings()
    card = ui.card("target", "host1").click("h_test")
    card.message()
    assert "/cluster/ha/status/current" in card.details()
    assert ui.t("cprobe.missingPrivs", list="Sys.Console") in card.details()


# --- backup --------------------------------------------------------------------------------------------
def test_an_exported_backup_can_be_imported_again(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    before = appliance.stored()
    name, content = ui.download("exportBtn")
    assert name.startswith("pve-usv-config-") and name.endswith(".json")
    data = json.loads(content)
    assert data["hosts"][0]["token_secret"] == "token-1", "a backup without secrets restores nothing"
    assert "ui_password_hash" not in data and "session_secret" not in data

    ui.card("target", "host1").set("h_name", "changed")
    ui.payload()
    ui.answer(True, lambda: ui.choose_file("importFile", name, content))
    ui.wait_for(lambda: ui.text("backupMsg") == ui.t("msg.imported"), "the import")
    assert appliance.stored() == before
    assert ui.card("target", "host1").value("h_name") == "pve01"


@pytest.mark.parametrize("name,content", [
    ("holiday.jpg", b"\xff\xd8\xff not json"),
    ("other.json", json.dumps({"hosts": [{"type": "toaster", "name": "x"}]}).encode()),
], ids=["not json", "not ours"])
def test_a_wrong_import_file_changes_nothing(name, content, open_ui, appliance):
    ui = open_ui(base()).open_settings()
    ui.expect_http_errors = True
    ui.set("th_on_battery_seconds", "123")
    stored, form = appliance.stored(), ui.form_state()
    ui.answer(True, lambda: ui.choose_file("importFile", name, content))
    ui.wait_for(lambda: ui.text("backupMsg").startswith("✗"), "the refusal")
    assert appliance.stored() == stored and ui.form_state() == form


# --- update -----------------------------------------------------------------------------------------------
def test_a_wrong_update_file_is_refused_with_the_reason(open_ui, devices):
    devices.answer("/api/update/upload", {"detail": "Not a release package."}, status=400)
    ui = open_ui(base()).open_settings()
    ui.expect_http_errors = True
    ui.answer(True, lambda: ui.choose_file("updateFile", "holiday.zip", b"PK"))
    ui.wait_for(lambda: "Not a release package." in ui.text("updateMsg"), "the refusal")


def test_an_update_is_followed_until_it_is_applied(open_ui, devices):
    devices.answer("/api/update/upload", {**UPLOADED, "same_version": True})
    ui = open_ui(base()).open_settings()
    ui.answer(True, lambda: ui.choose_file("updateFile", "pve-usv-9.9.9.tar.gz", b"package"))
    ui.wait_for(lambda: ui.t("upd.uploaded", v="9.9.9") in ui.text("updateMsg"), "the upload")
    assert ui.t("upd.sameVersion", v=main.__version__).strip() in ui.text("updateMsg")
    devices.answer("/api/update/status", {
        "version": "9.9.9", "deployment": "lxc", "last_job": "job-1", "pending": [],
        "log_tail": None, "agent_drainer": True,
        "result": {"job_id": "job-1", "ok": True, "message": "Update applied.", "ts": None,
                   "version_before": "4.7.0", "version_after": "9.9.9"},
    }, method="GET")
    ui.wait_for(lambda: ui.text("updateMsg") == ui.t("upd.applied", v="9.9.9"), "the result")
    assert "4.7.0" in ui.text("upd_result") and "9.9.9" in ui.text("upd_result")


# --- password ---------------------------------------------------------------------------------------------
def test_the_password_is_changed_only_with_the_current_one(open_ui, appliance):
    ui = open_ui(base(), password_hash=main.pwd_ctx.hash("current")).open_settings()
    ui.expect_http_errors = True

    def change(current, new):
        ui.set("cur_pw", current).set("chg_pw", new)
        n = ui.sent("POST", "/api/password")
        ui.click("changePwBtn")
        ui.wait_request("POST", "/api/password", n)

    def works(password):
        return main.pwd_ctx.verify(password, appliance.cfg.ui_password_hash)

    change("wrong", "next-password")
    ui.wait_for(lambda: "Current password is wrong" in ui.text("pwMsg"), "the refusal")
    assert works("current")
    change("current", "next-password")
    ui.wait_for(lambda: ui.text("pwMsg") == ui.t("msg.pwChanged"), "the change")
    assert works("next-password") and not works("current")
    assert ui.value("cur_pw") == "" and ui.value("chg_pw") == ""
    # The session stays valid, and saving does not bring the old password back.
    ui.payload()
    assert works("next-password")


# --- saving goes wrong ---------------------------------------------------------------------------------------
def test_a_refusal_by_the_server_is_shown_and_loses_nothing(open_ui, appliance, monkeypatch):
    ui = open_ui(base()).open_settings()
    ui.expect_http_errors = True
    ui.card("target", "host1").set_all(h_name="renamed", h_token_secret="typed")
    ui.set("th_on_battery_seconds", "123")
    stored, form = appliance.stored(), ui.form_state()
    # The form does not let a real site conflict through; the server has to refuse it anyway.
    monkeypatch.setattr(AppConfig, "site_failover_conflicts", lambda self: ["the sites conflict"])
    saved = ui.save()
    assert not saved.ok and "the sites conflict" in saved.message
    assert appliance.stored() == stored and ui.form_state() == form
    monkeypatch.undo()


def test_a_session_that_ran_out_while_typing_loses_nothing(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    ui.expect_http_errors = True
    ui.card("target", "host1").set("h_token_secret", "typed")
    new = ui.add_entry("webhook").set("w_name", "new one")
    stored, form = appliance.stored(), ui.form_state()
    context = ui.page.context
    cookies = context.cookies()
    context.clear_cookies()

    saved = ui.save()
    assert not saved.ok and saved.message
    assert appliance.stored() == stored and ui.form_state() == form

    context.add_cookies(cookies)  # signed in again, in another tab
    ui.payload()
    assert appliance.stored()["hosts"][0]["token_secret"] == "typed"
    assert appliance.stored()["notifications"]["webhooks"][1]["id"] == new.id


def test_a_guest_list_that_cannot_be_read_says_so(open_ui, devices):
    ui = open_ui(base(hosts=[pve(1, cluster=True, cluster_guest_stop=True)])).open_settings()
    ui.expect_http_errors = True
    devices.answer("/api/cluster/guests", {**GUESTS, "ok": False, "guests": [], "message": ""})
    ui.click("ap_reload")
    ui.wait_for(lambda: ui.text("ap_self_state") == ui.t("appl.failed"), "the failure")
    devices.answer("/api/cluster/guests", {"detail": "Invalid host settings"}, status=400)
    ui.click("ap_reload")
    ui.wait_for(lambda: "Invalid host settings" in ui.text("ap_self_state"), "the refusal")


# --- looking for a new release ---------------------------------------------------------------
RELEASES = "https://github.com/ffind-dev/pve-ups/releases"


def _found(available=None, error=None):
    return {"available": available, "latest": available or "4.7.0", "error": error,
            "checked_at": 1_790_000_000,
            "url": f"{RELEASES}/tag/v{available}" if available else RELEASES}


@pytest.mark.parametrize("lang", ["en", "de", "it"])
@pytest.mark.parametrize("deployment", ["lxc", "docker"])
@pytest.mark.parametrize("answer, state, key, link", [
    (_found("4.99.0"), "news", "app.update", RELEASES + "/tag/v4.99.0"),
    (_found(), "ok", "msg.upd_current", None),
    (_found(error="no connection (ConnectError)"), "hint", "msg.upd_check_failed", RELEASES),
])
def test_the_button_says_what_it_found(
        answer, state, key, link, lang, deployment, open_ui, appliance, devices):
    if deployment == "docker":
        appliance.docker()
    ui = open_ui(base(), lang=lang).open_settings()
    ui.page.evaluate("showPage('system')")
    msg = ui.page.locator("#updCheckMsg")
    assert not msg.is_visible(), "nothing is claimed before the first look"
    assert devices.sent("/api/update/check") == [], "opening the page asks nobody"
    devices.answer("/api/update/check", answer)
    ui.page.locator("#updCheckBtn").click()
    ui.wait_for(lambda: msg.get_attribute("data-state") == state, "the answer")
    start = ui.page.evaluate("k => t(k, {version: '4.99.0', time: '', err: ''})", key)
    assert start.strip() in msg.inner_text()
    links = msg.locator("a")
    assert links.count() == (1 if link else 0)
    if link:
        assert links.get_attribute("href") == link
        assert (links.get_attribute("target"), links.get_attribute("rel")) == ("_blank", "noopener")
    assert ui.page.locator("#updCheckBtn").is_enabled()
    assert not ui.page.locator("#discardBtn").is_visible(), "looking is no change to save"


def test_a_new_release_is_named_quietly_and_only_after_signing_in(open_ui, appliance, monkeypatch):
    ui = open_ui(base())
    note, fact = ui.page.locator("#updateNote"), ui.page.locator('[data-fact="update"]')
    assert not note.is_visible() and fact.count() == 0
    monkeypatch.setattr(main.release_check, "_latest", (4, 99, 0))
    ui.goto()
    fact_any = ui.page.locator("[data-fact]")
    fact_any.first.wait_for()
    assert not note.is_visible() and fact.count() == 0, "only with the daily check on"
    monkeypatch.setattr(main.engine.cfg, "update_check", True)
    ui.goto()
    note.wait_for()
    for link in (note, fact.locator("a")):
        assert link.get_attribute("href") == RELEASES + "/tag/v4.99.0"
        assert link.get_attribute("rel") == "noopener"
    assert "4.99.0" in note.inner_text() and "4.99.0" in fact.inner_text()
    banners = ui.page.locator(".banner:visible").all_inner_texts()
    assert not [b for b in banners if "4.99.0" in b], "no banner for this"
    signed_out = open_ui(login=False)
    signed_out.page.locator("#login").wait_for()
    assert not signed_out.page.locator("#updateNote").is_visible()
