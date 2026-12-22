"""Saving is refused while something is on screen that would fail during the outage.

The message, the marked entry and "nothing was sent, nothing was lost" belong together: a
refusal that empties the form, or names the wrong entry, is as bad as none.
"""

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from ui_configs import OTHER_PRIVATE_KEY, base, pve
from ui_page import OLD


def gap(number: str, what: str):
    """Behaviour the 4.7 interface does not have yet; the redesign has to bring it."""
    return pytest.mark.xfail(OLD, strict=True, reason=f"{number}: {what}")


# --- the cases ------------------------------------------------------------------------------
def _new_target(ui, name="nas02", **fields):
    card = ui.add_entry("target")
    return card.set_all(h_type="ssh", h_name=name, h_ssh_host="192.0.2.50", h_ssh_user="ups",
                        **fields)


def _new_host_without_secret(ui):
    return ui.add_entry("target").set_all(
        h_name="pve09", h_url="https://192.0.2.29:8006", h_token_id="ups@pve!shutdown")


def _key_not_confirmed(ui):
    card = _new_target(ui)
    return card.set("h_ssh_paste", OTHER_PRIVATE_KEY)


# message -> (what the operator did, the name the message calls the entry by).
# None = the entry has no name and is called by its position.
CASES = {
    "save.needHostName": (lambda ui: ui.card("target", "host1").set("h_name", ""), None),
    "save.needHostUrl": (lambda ui: ui.card("target", "host1").set("h_url", ""), "pve01"),
    "save.needHostToken": (lambda ui: ui.card("target", "host2").set("h_token_id", " "), "backup"),
    "save.needHostSecret": (_new_host_without_secret, "pve09"),
    "save.needSshHost": (lambda ui: ui.card("target", "host3").set("h_ssh_host", ""), "nas01"),
    "save.needSshUser": (lambda ui: ui.card("target", "host3").set("h_ssh_user", ""), "nas01"),
    "save.needSshKey": (_new_target, "nas02"),
    "save.needSshPw": (lambda ui: ui.card("target", "host3").set("h_ssh_auth", "password"), "nas01"),
    "save.needSshCmd": (lambda ui: ui.card("target", "host3").set("h_ssh_preset", "custom"), "nas01"),
    "save.needSshHostKey": (_key_not_confirmed, "nas02"),
    "save.needUps": (lambda ui: ui.card("ups", "ups1").set_all(u_name="", u_host=""), None),
    "save.needUpsHost": (lambda ui: ui.card("ups", "ups3").set("u_host", ""), "UPS-C"),
    "save.needUpsName": (lambda ui: ui.card("ups", "ups2").set("u_ups_name", ""), "UPS-B"),
    "save.needWebhookUrl": (lambda ui: ui.card("webhook", "webhook1").set("w_url", ""), "Chat"),
}


def assert_refused(ui, appliance, expected, message=None):
    """Save, and check everything a refusal promises. ``expected``: the marked entries."""
    stored, before = appliance.stored(), ui.form_state()
    saved = ui.save()
    assert saved.payload is None, "an incomplete configuration was sent"
    assert not saved.ok and saved.message
    if message:
        assert message in saved.message
    assert ui.invalid_entries() == expected
    assert ui.form_state() == before, "an input was lost"
    assert appliance.stored() == stored
    return saved


def _expected_text(ui, key):
    who = CASES[key][1] or ui.t("save.cardNo", n=1)
    return ui.t(key, who=who)


@pytest.mark.parametrize("key", CASES)
def test_an_entry_that_cannot_work_is_not_saved(key, open_ui, appliance):
    ui = open_ui(base()).open_settings()
    card = CASES[key][0](ui)
    assert_refused(ui, appliance, [(card.kind, card.id)], _expected_text(ui, key))
    assert ui.entry_is_open(card)


