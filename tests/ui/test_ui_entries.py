"""Warnings on the settings entries, their secrets, and what identifies an entry.

A secret is stored under the id of its entry and never comes back to the browser. Both
halves can go wrong quietly: an empty field that wipes a token, or a new target that is
handed the id — and with it the token — of one that was just deleted.
"""

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from ui_configs import HOST_KEY, PRIVATE_KEY, PUBLIC_KEY, base, cluster, host_answer, pve, ups_answer
from ui_page import PLACEHOLDER

from app import notify


# --- warnings -------------------------------------------------------------------------------
def test_two_active_targets_behind_one_url_are_pointed_out(open_ui):
    ui = open_ui(base()).open_settings()
    one, two = ui.card("target", "host1"), ui.card("target", "host2")
    assert not one.visible("h_dupurl")
    two.set("h_url", "HTTPS://192.0.2.21:8006/")
    assert one.visible("h_dupurl") and two.visible("h_dupurl")
    two.set("h_enabled", False)
    assert not one.visible("h_dupurl") and not two.visible("h_dupurl")
    two.set("h_enabled", True)
    assert one.visible("h_dupurl")
    two.set("h_type", "ssh")  # has no URL, whatever the hidden field still holds
    assert not one.visible("h_dupurl")
    two.set("h_type", "pve")
    assert one.visible("h_dupurl")
    two.remove()
    assert not one.visible("h_dupurl")


def _wrong_node():
    return host_answer(node_state="wrong", node_check={
        "readable": True, "nodes": ["pve21"], "match": False, "suggestion": "pve21",
        "reason": ""})


def test_a_wrong_node_name_is_offered_not_replaced(open_ui, devices):
    devices.answer("/api/test/host", _wrong_node())
    ui = open_ui(base()).open_settings()
    card = ui.card("target", "host1").click("h_test")
    message = card.message()
    assert ui.t("nodest.wrong") in message and ui.t("host.nodeSuggest", node="pve21") in message
    assert card.value("h_name") == "pve01", "a typed name was rewritten"
    card.suggestion().click()
    assert card.value("h_name") == "pve21" and "pve21" in card.title()


def test_an_empty_node_name_is_filled_in(open_ui, devices):
    devices.answer("/api/test/host", _wrong_node())
    ui = open_ui(base()).open_settings()
    card = ui.card("target", "host1").set("h_name", "").click("h_test")
    assert ui.t("host.nodeFilled", node="pve21") in card.message()
    assert card.value("h_name") == "pve21"


def test_stopping_all_guests_for_a_part_of_the_nodes_is_warned_about(open_ui):
    ui = open_ui(cluster()).open_settings()
    card = ui.card("target", "host1").set("h_cluster_shutdown_all", False)
    assert not card.visible("h_unitwarn")
    card.set("h_cluster_guest_stop", True)
    assert card.visible("h_unitwarn")
    card.set("h_cluster_guest_stop", False).set("h_cluster_ceph", True)
    assert card.visible("h_unitwarn")
    card.set("h_cluster_shutdown_all", True)
    assert not card.visible("h_unitwarn")


def test_a_failed_notification_is_marked_on_its_entry_while_the_page_is_open(open_ui):
    ui = open_ui(base()).open_settings()
    hook, mail = ui.card("webhook", "webhook1"), ui.card("email", "email1")
    assert not hook.visible("w_deliv") and not mail.visible("m_deliv")
    notify.DELIVERY["webhook1"] = {"ok": False, "at": None, "error": "HTTP 403"}
    notify.MAIL_DELIVERY["email1"] = {"ok": False, "at": None, "error": "relay denied"}
    ui.next_status()
    assert hook.text("w_deliv") == ui.t("notif.lastFailed", err="HTTP 403")
    assert mail.text("m_deliv") == ui.t("notif.lastFailed", err="relay denied")
    notify.DELIVERY["webhook1"] = {"ok": True, "at": None, "error": None}
    ui.next_status()
    assert not hook.visible("w_deliv")


def test_a_threshold_this_ups_can_never_reach_is_pointed_out(open_ui, devices):
    devices.answer("/api/test/ups", ups_answer(
        ok_count=1, total=2, missing_triggers=["runtime", "charge"]))
    ui = open_ui(base()).open_settings()
    card = ui.card("ups", "ups1").click("u_test")
    assert card.message() == ui.t("probe.ok", src="mains", batt="normal", min=42, pct=97)
    wanted = ui.t("probe.missingTriggers",
                  list=ui.t("probe.trg.runtime") + ", " + ui.t("probe.trg.charge"))
    # On screen without a further click: it is the reason to look at the details.
    assert wanted in card.details()


def test_hints_follow_the_numbers_they_are_about(open_ui):
    ui = open_ui(cluster(cluster_guest_stop=True)).open_settings()
    ui.set("th_unreachable_alarm_after_polls", "4").set("th_poll_interval_normal_s", "20")
    assert ui.text("th_unreachable_hint") == ui.t("th.unreachableHint", polls=4, every=20, total=80)
    ui.set("th_cluster_prep_timeout_s", "70").set("th_cluster_guest_shutdown_timeout_s", "200")
    ui.set("th_host_shutdown_timeout_s", "40")
    assert ui.text("th_cluster_total_hint") == ui.t("th.clusterTotalHint", total=310)


