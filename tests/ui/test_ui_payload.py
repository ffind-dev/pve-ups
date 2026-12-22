"""What the settings page sends: everything, unchanged unless the operator changed it.

The server builds the stored configuration from this payload alone, so a field the page
drops falls back to its default without a word — and most fields here decide whether and
when a machine is shut down.
"""

import copy
import json
import os
from pathlib import Path

import pytest
from pydantic import BaseModel

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from ui_configs import GUESTS, HOST_KEY, OTHER_HOST_KEY, OTHER_PRIVATE_KEY, base, host_answer, pve
from ui_page import PLACEHOLDER

from app.config import (
    ApcupsdConfig,
    AppConfig,
    EmailConfig,
    NutConfig,
    PbsHostConfig,
    PveHostConfig,
    SnmpConfig,
    SshHostConfig,
    WebhookConfig,
)

GOLDEN = Path(__file__).resolve().parent / "golden"
COMPAT = Path(__file__).resolve().parents[1] / "compat"
FIXTURES = sorted(p.stem for p in COMPAT.glob("*.yaml"))
REGEN = os.environ.get("PVE_USV_REGEN_GOLDEN") == "1"

# Fixtures the page rightly refuses to save as they are: what has to be marked, and why.
REFUSED = {
    # The first "dup" was written by hand without a token. It could never be shut down.
    "handwritten_odd": ([("target", "dup")], "save.needHostToken", "dup"),
}


def _golden(name: str, payload: dict) -> dict:
    path = GOLDEN / f"{name}.payload.json"
    if REGEN:
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    assert path.exists(), f"golden file missing: {path.name} (PVE_USV_REGEN_GOLDEN=1)"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", [n for n in FIXTURES if n not in REFUSED])
def test_saving_an_untouched_form_changes_nothing(name, open_ui, appliance):
    ui = open_ui(name).open_settings()
    before = appliance.stored()

    first = ui.payload()
    assert first == _golden(name, first)
    assert appliance.stored() == before

    # And again from the form drawn after the save: a fixed point, not a slow drift.
    assert ui.payload() == first
    assert appliance.stored() == before


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_an_unusable_older_entry_is_refused_not_repaired(name, open_ui, appliance):
    marked, key, who = REFUSED[name]
    ui = open_ui(name).open_settings()
    before = appliance.stored()

    saved = ui.save()

    assert saved.payload is None and not saved.ok
    assert ui.t(key, who=who) in saved.message
    assert ui.invalid_entries() == marked
    # Nobody had opened it: the refusal has to.
    assert ui.entry_is_open(ui.card(*marked[0]))
    assert appliance.stored() == before


# --- field probe --------------------------------------------------------------------------
def leaves(value, path=()) -> dict:
    """{path: value} of everything in a payload; lists of plain values count as one value."""
    if isinstance(value, dict):
        return {p: v for k, sub in value.items() for p, v in leaves(sub, (*path, k)).items()} \
            or {path: {}}
    if isinstance(value, list) and any(isinstance(v, dict) for v in value):
        return {p: v for i, sub in enumerate(value) for p, v in leaves(sub, (*path, i)).items()}
    return {path: value}


def model_fields(model, prefix="") -> set[str]:
    """Dotted names of every setting a model holds, nested blocks included."""
    out = set()
    for name, info in model.model_fields.items():
        kind = info.annotation
        if isinstance(kind, type) and issubclass(kind, BaseModel):
            out |= model_fields(kind, f"{prefix}{name}.")
        else:
            out.add(prefix + name)
    return out


class Probe:
    """One field: how it is changed, and what has to come out of it."""

    def __init__(self, control, enter, expect=None, *, secret=False, stored=None, do=None):
        self.control, self.enter, self.secret, self.do = control, enter, secret, do
        self.expect = enter if expect is None else expect
        self.stored = self.expect if stored is None else stored


def secret(control, value):
    return Probe(control, value, secret=True)


OVERRIDES = {
    "overrides.on_battery_seconds": Probe("o_obs", "120", 120),
    "overrides.runtime_below_minutes": Probe("o_rbm", "7", 7),
    "overrides.charge_below_percent": Probe("o_cbp", "42", 42),
    "overrides.on_battery_low": Probe("o_obl", "off", False),
    "overrides.comm_loss_shutdown_after_min": Probe("o_clm", "15", 15),
    "overrides.keep_shutdown_on_comm_loss": Probe("o_ksc", "on", True),
}
UPS_COMMON = {
    "name": Probe("u_name", "Rack 7"),
    "host": Probe("u_host", "192.0.2.77"),
    "port": Probe("u_port", "4161", 4161),
    "timeout_s": Probe("u_timeout", "4.5", 4.5),
    "nominal_power_w": Probe("u_nominal_w", "1500", 1500),
    **OVERRIDES,
}