@pytest.mark.parametrize("lang", ["de", "it"])
def test_every_refusal_is_explained_in_the_language_of_the_page(lang, open_ui):
    ui = open_ui(base(), lang=lang)
    for key, (act, _) in CASES.items():
        ui.open_settings()
        act(ui)
        saved = ui.save()
        assert saved.payload is None and _expected_text(ui, key) in saved.message, key
        ui.goto()  # a fresh form for the next one


def test_a_sudo_password_is_as_necessary_as_a_login_password(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    ui.card("target", "host3").set("h_ssh_sudo", "password")
    assert_refused(ui, appliance, [("target", "host3")], ui.t("save.needSshPw", who="nas01"))
    ui.card("target", "host3").set("h_ssh_pw", "typed")
    ui.payload()
    assert appliance.stored()["hosts"][2]["password"] == "typed"


def test_a_key_that_is_no_key_is_refused_by_the_server_and_stays_in_the_field(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    ui.expect_http_errors = True
    ui.card("target", "host3").set("h_ssh_paste", "not a key")
    stored, before = appliance.stored(), ui.form_state()
    saved = ui.save()
    if saved.ok:  # whatever the server makes of it, the working key must not be gone
        assert appliance.stored()["hosts"][2]["private_key"] == stored["hosts"][2]["private_key"]
    else:
        assert ui.form_state() == before and appliance.stored() == stored


def test_all_faulty_entries_are_marked_and_the_first_one_is_shown(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    ui.card("webhook", "webhook1").set("w_url", "")
    ui.card("ups", "ups2").set("u_ups_name", "")
    ui.card("target", "host2").set("h_url", "")
    ui.card("target", "host1").set("h_token_id", "")
    before = ui.form_state()

    saved = ui.save()

    assert saved.payload is None
    assert sorted(ui.invalid_entries()) == sorted(
        [("target", "host1"), ("target", "host2"), ("ups", "ups2"), ("webhook", "webhook1")])
    # The message and the entry on screen are about the same one.
    assert ui.t("save.needHostToken", who="pve01") in saved.message
    assert ui.entry_is_open(ui.card("target", "host1"))
    assert ui.form_state() == before

    # Fixing one at a time clears its mark and moves on to the next.
    ui.card("target", "host1").set("h_token_id", "a@pve!b")
    assert ui.t("save.needHostUrl", who="backup") in ui.save().message
    assert ("target", "host1") not in ui.invalid_entries()


# --- what must NOT be refused --------------------------------------------------------------------
def test_switched_off_entries_may_be_incomplete(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    ui.card("target", "host1").set_all(h_enabled=False, h_url="", h_token_id="")
    ui.card("target", "host3").set_all(h_enabled=False, h_ssh_host="", h_ssh_user="")
    ui.card("webhook", "webhook1").set_all(w_enabled=False, w_url="")
    ui.add_entry("target").set_all(h_name="later", h_enabled=False)
    ui.add_entry("webhook").set("w_name", "draft")
    ui.add_entry("email").set("m_name", "draft")
    ui.payload()
    stored = appliance.stored()
    assert [h["name"] for h in stored["hosts"]] == ["pve01", "backup", "nas01", "later"]
    assert [w["name"] for w in stored["notifications"]["webhooks"]] == ["Chat", "draft"]
    assert [m["name"] for m in stored["notifications"]["email"]] == ["Ops", "draft"]
    assert ui.invalid_entries() == []


def test_switched_off_does_not_excuse_a_missing_name(open_ui, appliance):
    # A nameless target would be dropped on save, its token with it.
    ui = open_ui(base()).open_settings()
    ui.card("target", "host1").set_all(h_enabled=False, h_name="")
    assert_refused(ui, appliance, [("target", "host1")],
                   ui.t("save.needHostName", who=ui.t("save.cardNo", n=1)))


def test_an_empty_secret_field_of_a_stored_entry_is_no_fault(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    ui.card("target", "host1").set("h_order", "3")
    ui.payload()
    assert appliance.stored()["hosts"][0]["token_secret"] == "token-1"


def test_an_address_alone_is_enough_for_a_ups(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    ui.card("ups", "ups3").set("u_name", "")
    ui.payload()
    assert appliance.stored()["ups"][2]["host"] == "192.0.2.11"


def test_a_new_ups_without_any_input_is_refused_rather_than_dropped(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    card = ui.add_entry("ups")
    assert_refused(ui, appliance, [("ups", card.id)],
                   ui.t("save.needUps", who=ui.t("save.cardNo", n=4)))


# --- known gaps ------------------------------------------------------------------------------------
@gap("L1", "an active e-mail target that cannot send is saved without a word")
@pytest.mark.parametrize("field", ["m_host", "m_sender", "m_to"])
def test_an_active_email_target_that_cannot_send_is_refused(field, open_ui, appliance):
    ui = open_ui(base()).open_settings()
    ui.card("email", "email1").set(field, "")
    saved = assert_refused(ui, appliance, [("email", "email1")])
    assert "Ops" in saved.message


@gap("L2", "an e-mail entry without name and server vanishes on save")
def test_an_email_entry_with_input_is_never_dropped(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    card = ui.add_entry("email").set("m_to", "night@example.com")
    assert_refused(ui, appliance, [("email", card.id)])


@gap("L3", "leaving the settings throws unsaved changes away")
def test_leaving_the_settings_keeps_unsaved_changes(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    ui.set("th_on_battery_seconds", "444")
    ui.card("target", "host1").set_all(h_name="renamed", h_token_secret="typed")
    new = ui.add_entry("webhook").set("w_name", "new one")
    before = ui.form_state()
    ui.show("dashboard")
    ui.open_settings()
    assert ui.form_state() == before
    ui.payload()
    stored = appliance.stored()
    assert stored["thresholds"]["on_battery_seconds"] == 444
    assert stored["hosts"][0]["token_secret"] == "typed"
    assert stored["notifications"]["webhooks"][1]["id"] == new.id


# (entry or None, control, value the server would replace by the default)
OUT_OF_RANGE = {
    "settings": [
        (None, "th_on_battery_seconds", "0"), (None, "th_on_battery_seconds", "86401"),
        (None, "th_runtime_below_minutes", "1441"),
        (None, "th_charge_below_percent", "150"), (None, "th_charge_below_percent", "-1"),
        (None, "th_poll_interval_normal_s", "3601"), (None, "th_poll_interval_battery_s", "301"),
        (None, "th_unreachable_alarm_after_polls", "1001"),
        (None, "th_comm_loss_shutdown_after_min", "0"),
        (None, "th_host_shutdown_timeout_s", "901"), (None, "th_rearm_after_mains_min", "1441"),
        (None, "th_cluster_prep_timeout_s", "4"),
        (None, "th_cluster_guest_shutdown_timeout_s", "3601"),
        (None, "th_cluster_guest_force_after_s", "0"),
        (None, "selftest_hour", "24"), (None, "hist_retention_days", "999"),
    ],
    "entries": [
        (("ups", "ups1"), "u_port", "70000"), (("ups", "ups1"), "u_timeout", "0.1"),
        (("ups", "ups1"), "u_retries", "11"), (("ups", "ups1"), "o_obs", "0"),
        (("ups", "ups1"), "o_rbm", "1441"), (("ups", "ups1"), "o_cbp", "150"),
        (("ups", "ups1"), "o_clm", "0"), (("ups", "ups2"), "u_poff_delay", "10"),
        (("ups", "ups3"), "u_timeout", "61"), (("target", "host3"), "h_ssh_port", "70000"),
        # Refused by the server instead of corrected: told, but only afterwards.
        (("email", "email1"), "m_port", "70000"),
    ],
}


def _cluster_base():
    return base(hosts=[pve(1, cluster=True, cluster_guest_stop=True), *base()["hosts"][1:]])


@gap("L4", "a value outside its range is replaced by the default and called saved")
@pytest.mark.parametrize("where", OUT_OF_RANGE)
def test_a_value_outside_its_range_is_named_before_saving(where, open_ui, appliance):
    ui = open_ui(_cluster_base()).open_settings()
    ui.expect_http_errors = OLD
    stored, wrong = appliance.stored(), []
    for entry, control, value in OUT_OF_RANGE[where]:
        place = ui.card(*entry) if entry else ui
        good = place.value(control)
        place.set(control, value)
        saved = ui.save()
        marked = ui.invalid_entries() if entry else ui.invalid_settings()
        if saved.payload is not None or saved.ok or not saved.message:
            wrong.append(f"{control}={value} was sent")
            break  # the form is another one now
        if marked != ([entry] if entry else [control]):
            wrong.append(f"{control}={value} marked {marked}")
        if place.value(control) != value:
            wrong.append(f"{control}={value} is gone from the field")
        place.set(control, good)
    assert not wrong, "\n".join(wrong)
    assert appliance.stored() == stored
    ui.payload()  # everything put back: nothing stands in the way any more


# The other half of L4: a check that is stricter than the server would lock out settings
# that are in use. (control, stored under, lowest, highest)
LIMITS = [
    ("th_on_battery_seconds", "on_battery_seconds", 1, 86400),
    ("th_runtime_below_minutes", "runtime_below_minutes", 1, 1440),
    ("th_charge_below_percent", "charge_below_percent", 0, 100),
    ("th_poll_interval_normal_s", "poll_interval_normal_s", 1, 3600),
    ("th_poll_interval_battery_s", "poll_interval_battery_s", 1, 300),
    ("th_unreachable_alarm_after_polls", "unreachable_alarm_after_polls", 1, 1000),
    ("th_comm_loss_shutdown_after_min", "comm_loss_shutdown_after_min", 1, 1440),
    ("th_host_shutdown_timeout_s", "host_shutdown_timeout_s", 1, 900),
    ("th_rearm_after_mains_min", "rearm_after_mains_min", 0, 1440),
    ("th_cluster_prep_timeout_s", "cluster_prep_timeout_s", 5, 1800),
    ("th_cluster_guest_shutdown_timeout_s", "cluster_guest_shutdown_timeout_s", 5, 3600),
    ("th_cluster_guest_force_after_s", "cluster_guest_force_after_s", 1, 3600),
]
UPS_LIMITS = [("o_obs", "on_battery_seconds", 1, 86400), ("o_rbm", "runtime_below_minutes", 1, 1440),
              ("o_cbp", "charge_below_percent", 0, 100),
              ("o_clm", "comm_loss_shutdown_after_min", 1, 1440)]


@pytest.mark.parametrize("end", [2, 3], ids=["lowest", "highest"])
def test_the_ends_of_every_range_can_be_saved(end, open_ui, appliance):
    ui = open_ui(_cluster_base()).open_settings()
    for limit in LIMITS:
        ui.set(limit[0], str(limit[end]))
    ups = ui.card("ups", "ups1")
    for limit in UPS_LIMITS:
        ups.set(limit[0], str(limit[end]))
    ups.set_all(u_port=("1", "65535")[end - 2], u_timeout=("0.5", "90")[end - 2],
                u_retries=("0", "10")[end - 2])
    ui.card("ups", "ups2").set("u_poff_delay", ("60", "3600")[end - 2])
    ui.set("selftest_hour", ("0", "23")[end - 2]).set("hist_retention_days", ("1", "365")[end - 2])
    ui.payload()
    stored = appliance.stored()
    assert {n: stored["thresholds"][n] for _, n, *_ in LIMITS} == {x[1]: x[end] for x in LIMITS}
    ups1 = stored["ups"][0]
    assert {n: ups1["overrides"][n] for _, n, *_ in UPS_LIMITS} == {x[1]: x[end] for x in UPS_LIMITS}
    assert (ups1["port"], ups1["timeout_s"], ups1["retries"]) == [(1, 0.5, 0), (65535, 90, 10)][end - 2]
    assert stored["ups"][1]["power_off"]["delay_s"] == (60, 3600)[end - 2]
    assert stored["selftest_hour"] == (0, 23)[end - 2]
    assert stored["history"]["retention_days"] == (1, 365)[end - 2]
