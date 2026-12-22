"""What one field of the settings does to another.

Each of these rules exists because a shutdown went wrong, or would have, without it: a
port that stays on 8006 for a Backup Server, a guest list that forgets which container the
appliance itself runs in, a target that is quietly fed by nobody.
"""

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from ui_configs import (
    GUESTS,
    HOST_KEY,
    OTHER_HOST_KEY,
    OTHER_PRIVATE_KEY,
    PRIVATE_KEY,
    base,
    cluster,
    host_answer,
    pve,
)
from ui_page import PLACEHOLDER, defect

# --- target type ----------------------------------------------------------------------------
def test_the_target_type_decides_which_fields_there_are(open_ui):
    ui = open_ui(base()).open_settings()
    card = ui.card("target", "host1")
    api, ssh = ("h_url", "h_token_id", "h_token_secret", "h_verify"), ("h_ssh_host", "h_ssh_user")

    def shown():
        return ([card.visible(c) for c in api], [card.visible(c) for c in ssh],
                card.visible("h_cluster"))

    assert shown() == ([True] * 4, [False] * 2, True)
    card.set("h_type", "ssh")
    assert shown() == ([False] * 4, [True] * 2, False)
    card.set("h_type", "pbs")
    assert shown() == ([True] * 4, [False] * 2, False)
    # Back again: everything typed is still there.
    card.set("h_type", "pve")
    assert shown() == ([True] * 4, [False] * 2, True)
    assert card.value("h_url") == "https://192.0.2.21:8006"
    assert card.value("h_token_id") == "ups@pve!shutdown"


def test_the_default_api_port_follows_the_type_but_a_chosen_one_stays(open_ui):
    ui = open_ui(base()).open_settings()
    card = ui.card("target", "host1")
    card.set("h_type", "pbs")
    assert card.value("h_url") == "https://192.0.2.21:8007"
    card.set("h_type", "pve")
    assert card.value("h_url") == "https://192.0.2.21:8006"
    card.set("h_url", "https://192.0.2.21:8443").set("h_type", "pbs")
    assert card.value("h_url") == "https://192.0.2.21:8443"


