"""Configurations the browser tests start from. Every address is from a documentation range."""

import copy

from app import ssh

# One key pair for the whole run: the server derives the public half on every save and
# refuses a new key it cannot read, so a made-up string would not do.
PRIVATE_KEY, PUBLIC_KEY = ssh.generate_key_pair("pve-ups-nas01")
OTHER_PRIVATE_KEY, OTHER_PUBLIC_KEY = ssh.generate_key_pair("pasted")
HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIB4nfixture"
OTHER_HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEotherother"

# One entry of every kind, each with a secret of its own.
BASE = {
    "configured": True,
    "dry_run": False,
    "ups": [
        {"id": "ups1", "name": "UPS-A", "type": "snmp", "host": "192.0.2.9",
         "community": "community-a"},
        {"id": "ups2", "name": "UPS-B", "type": "nut", "host": "192.0.2.10", "ups_name": "eaton",
         "username": "monitor", "password": "nut-secret"},
        {"id": "ups3", "name": "UPS-C", "type": "apcupsd", "host": "192.0.2.11"},
    ],
    "hosts": [
        {"id": "host1", "name": "pve01", "type": "pve", "api_url": "https://192.0.2.21:8006",
         "token_id": "ups@pve!shutdown", "token_secret": "token-1", "ups_ids": ["ups1"]},
        {"id": "host2", "name": "backup", "type": "pbs", "api_url": "https://192.0.2.22:8007",
         "token_id": "ups@pbs!shutdown", "token_secret": "token-2", "ups_ids": ["ups1", "ups2"]},
        {"id": "host3", "name": "nas01", "type": "ssh", "host": "192.0.2.23",
         "username": "upsshutdown", "private_key": PRIVATE_KEY, "public_key": PUBLIC_KEY,
         "host_key": HOST_KEY, "ups_ids": ["ups2"]},
    ],
    "notifications": {
        "webhooks": [{"id": "webhook1", "name": "Chat", "enabled": True,
                      "url": "https://chat.example/hook", "auth_header_name": "Authorization",
                      "auth_header_value": "Bearer hook-secret"}],
        "email": [{"id": "email1", "name": "Ops", "enabled": True, "host": "mail.example",
                   "username": "ups", "password": "mail-secret", "sender": "ups@example.com",
                   "recipients": ["ops@example.com"]}],
    },
    "history": {"enabled": True, "retention_days": 90},
    "session_secret": "6" * 64,
}


def base(**changes) -> dict:
    cfg = copy.deepcopy(BASE)
    cfg.update(copy.deepcopy(changes))
    return cfg


def pve(n: int, **changes) -> dict:
    return {"id": f"host{n}", "name": f"pve{n:02d}", "type": "pve",
            "api_url": f"https://192.0.2.{20 + n}:8006", "token_id": "ups@pve!shutdown",
            "token_secret": f"token-{n}", "ups_ids": ["ups1"], **changes}


def cluster(**member) -> dict:
    """Three nodes of one cluster on one UPS; ``member`` sets fields on all of them."""
    return base(
        ups=BASE["ups"][:1],
        hosts=[pve(n, cluster=True, **member) for n in (1, 2, 3)],
        notifications={"webhooks": [], "email": []},
    )


GUESTS = {
    "ok": True, "message": "2 guests in cluster 'lab'.",
    "guests": [
        {"vmid": 101, "name": "web", "node": "pve01", "type": "qemu", "status": "running",
         "label": "VM 101 web"},
        {"vmid": 950, "name": "pve-ups", "node": "pve02", "type": "lxc", "status": "running",
         "label": "CT 950 pve-ups"},
    ],
    "detected": {"vmid": 950, "node": "pve02", "label": "CT 950 pve-ups", "source": "hostname"},
    "ceph_storages": [],
}


def ups_answer(**probe) -> dict:
    """The shape of POST /api/test/ups."""
    return {"reachable": True, "power_source": "mains", "battery_status": "normal",
            "runtime_remaining_min": 42, "battery_charge_pct": 97, "error": None,
            "manufacturer": "Maker", "model": "Model", "probe": {
                "reachable": True, "summary": "All fine.", "ok_count": 1, "total": 1,
                "mib": "rfc1628", "missing_triggers": [], "entries": [
                    {"name": "upsOutputSource", "oid": "1.3.6.1", "status": "ok", "value": "3",
                     "raw": "3", "error": None}], **probe}}


def host_answer(ok=True, message="Login ok.", **more) -> dict:
    """The shape of POST /api/test/host."""
    return {"ok": ok, "message": message, "has_power_mgmt": True, "node_state": "ok",
            "cluster": None, "node_check": None, "power_mgmt_verifiable": True,
            "host_key_offer": "", "host_key_fingerprint": "", "public_key": "",
            "authorized_keys": "", "hard_command": False, **more}