def _confirm_host_key(ui, card, devices):
    """The host key cannot be typed: it is taken over from what the server presented."""
    devices.answer("/api/test/host", host_answer(
        ok=False, message="The host key changed.", node_state="unverified",
        host_key_offer=OTHER_HOST_KEY, host_key_fingerprint="SHA256:abc"))
    card.click("h_test")
    card.message()
    card.click("h_ssh_hkaccept")


HOST_COMMON = {
    "name": Probe("h_name", "renamed"),
    "order": Probe("h_order", "5", 5),
    "enabled": Probe("h_enabled", False),
    "ups_ids": Probe(None, None, ["ups1", "ups3"], do=lambda ui, card, _: card.set_feed("ups3", True)),
    "ups_policy": Probe("h_policy", "any"),
}
API_HOST = {
    "api_url": Probe("h_url", "https://192.0.2.99:8443"),
    "token_id": Probe("h_token_id", "other@pve!key"),
    "token_secret": secret("h_token_secret", "typed-token"),
    "verify_tls": Probe("h_verify", True),
}

# Per entry type: the model, the entry it is probed on, one probe per field — applied in
# this order, each on top of the ones before it — and the fields deliberately not in the
# form. A new model field belongs in one of the two, or the test below fails.
NOT_TYPED = {
    "id": "the stable identity, assigned once and never shown",
    "type": "chosen when the entry is made; switching it is tested in test_ui_form.py",
}
ENTRIES = {
    "snmp-v2c": (SnmpConfig, "ups", {"id": "e1", "type": "snmp", "host": "192.0.2.1"}, {
        **UPS_COMMON,
        "mib": Probe("u_mib", "apc"),
        "retries": Probe("u_retries", "4", 4),
        "community": secret("u_community", "typed-community"),
        "version": Probe("u_version", "v1"),
    }, {f: "SNMPv3 only: probed in snmp-v3" for f in (
        "v3_user", "v3_auth_proto", "v3_auth_pass", "v3_priv_proto", "v3_priv_pass")}),
    "snmp-v3": (SnmpConfig, "ups", {"id": "e1", "type": "snmp", "host": "192.0.2.1"}, {
        "version": Probe("u_version", "v3"),
        "v3_user": Probe("u_v3_user", "monitor"),
        "v3_auth_proto": Probe("u_v3_auth_proto", "sha256"),
        "v3_auth_pass": secret("u_v3_auth_pass", "typed-auth"),
        "v3_priv_proto": Probe("u_v3_priv_proto", "des"),
        "v3_priv_pass": secret("u_v3_priv_pass", "typed-priv"),
        **UPS_COMMON,
        "mib": Probe("u_mib", "rfc1628"),
        "retries": Probe("u_retries", "0", 0),
    }, {"community": "SNMPv1/v2c only: probed in snmp-v2c"}),
    "nut": (NutConfig, "ups", {"id": "e1", "type": "nut", "host": "192.0.2.1", "ups_name": "ups"}, {
        **UPS_COMMON,
        "ups_name": Probe("u_ups_name", "rack"),
        "username": Probe("u_nut_user", "operator"),
        "password": secret("u_nut_pass", "typed-nut"),
        "power_off.enabled": Probe("u_poff_on", True),
        "power_off.delay_s": Probe("u_poff_delay", "480", 480),
    }, {"power_off.command": "the list offers a single command (config.NutPowerOff)"}),
    "apcupsd": (ApcupsdConfig, "ups", {"id": "e1", "type": "apcupsd", "host": "192.0.2.1"},
                UPS_COMMON, {}),
    "pve": (PveHostConfig, "target", pve(1), {
        **HOST_COMMON, **API_HOST,
        "cluster": Probe("h_cluster", True),
        "cluster_site": Probe("h_site", "Room A"),
        "cluster_shutdown_all": Probe("h_cluster_shutdown_all", False),
        "cluster_ha_disarm": Probe("h_cluster_ha_disarm", False),
        "cluster_guest_stop": Probe("h_cluster_guest_stop", True),
        "cluster_ceph": Probe("h_cluster_ceph", True),
        "this_host": Probe("h_this", True),
    }, {"method": "there is one method (config.ShutdownMethod), sent as a constant"}),
    "pbs": (PbsHostConfig, "target", {**pve(1), "type": "pbs"}, {**HOST_COMMON, **API_HOST}, {
        "method": "there is one method (config.ShutdownMethod), sent as a constant",
        "this_host": "an LXC never runs on a Backup Server; offered in Docker, see test_ui_form.py",
    }),
    "ssh": (SshHostConfig, "target", {
        "id": "host1", "name": "nas01", "type": "ssh", "host": "192.0.2.23", "username": "ups",
        "auth": "password", "password": "stored-pw", "host_key": HOST_KEY, "ups_ids": ["ups1"]}, {
        **HOST_COMMON,
        "host": Probe("h_ssh_host", "192.0.2.88"),
        "port": Probe("h_ssh_port", "2222", 2222),
        "username": Probe("h_ssh_user", "operator"),
        "password": secret("h_ssh_pw", "typed-pw"),
        "sudo": Probe("h_ssh_sudo", "password"),
        "command_preset": Probe("h_ssh_preset", "custom"),
        "command": Probe("h_ssh_cmd", "/usr/sbin/poweroff"),
        "host_key": Probe(None, None, OTHER_HOST_KEY, do=_confirm_host_key),
        "this_host": Probe("h_this", True),
        "auth": Probe("h_ssh_auth", "key"),
        # Last: once stored, the server derives public_key from it.
        "private_key": secret("h_ssh_paste", OTHER_PRIVATE_KEY.strip()),
    }, {"public_key": "derived from the private key by the server"}),
    "webhook": (WebhookConfig, "webhook", {"id": "e1", "name": "Chat"}, {
        "name": Probe("w_name", "Room"),
        "url": Probe("w_url", "https://chat.example/new"),
        "enabled": Probe("w_enabled", True),
        "min_severity": Probe("w_min_severity", "critical"),
        "config_hints": Probe("w_config_hints", False),
        "format": Probe("w_format", "custom"),
        "template": Probe("w_template", '{"text": "{{subject}}"}'),
        "content_type": Probe("w_content_type", "text/plain"),
        "auth_header_name": Probe("w_auth_name", "X-Key"),
        "auth_header_value": secret("w_auth_value", "typed-header"),
        # Sent as text and taken apart by the server (config.parse_extra_headers).
        "extra_headers": Probe("w_extra_headers", "Accept: text/plain",
                               stored={"Accept": "text/plain"}),
    }, {}),
    "email": (EmailConfig, "email", {
        "id": "e1", "name": "Ops", "host": "mail.example", "sender": "ups@example.com",
        "recipients": ["ops@example.com"]}, {
        "name": Probe("m_name", "Night shift"),
        "host": Probe("m_host", "relay.example"),
        "port": Probe("m_port", "2525", 2525),
        "tls": Probe("m_tls", "implicit"),
        "verify_tls": Probe("m_verify", False),
        "username": Probe("m_user", "mailer"),
        "password": secret("m_pass", "typed-mail"),
        "sender": Probe("m_sender", "appliance@example.com"),
        # Sent as text and split by the server (EmailConfig).
        "recipients": Probe("m_to", "a@example.com, b@example.com",
                            stored=["a@example.com", "b@example.com"]),
        "min_severity": Probe("m_min_severity", "info"),
        "config_hints": Probe("m_config_hints", False),
        "enabled": Probe("m_enabled", True),
    }, {}),
}
LISTS = {"ups": ("ups",), "target": ("hosts",), "webhook": ("notifications", "webhooks"),
         "email": ("notifications", "email")}