def test_a_target_can_be_moved_to_another_type(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    ui.card("target", "host2").set_all(h_type="pve", h_token_secret="new-token")
    ui.payload()
    host = appliance.stored()["hosts"][1]
    assert (host["type"], host["api_url"], host["token_secret"]) == (
        "pve", "https://192.0.2.22:8006", "new-token")


@defect("a type change drops the stored token although the field says 'unchanged'")
def test_a_type_change_never_empties_a_stored_token_silently(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    ui.card("target", "host1").set("h_type", "pbs")
    saved = ui.save()
    assert not saved.ok or appliance.stored()["hosts"][0]["token_secret"] == "token-1"


# --- this host --------------------------------------------------------------------------------
def test_a_backup_server_never_carries_an_lxc_appliance(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    card = ui.card("target", "host1").set("h_this", True)
    card.set("h_type", "pbs")
    assert not card.visible("h_this")
    # Cleared, not only hidden: the hidden tick would be sent all the same.
    card.set("h_token_secret", "new-token")
    assert ui.payload()["hosts"][0]["this_host"] is False
    assert appliance.stored()["hosts"][0]["this_host"] is False


def test_in_docker_the_appliance_may_run_on_the_backup_server(open_ui, appliance):
    appliance.docker()
    ui = open_ui(base()).open_settings()
    ui.card("target", "host2").set("h_this", True)
    ui.payload()
    assert appliance.stored()["hosts"][1]["this_host"] is True


def test_the_last_host_has_no_stage_but_keeps_its_number(open_ui):
    ui = open_ui(base()).open_settings()
    card = ui.card("target", "host1").set("h_order", "4")
    card.set("h_this", True)
    assert not card.visible("h_order")
    assert ui.payload()["hosts"][0]["order"] == 4
    card = ui.card("target", "host1")
    assert not card.visible("h_order")
    card.set("h_this", False)
    assert card.visible("h_order") and card.value("h_order") == "4"


def test_the_sequence_shows_what_the_engine_will_do(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    ui.card("target", "host1").set("h_this", True)
    ui.card("target", "host2").set("h_order", "2")

    def shown():
        text = ui.text("shutdownSeq")
        return sorted((n for n in ("pve01", "backup", "nas01") if n in text), key=text.index)

    assert shown() == ["nas01", "backup", "pve01"]
    ui.payload()
    assert [h.name for h in appliance.cfg.ordered_hosts()] == shown()
    ui.card("target", "host2").set("h_enabled", False)
    assert shown() == ["nas01", "pve01"]


# --- cluster ------------------------------------------------------------------------------------
def test_cluster_options_appear_with_the_membership(open_ui):
    ui = open_ui(base()).open_settings()
    card = ui.card("target", "host1")
    inner = ("h_site", "h_cluster_shutdown_all", "h_cluster_ha_disarm", "h_cluster_guest_stop",
             "h_cluster_ceph")
    assert not any(card.visible(c) for c in inner)
    assert not ui.visible("th_cluster_prep_timeout_s") and not ui.visible("ap_self_pick")
    card.set("h_cluster", True)
    assert all(card.visible(c) for c in inner)
    assert ui.visible("th_cluster_prep_timeout_s")
    # Which guest is ours only matters once guests are stopped.
    assert not ui.visible("ap_self_pick")
    card.set("h_cluster_guest_stop", True)
    assert ui.visible("ap_self_pick")
    card.set("h_cluster", False)
    assert not ui.visible("th_cluster_prep_timeout_s") and not ui.visible("ap_self_pick")


@pytest.mark.parametrize("own", [False, True])
def test_ceph_includes_the_guest_stop_without_overwriting_it(own, open_ui, appliance):
    ui = open_ui(cluster(cluster_guest_stop=own)).open_settings()
    card = ui.card("target", "host1").set("h_cluster_ceph", True)
    assert card.checked("h_cluster_guest_stop") and not card.enabled("h_cluster_guest_stop")

    sent = ui.payload()["hosts"][0]
    assert (sent["cluster_ceph"], sent["cluster_guest_stop"]) == (True, own)
    assert appliance.stored()["hosts"][0]["cluster_guest_stop"] is own

    # Still so after the form was drawn again, and undone together with Ceph.
    card = ui.card("target", "host1")
    assert card.checked("h_cluster_guest_stop") and not card.enabled("h_cluster_guest_stop")
    card.set("h_cluster_ceph", False)
    assert card.checked("h_cluster_guest_stop") is own and card.enabled("h_cluster_guest_stop")
    assert ui.payload()["hosts"][0]["cluster_guest_stop"] is own


def test_two_sites_switch_the_failover_on(open_ui, appliance):
    ui = open_ui(cluster(cluster_guest_stop=True)).open_settings()
    one, two, three = (ui.card("target", f"host{n}") for n in (1, 2, 3))
    one.set("h_site", "Room A")
    assert one.enabled("h_cluster_shutdown_all") and ui.enabled("ap_self_pick")
    assert ui.t("host.siteOne") in one.text("h_sitestate")

    two.set("h_site", "Room B")
    for card in (one, two, three):
        assert not card.enabled("h_cluster_shutdown_all")
        assert "Room A (pve01) · Room B (pve02)" in card.text("h_sitestate")
        assert ui.t("host.siteUnsited", nodes="pve03") in card.text("h_sitestate")
    # The appliance has to run outside the cluster then, and no node may claim to carry it.
    assert ui.value("ap_self_pick") == "external" and not ui.enabled("ap_self_pick")
    assert not one.enabled("h_this") and three.enabled("h_this")

    sent = ui.payload()
    assert sent["appliance"] == {"self_vmid": None, "self_node": "", "self_external": True}
    stored = appliance.stored()
    assert [h["cluster_site"] for h in stored["hosts"]] == ["Room A", "Room B", ""]
    assert stored["appliance"]["self_external"] is True

    # One site left: back to normal.
    ui.card("target", "host2").set("h_site", "Room A")
    assert ui.card("target", "host1").enabled("h_cluster_shutdown_all")
    assert ui.enabled("ap_self_pick")


def test_a_disabled_node_does_not_make_a_second_site(open_ui):
    ui = open_ui(cluster()).open_settings()
    ui.card("target", "host1").set("h_site", "Room A")
    ui.card("target", "host2").set("h_enabled", False).set("h_site", "Room B")
    assert ui.card("target", "host1").enabled("h_cluster_shutdown_all")


@defect("typing the second node's site counts half-typed names as another site and "
        "switches the appliance to 'outside the cluster' for good")
def test_typing_the_same_site_twice_leaves_the_appliance_alone(open_ui, appliance):
    ui = open_ui(own_guest()).open_settings()
    for n in (1, 2):
        ui.card("target", f"host{n}").type_into("h_site", "Room A")
    ui.payload()
    assert appliance.stored()["appliance"] == {
        "self_vmid": 950, "self_node": "pve02", "self_external": False}


# --- the appliance's own guest ------------------------------------------------------------------
def own_guest():
    cfg = cluster(cluster_guest_stop=True)
    cfg["appliance"] = {"self_vmid": 950, "self_node": "pve02"}
    return cfg


def test_this_host_follows_the_chosen_guest(open_ui, appliance, devices):
    devices.answer("/api/cluster/guests", GUESTS)
    ui = open_ui(cluster(cluster_guest_stop=True)).open_settings()
    ui.click("ap_reload")
    ui.wait_for(lambda: "101" in ui.options("ap_self_pick"), "guest list")
    assert ui.t("appl.detected", guest="CT 950 pve-ups") in ui.text("ap_self_state")
    [asked] = devices.sent("/api/cluster/guests")
    assert asked["name"] == "pve01" and asked["token_secret"] == PLACEHOLDER

    def marked():
        return [i for i in ui.ids("target") if ui.card("target", i).checked("h_this")]

    assert marked() == []
    ui.set("ap_self_pick", "950")
    assert marked() == ["host2"] and ui.card("target", "host2").visible("h_thisderived")
    ui.set("ap_self_pick", "101")
    assert marked() == ["host1"]
    # Derived means derived: no card offers to contradict it.
    assert not any(ui.card("target", i).enabled("h_this") for i in ui.ids("target"))
    ui.payload()
    assert appliance.stored()["appliance"]["self_node"] == "pve01"
    assert [h["this_host"] for h in appliance.stored()["hosts"]] == [True, False, False]
    # "Outside" hands the switch back.
    ui.set("ap_self_pick", "external")
    assert ui.card("target", "host3").enabled("h_this")


def test_without_the_cluster_the_stored_guest_survives_a_save(open_ui, appliance, devices):
    devices.answer("/api/cluster/guests", {**GUESTS, "ok": False, "guests": [],
                                           "message": "The cluster did not answer."})
    ui = open_ui(own_guest()).open_settings()
    assert ui.value("ap_self_pick") == "950"
    ui.click("ap_reload")
    ui.wait_for(lambda: "did not answer" in ui.text("ap_self_state"), "refusal")
    ui.set("th_on_battery_seconds", "500")
    ui.payload()
    assert appliance.stored()["appliance"] == {
        "self_vmid": 950, "self_node": "pve02", "self_external": False}


def test_a_chosen_guest_that_is_gone_is_said_and_kept(open_ui, appliance, devices):
    devices.answer("/api/cluster/guests", {**GUESTS, "guests": GUESTS["guests"][:1]})
    ui = open_ui(own_guest()).open_settings()
    ui.click("ap_reload")
    ui.wait_for(lambda: "101" in ui.options("ap_self_pick"), "guest list")
    assert ui.value("ap_self_pick") == "950"
    assert ui.chosen("ap_self_pick") == ui.t("appl.pickMissing", vmid=950)
    ui.payload()
    assert appliance.stored()["appliance"]["self_node"] == "pve02"


@defect("a Backup Server or SSH target named like the appliance's node is marked as "
        "'this host' without the switch being on screen")
def test_only_a_pve_node_can_carry_the_guest(open_ui):
    cfg = own_guest()
    cfg["hosts"].append({**pve(4), "type": "pbs", "name": "pve02"})
    ui = open_ui(cfg).open_settings()
    assert ui.payload()["hosts"][3]["this_host"] is False


# --- UPS list and feeds ---------------------------------------------------------------------------
def test_targets_follow_the_ups_list(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    ui.card("ups", "ups1").set("u_name", "Rack left")
    for target in ui.ids("target"):
        assert ui.card("target", target).feed_names()[0] == "Rack left"
    assert ui.card("target", "host2").feeds() == {"ups1": True, "ups2": True, "ups3": False}

    new = ui.add_entry("ups").set_all(u_name="UPS-D", u_host="192.0.2.12")
    assert ui.card("target", "host1").feeds()[new.id] is False, "nobody assigned the new UPS"
    ui.card("target", "host1").set_feed(new.id, True)

    ui.card("ups", "ups1").remove()
    assert ui.card("target", "host2").feeds() == {"ups2": True, "ups3": False, new.id: False}
    ui.payload()
    assert [h["ups_ids"] for h in appliance.stored()["hosts"]] == [[new.id], ["ups2"], ["ups2"]]


def test_no_feed_ticked_is_explained_as_every_ups(open_ui):
    ui = open_ui(base()).open_settings()
    card = ui.card("target", "host1")
    assert not card.visible("h_feedsall")
    card.set_feed("ups1", False)
    assert card.visible("h_feedsall")
    card.set_feed("ups2", True)
    assert not card.visible("h_feedsall")
    # The same after losing the last feed with its UPS.
    ui.card("ups", "ups2").remove()
    assert ui.card("target", "host3").visible("h_feedsall")


def test_a_new_target_is_fed_by_every_ups(open_ui):
    ui = open_ui(base()).open_settings()
    assert ui.add_entry("target").feeds() == {"ups1": True, "ups2": True, "ups3": True}


def test_the_ups_source_decides_fields_and_port(open_ui, appliance):
    ui = open_ui(base()).open_settings()
    card = ui.card("ups", "ups1")

    def shown():
        return [card.visible(c) for c in ("u_community", "u_ups_name", "u_retries", "u_mib")]

    assert shown() == [True, False, True, True] and card.value("u_port") == "161"
    card.set("u_type", "nut")
    assert shown() == [False, True, False, False] and card.value("u_port") == "3493"
    card.set("u_type", "apcupsd")
    assert shown() == [False, False, False, False] and card.value("u_port") == "3551"
    card.set("u_port", "4000").set("u_type", "nut")
    assert card.value("u_port") == "4000"
    card.set("u_ups_name", "rack")
    ui.payload()
    ups = appliance.stored()["ups"][0]
    assert (ups["type"], ups["port"], ups["ups_name"], ups["host"]) == (
        "nut", 4000, "rack", "192.0.2.9")


def test_the_snmp_version_decides_which_credentials_are_asked_for(open_ui):
    ui = open_ui(base()).open_settings()
    card = ui.card("ups", "ups1")
    v3 = ("u_v3_user", "u_v3_auth_proto", "u_v3_auth_pass", "u_v3_priv_proto", "u_v3_priv_pass")
    assert card.visible("u_community") and not any(card.visible(c) for c in v3)
    card.set("u_version", "v3")
    assert not card.visible("u_community") and all(card.visible(c) for c in v3)


# --- channels -------------------------------------------------------------------------------------
def test_the_mail_port_follows_the_encryption_but_a_chosen_one_stays(open_ui):
    ui = open_ui(base()).open_settings()
    card = ui.card("email", "email1")
    seen = [card.value("m_port")]
    for tls in ("implicit", "none", "starttls"):
        seen.append(card.set("m_tls", tls).value("m_port"))
    assert seen == ["587", "465", "25", "587"]
    assert card.set("m_port", "2525").set("m_tls", "implicit").value("m_port") == "2525"


def test_only_a_custom_webhook_has_a_template(open_ui):
    ui = open_ui(base()).open_settings()
    card = ui.card("webhook", "webhook1")
    assert not card.visible("w_template") and not card.visible("w_content_type")
    card.set("w_format", "custom")
    assert card.visible("w_template") and card.visible("w_content_type")


# --- SSH --------------------------------------------------------------------------------------------
KEYGEN = {"private_key": "@generated:ref-1", "public_key": "ssh-ed25519 AAAAnew pve-ups-nas01",
          "fingerprint": "SHA256:new"}


def test_a_generated_key_is_sent_as_a_reference(open_ui, devices):
    devices.answer("/api/ssh/keygen", KEYGEN)
    ui = open_ui(base()).open_settings()
    card = ui.add_entry("target").set_all(h_type="ssh", h_name="nas02")
    card.click("h_ssh_gen")  # nothing stored yet, so nothing to ask
    ui.wait_for(lambda: "SHA256:new" in card.text("h_ssh_keystate"), "new key")
    assert devices.sent("/api/ssh/keygen") == [{"name": "nas02"}]
    # The line for the machine: locked down to exactly this command.
    assert card.value("h_ssh_ak") == \
        'restrict,command="systemctl poweroff" ssh-ed25519 AAAAnew pve-ups-nas01'
    card.set("h_ssh_sudo", "nopasswd")
    assert 'command="sudo -n systemctl poweroff"' in card.value("h_ssh_ak")
    devices.answer("/api/test/host", host_answer())
    card.click("h_test").message()
    assert devices.sent("/api/test/host")[0]["private_key"] == "@generated:ref-1"


def test_a_pasted_key_and_a_generated_one_replace_each_other(open_ui, appliance, devices):
    devices.answer("/api/ssh/keygen", KEYGEN)
    ui = open_ui(base()).open_settings()
    card = ui.card("target", "host3")
    assert ui.t("host.sshKeyStored") in card.text("h_ssh_keystate")
    assert ui.answer(True, lambda: card.click("h_ssh_gen")) == ui.t("host.sshGenConfirm")
    ui.wait_for(lambda: "SHA256:new" in card.text("h_ssh_keystate"), "new key")
    card.set("h_ssh_paste", OTHER_PRIVATE_KEY)
    assert ui.t("host.sshKeyPasted") in card.text("h_ssh_keystate")
    assert not card.value("h_ssh_ak"), "the public half of the generated key is still offered"
    ui.payload()
    assert appliance.stored()["hosts"][2]["private_key"].strip() == OTHER_PRIVATE_KEY.strip()

    card = ui.card("target", "host3").set("h_ssh_paste", PRIVATE_KEY)
    ui.answer(True, lambda: card.click("h_ssh_gen"))
    ui.wait_for(lambda: "SHA256:new" in card.text("h_ssh_keystate"), "new key")
    assert card.value("h_ssh_paste") == ""


def test_the_command_that_will_run_is_shown_in_full(open_ui):
    ui = open_ui(base()).open_settings()
    card = ui.card("target", "host3")
    assert card.text("h_ssh_cmdshow") == "systemctl poweroff" and not card.visible("h_ssh_cmd")
    card.set("h_ssh_preset", "windows")
    assert card.text("h_ssh_cmdshow") == "shutdown /s /t 0"
    card.set("h_ssh_preset", "custom").set("h_ssh_cmd", "/sbin/poweroff")
    card.set("h_ssh_sudo", "password")
    assert card.text("h_ssh_cmdshow") == "sudo -S -p '' /sbin/poweroff"
    assert card.visible("h_ssh_pw"), "sudo asks for a password nobody can enter"


def test_a_hard_power_off_is_warned_about(open_ui):
    ui = open_ui(base()).open_settings()
    card = ui.card("target", "host3").set("h_ssh_preset", "custom")
    for command, hard in {
        "/usr/sbin/poweroff": False, "poweroff -f": True, "systemctl poweroff --force": True,
        "echo o > /proc/sysrq-trigger": True, "ipmitool chassis power off": True,
        "shutdown -h now": False,
    }.items():
        assert card.set("h_ssh_cmd", command).visible("h_ssh_hard") is hard, command


def test_a_changed_host_key_is_shown_and_only_taken_over_on_request(open_ui, appliance, devices):
    ui = open_ui(base()).open_settings()
    card = ui.card("target", "host3")
    assert HOST_KEY[-12:] in card.text("h_ssh_hkstate") and not card.visible("h_ssh_hkaccept")
    devices.answer("/api/test/host", host_answer(
        ok=False, message="The host key changed.", node_state="unverified",
        host_key_offer=OTHER_HOST_KEY, host_key_fingerprint="SHA256:abc"))
    card.click("h_test")
    assert "The host key changed." in card.message()
    assert "SHA256:abc" in card.text("h_ssh_hkaccept")
    ui.payload()
    assert appliance.stored()["hosts"][2]["host_key"] == HOST_KEY, "accepted without a click"

    card = ui.card("target", "host3").click("h_test")
    card.message()
    card.click("h_ssh_hkaccept")
    assert OTHER_HOST_KEY[-12:] in card.text("h_ssh_hkstate")
    assert not card.visible("h_ssh_hkaccept")
    ui.payload()
    assert appliance.stored()["hosts"][2]["host_key"] == OTHER_HOST_KEY


def test_a_missing_host_key_is_said_before_saving(open_ui):
    ui = open_ui(base()).open_settings()
    card = ui.add_entry("target").set("h_type", "ssh")
    assert ui.t("host.sshHkNone") in card.text("h_ssh_hkstate")