# --- secrets ----------------------------------------------------------------------------------
def _all_secrets():
    return base(
        ups=[{"id": "ups1", "name": "UPS-A", "type": "snmp", "host": "192.0.2.9", "version": "v3",
              "community": "keep-community", "v3_user": "u", "v3_auth_pass": "keep-auth",
              "v3_priv_pass": "keep-priv"},
             {"id": "ups2", "name": "UPS-B", "type": "nut", "host": "192.0.2.10", "ups_name": "e",
              "username": "m", "password": "keep-nut"},
             {"id": "ups3", "name": "UPS-C", "type": "snmp", "host": "192.0.2.11",
              "community": "keep-other"}],
        hosts=[pve(1, token_secret="keep-token"),
               {"id": "host2", "name": "nas01", "type": "ssh", "host": "192.0.2.23",
                "username": "ups", "private_key": PRIVATE_KEY, "public_key": PUBLIC_KEY,
                "password": "keep-sudo", "sudo": "password", "host_key": HOST_KEY,
                "ups_ids": ["ups1"]}],
    )


# (kind, id, control, path of the payload)
SECRETS = [
    ("ups", "ups1", "u_v3_auth_pass", ("ups", 0, "v3_auth_pass")),
    ("ups", "ups1", "u_v3_priv_pass", ("ups", 0, "v3_priv_pass")),
    ("ups", "ups2", "u_nut_pass", ("ups", 1, "password")),
    ("ups", "ups3", "u_community", ("ups", 2, "community")),
    ("target", "host1", "h_token_secret", ("hosts", 0, "token_secret")),
    ("target", "host2", "h_ssh_paste", ("hosts", 1, "private_key")),
    ("target", "host2", "h_ssh_pw", ("hosts", 1, "password")),
    ("webhook", "webhook1", "w_auth_value", ("notifications", "webhooks", 0, "auth_header_value")),
    ("email", "email1", "m_pass", ("notifications", "email", 0, "password")),
]


def at(data, path):
    for step in path:
        data = data[step]
    return data


def test_an_empty_secret_field_means_unchanged(open_ui, appliance):
    ui = open_ui(_all_secrets()).open_settings()
    before = appliance.stored()
    for kind, entry, control, _ in SECRETS:
        field = ui.card(kind, entry).field(control)
        assert field.input_value() == "", control
        if control != "h_ssh_paste":  # says "stored on the appliance" next to it instead
            assert field.get_attribute("placeholder") == ui.t("cfg.unchanged"), control
    page = ui.page.content()
    for _, _, _, path in SECRETS:
        assert at(before, path) and at(before, path) not in page, f"{path} reached the browser"

    # Rename everything: the stored secret hangs on the id, not on what the entry is called.
    for kind, name in (("ups", "u_name"), ("target", "h_name"), ("webhook", "w_name"),
                       ("email", "m_name")):
        for entry in ui.ids(kind):
            ui.card(kind, entry).set(name, f"new {entry}")
    sent = ui.payload()
    after = appliance.stored()
    for *_, path in SECRETS:
        assert at(sent, path) == PLACEHOLDER, path
        assert at(after, path) == at(before, path), path
    # Behind SNMPv3 the community is not on screen, but switching back must find it.
    assert after["ups"][0]["community"] == "keep-community"


# --- identities ---------------------------------------------------------------------------------
NEW_ENTRY = {
    "ups": ({"u_name": "new", "u_host": "192.0.2.60"}, ("ups",), "community"),
    "target": ({"h_name": "pve60", "h_enabled": False}, ("hosts",), "token_secret"),
    "webhook": ({"w_name": "new", "w_url": "https://chat.example/x"},
                ("notifications", "webhooks"), "auth_header_value"),
    "email": ({"m_name": "new", "m_host": "mail2.example"}, ("notifications", "email"), "password"),
}


@pytest.mark.parametrize("kind", NEW_ENTRY)
def test_a_new_entry_never_inherits_the_secret_of_a_deleted_one(kind, open_ui, appliance):
    cfg = _all_secrets()
    cfg["ups"] = [{**cfg["ups"][2], "id": "ups1"}]
    cfg["hosts"] = cfg["hosts"][:1]
    ui = open_ui(cfg).open_settings()
    fields, path, secret = NEW_ENTRY[kind]
    [old] = ui.ids(kind)

    ui.card(kind, old).remove()
    assert ui.ids(kind) == []
    new = ui.add_entry(kind).set_all(**fields)
    assert new.id != old
    ui.payload()

    [stored] = at(appliance.stored(), path)
    assert stored["id"] == new.id
    # "public" is the default community, not what the deleted entry had stored.
    assert stored[secret] in ("", "public")


def test_several_new_entries_get_different_ids(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    made = [ui.add_entry("webhook").set("w_name", f"hook {n}").id for n in range(3)]
    assert len({*made, "webhook1"}) == 4
    ui.payload()
    assert [w["id"] for w in appliance.stored()["notifications"]["webhooks"]] == ["webhook1", *made]


def test_renaming_keeps_the_identity_and_shows_in_the_title(open_ui):
    ui = open_ui(base()).open_settings()
    fields = {"ups": "u_name", "target": "h_name", "webhook": "w_name", "email": "m_name"}
    before = {kind: ui.ids(kind) for kind in fields}
    for kind, name in fields.items():
        assert "renamed" in ui.card(kind, before[kind][0]).set(name, "renamed").title()
    ui.payload()
    assert {kind: ui.ids(kind) for kind in fields} == before
    for kind, name in fields.items():
        assert ui.card(kind, before[kind][0]).value(name) == "renamed"


def test_deleting_removes_exactly_the_chosen_entry(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    for kind, entry in (("ups", "ups3"), ("target", "host2"), ("webhook", "webhook1"),
                        ("email", "email1")):
        ui.card(kind, entry).remove()
    ui.payload()
    stored = appliance.stored()
    assert [u["id"] for u in stored["ups"]] == ["ups1", "ups2"]
    assert [h["id"] for h in stored["hosts"]] == ["host1", "host3"]
    assert stored["hosts"][0]["token_secret"] == "token-1"
    assert stored["notifications"] == {"webhooks": [], "email": []}