def at(data, path):
    for step in path:
        data = data[step]
    return data


def _config_with(kind: str, entry: dict) -> dict:
    """The entry, with everything it needs around it to be saveable."""
    cfg = base(hosts=[], notifications={"webhooks": [], "email": []})
    if kind == "ups":
        cfg["ups"] = []
    if kind != "target":
        cfg["hosts"] = [pve(9)]  # the page opens an empty card, which may not be saved
    at(cfg, LISTS[kind][:-1])[LISTS[kind][-1]] = [entry]
    return cfg


def check_probes(ui, appliance, probes, prefix, change):
    """Apply one probe after the other; each must change its own path and nothing else.

    Collects every deviation instead of stopping at the first, so one run names all of
    the fields a change broke.
    """
    before = leaves(ui.payload())
    wrong = []
    for name, probe in probes.items():
        path = (*prefix, *name.split("."))
        change(name, probe)
        saved = ui.save()
        if saved.payload is None or not saved.ok:
            wrong.append(f"{name}: not saved ({saved.message})")
            break
        after = leaves(saved.payload)
        got = {p: v for p, v in after.items() if before.get(p, "missing") != v}
        got.update({p: "gone" for p in before if p not in after})
        if got != {path: probe.expect}:
            wrong.append(f"{name}: expected only {path} = {probe.expect!r}, got {got}")
        if at(appliance.stored(), path) != probe.stored:
            wrong.append(f"{name}: stored {at(appliance.stored(), path)!r}, not {probe.stored!r}")
        # From now on an untouched secret field stands for "unchanged".
        before = {**after, path: PLACEHOLDER} if probe.secret else after
        if isinstance(probe.stored, dict):  # sent as text, compared as text next time
            before[path] = probe.expect
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("name", ENTRIES)
def test_the_form_covers_every_field_of_the_entry(name):
    model, _, _, probes, not_in_form = ENTRIES[name]
    fields = model_fields(model)
    known = {*probes, *not_in_form, *(NOT_TYPED.keys() & fields)}
    assert fields == known, "a field is neither probed nor listed as not in the form"
    assert not set(probes) & set(not_in_form)


@pytest.mark.parametrize("name", ENTRIES)
def test_every_field_of_an_entry_changes_itself_and_nothing_else(
        name, open_ui, appliance, devices):
    _, kind, entry, probes, _ = ENTRIES[name]
    ui = open_ui(_config_with(kind, copy.deepcopy(entry))).open_settings()

    def change(field, probe):
        card = ui.card(kind)
        if probe.do:
            probe.do(ui, card, devices)
        else:
            card.set(probe.control, probe.enter)

    check_probes(ui, appliance, probes, (*LISTS[kind], 0), change)


# --- global settings ---------------------------------------------------------------------------
SETTINGS = {
    "dry_run": Probe("s_dry_run", True),
    "ntp_server": Probe("ntp_server", "ntp.example"),
    "timezone": Probe("tz_timezone", "Europe/Rome"),
    "selftest_enabled": Probe("selftest_enabled", False),
    "selftest_hour": Probe("selftest_hour", "4", 4),
    "selftest_interval_min": Probe("selftest_interval_min", "360", 360),
    "selftest_log_ok": Probe("selftest_log_ok", False),
    "update_check": Probe("update_check", True),
    "thresholds.on_battery_seconds": Probe("th_on_battery_seconds", "900", 900),
    "thresholds.runtime_below_minutes": Probe("th_runtime_below_minutes", "12", 12),
    "thresholds.charge_below_percent": Probe("th_charge_below_percent", "35", 35),
    "thresholds.on_battery_low": Probe("th_on_battery_low", False),
    "thresholds.poll_interval_normal_s": Probe("th_poll_interval_normal_s", "45", 45),
    "thresholds.poll_interval_battery_s": Probe("th_poll_interval_battery_s", "6", 6),
    "thresholds.unreachable_alarm_after_polls": Probe("th_unreachable_alarm_after_polls", "9", 9),
    "thresholds.comm_loss_shutdown_after_min": Probe("th_comm_loss_shutdown_after_min", "25", 25),
    "thresholds.keep_shutdown_on_comm_loss": Probe("th_keep_shutdown_on_comm_loss", False),
    "thresholds.host_shutdown_timeout_s": Probe("th_host_shutdown_timeout_s", "75", 75),
    "thresholds.rearm_after_mains_min": Probe("th_rearm_after_mains_min", "0", 0),
    "thresholds.cluster_prep_timeout_s": Probe("th_cluster_prep_timeout_s", "95", 95),
    "thresholds.cluster_abort_on_prep_failure": Probe("th_cluster_abort_on_prep_failure", True),
    "thresholds.cluster_guest_shutdown_timeout_s": Probe(
        "th_cluster_guest_shutdown_timeout_s", "420", 420),
    "thresholds.cluster_guest_force_after_s": Probe("th_cluster_guest_force_after_s", "200", 200),
    "appliance.self_external": Probe("ap_self_pick", "external", True),
    "history.retention_days": Probe("hist_retention_days", "30", 30),
    "history.enabled": Probe("hist_enabled", False),
}
SETTINGS_ELSEWHERE = {
    "configured": "set by the server with the first save",
    "ui_password_hash": "changed through its own form, never sent (test_ui_actions.py)",
    "session_secret": "internal, never leaves the server",
    "ups": "entries, probed above",
    "hosts": "entries, probed above",
    "notifications.webhooks": "entries, probed above",
    "notifications.email": "entries, probed above",
    "appliance.self_vmid": "picked from the cluster's guest list, see below",
    "appliance.self_node": "stored along with the pick, see below",
}

# Numeric fields that may be left empty, and what empty means to the engine: "off".
EMPTY_MEANS_OFF = ["on_battery_seconds", "runtime_below_minutes", "charge_below_percent",
                   "comm_loss_shutdown_after_min", "rearm_after_mains_min",
                   "cluster_guest_force_after_s"]


def test_the_form_covers_every_setting():
    assert model_fields(AppConfig) == {*SETTINGS, *SETTINGS_ELSEWHERE}


def _cluster_config():
    return base(hosts=[pve(1, cluster=True, cluster_guest_stop=True), pve(2, cluster=True)],
                thresholds={"comm_loss_shutdown_after_min": 20})


def test_every_setting_changes_itself_and_nothing_else(open_ui, appliance):
    ui = open_ui(_cluster_config()).open_settings()
    check_probes(ui, appliance, SETTINGS, (), lambda _, p: ui.set(p.control, p.enter))


def test_an_emptied_threshold_is_stored_as_off(open_ui, appliance):
    ui = open_ui(_cluster_config()).open_settings()
    for name in EMPTY_MEANS_OFF:
        ui.set(f"th_{name}", "")
    sent = ui.payload()["thresholds"]
    assert {n: sent[n] for n in EMPTY_MEANS_OFF} == dict.fromkeys(EMPTY_MEANS_OFF)
    stored = appliance.stored()["thresholds"]
    assert {n: stored[n] for n in EMPTY_MEANS_OFF} == dict.fromkeys(EMPTY_MEANS_OFF)
    # And the form shows them empty again, not with a default filled in.
    assert [ui.value(f"th_{n}") for n in EMPTY_MEANS_OFF] == [""] * len(EMPTY_MEANS_OFF)


def test_an_emptied_override_goes_back_to_the_global_value(open_ui, appliance):
    entry = {"id": "ups1", "name": "UPS-A", "type": "snmp", "host": "192.0.2.9", "overrides": {
        "on_battery_seconds": 60, "runtime_below_minutes": 5, "charge_below_percent": 20,
        "on_battery_low": True, "comm_loss_shutdown_after_min": 9,
        "keep_shutdown_on_comm_loss": False}, "nominal_power_w": 900}
    ui = open_ui(base(ups=[entry], hosts=[pve(1)])).open_settings()
    card = ui.card("ups")
    assert [card.value(c) for c in ("o_obs", "o_rbm", "o_cbp", "o_obl", "o_clm", "o_ksc")] \
        == ["60", "5", "20", "on", "9", "off"]
    card.set_all(o_obs="", o_rbm="", o_cbp="", o_obl="", o_clm="", o_ksc="", u_nominal_w="")
    sent = ui.payload()["ups"][0]
    assert set(sent["overrides"].values()) == {None} and sent["nominal_power_w"] is None
    assert set(appliance.stored()["ups"][0]["overrides"].values()) == {None}


def test_picking_the_appliances_own_guest_sends_the_guest_and_its_node(
        open_ui, appliance, devices):
    devices.answer("/api/cluster/guests", GUESTS)
    ui = open_ui(_cluster_config()).open_settings()
    before = leaves(ui.payload())
    ui.click("ap_reload")
    ui.wait_for(lambda: "950" in ui.options("ap_self_pick"), "guest list")
    ui.set("ap_self_pick", "950")
    after = leaves(ui.payload())
    assert {p: v for p, v in after.items() if before[p] != v} == {
        ("appliance", "self_vmid"): 950, ("appliance", "self_node"): "pve02",
        # The node that carries the appliance goes down last, so it is marked along.
        ("hosts", 1, "this_host"): True,
    }
    assert appliance.stored()["appliance"] == {
        "self_vmid": 950, "self_node": "pve02", "self_external": False}
