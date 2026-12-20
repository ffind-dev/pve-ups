"""The SSH shutdown target, from the model to the wire.

Everything that talks SSH runs against tests/sshsim.py — a real SSH server in the same
process — so what is asserted is what a server would see: which login was tried with
which secret, which sessions were opened, which command ran, what came on its stdin.
"""

import asyncio
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app import engine as engine_mod
from app import main, pbs, proxmox, simulate, ssh, targets
from app.config import (
    SSH_COMMAND_PRESETS,
    SSH_HARD_PATTERNS,
    TARGET_MODELS,
    AppConfig,
    PbsHostConfig,
    PveHostConfig,
    SnmpConfig,
    SshHostConfig,
    Thresholds,
    _to_serialisable,
    load_config,
    save_config,
    ssh_hard_command,
)
from app.engine import MAX_SHUTDOWN_ATTEMPTS, Engine, host_check_ok
from app.events import EV, code_of
from app.ups import UpsState

from sshsim import Account, FakeSshd, Reply, silent_tcp_server  # tests/ is on sys.path

ROOT = Path(__file__).resolve().parent.parent
APP_JS = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")


def _entry(sshd: FakeSshd, **kw) -> SshHostConfig:
    """A complete key-auth entry for this server's account "ups"."""
    private, public = ssh.generate_key_pair("test")
    sshd.accounts.setdefault("ups", Account()).keys.append(public)
    base = dict(id="nas", name="nas", host="127.0.0.1", port=sshd.port, username="ups",
                private_key=private, public_key=public, host_key=sshd.public_host_key())
    base.update(kw)
    return SshHostConfig(**base)


def _recorder(eng: Engine) -> list:
    events: list = []

    async def rec(subject, body, severity):
        events.append((code_of(subject), str(subject), body, severity))

    eng._emit = rec  # type: ignore[assignment]
    eng._hint = rec  # type: ignore[assignment]
    return events


def _low() -> UpsState:
    return UpsState(reachable=True, answered=True, last_poll=datetime.now(timezone.utc),
                    power_source="battery", battery_status="low", battery_charge_pct=5)


# =========================================================================================
# Model
# =========================================================================================
def test_presets_and_hard_patterns_match_the_form():
    """app.js shows the presets and warns while typing; both tables must be the same."""
    block = re.search(r"const SSH_PRESETS = \{(.*?)\};", APP_JS, re.S)
    assert block, "SSH_PRESETS not found in app.js"
    js = dict(re.findall(r'(\w+): "([^"]*)"', block.group(1)))
    assert js == SSH_COMMAND_PRESETS
    block = re.search(r"const SSH_HARD_PATTERNS = \[(.*?)\];", APP_JS, re.S)
    assert block, "SSH_HARD_PATTERNS not found in app.js"
    js_patterns = re.findall(r"/(.+?)/i", block.group(1))
    assert js_patterns == list(SSH_HARD_PATTERNS)


@pytest.mark.parametrize("cmd, hard", [
    ("systemctl poweroff", False), ("poweroff", False), ("shutdown -h now", False),
    ("shutdown /s /t 0", False), ("halt -p", False), ("/sbin/shutdown -P +0", False),
    ("poweroff -f", True), ("reboot --force", True), ("systemctl poweroff -ff", True),
    ("echo o > /proc/sysrq-trigger", True), ("ipmitool chassis power off", True),
    ("halt -f", True),
])
def test_hard_power_offs_are_recognised(cmd, hard):
    assert ssh_hard_command(cmd) is hard


def test_unknown_values_fall_back_safely_instead_of_refusing_the_config():
    h = SshHostConfig(name="x", host=" 10.0.0.5 ", port="70000", auth="kerberos",
                      sudo="doas", command_preset="openrc", command="")
    assert (h.host, h.port, h.auth, h.sudo) == ("10.0.0.5", 22, "key", "none")
    # An unknown preset is never guessed into a command for someone else's system.
    assert h.command_preset == "custom" and h.base_command == ""
    assert "no shutdown command" in h.missing_settings()


def test_the_remote_command_and_where_the_sudo_password_goes():
    h = SshHostConfig(name="x", command_preset="shutdown")
    assert h.remote_command == "shutdown -h now"
    h = SshHostConfig(name="x", sudo="nopasswd")
    assert h.remote_command == "sudo -n systemctl poweroff"
    h = SshHostConfig(name="x", sudo="password", password="s3cret")
    assert h.remote_command == "sudo -S -p '' systemctl poweroff"
    assert "s3cret" not in h.remote_command
    h = SshHostConfig(name="x", command_preset="custom", command="/usr/local/bin/off")
    assert h.remote_command == "/usr/local/bin/off"


@pytest.mark.parametrize("kw, missing", [
    ({}, ["no address", "no user name", "no SSH key", "host key not confirmed"]),
    ({"host": "h", "username": "u", "private_key": "k", "host_key": "ssh-ed25519 A"}, []),
    ({"host": "h", "username": "u", "auth": "password", "host_key": "k"}, ["no password"]),
    ({"host": "h", "username": "u", "private_key": "k", "host_key": "k", "sudo": "password"},
     ["no sudo password"]),
    ({"host": "h", "username": "u", "private_key": "k", "host_key": "k",
      "command_preset": "custom"}, ["no shutdown command"]),
])
def test_what_an_entry_is_missing(kw, missing):
    assert SshHostConfig(name="x", **kw).missing_settings() == missing


def test_an_ssh_entry_takes_no_part_in_the_api_url_checks():
    cfg = AppConfig(hosts=[
        SshHostConfig(id="a", name="a", host="10.0.0.5"),
        SshHostConfig(id="b", name="b", host="10.0.0.5"),
        PveHostConfig(id="p", name="p", api_url="https://10.0.0.11:8006"),
    ])
    assert cfg.duplicate_api_urls() == []
    assert cfg.api_url_is_unique(cfg.hosts[0]) is True
    assert "host key not confirmed" in cfg.incomplete_host(cfg.hosts[0])


def test_every_target_type_reaches_its_own_client(monkeypatch):
    """A new type that misses a branch in targets.py must fail here, not in an outage."""
    reached = []
    for mod, name in ((proxmox, "pve"), (pbs, "pbs"), (ssh, "ssh")):
        async def fake(host, timeout, _n=name, **kw):
            reached.append(_n)
            return True, "ok"

        async def fake_test(host, timeout=10, _n=name, **kw):
            reached.append("test-" + _n)
            return targets.TestResult(True, "ok")

        monkeypatch.setattr(mod, "shutdown_node", fake)
        monkeypatch.setattr(mod, "test_connection", fake_test)
    samples = {"pve": PveHostConfig(name="a", api_url="x"),
               "pbs": PbsHostConfig(name="a", api_url="x"),
               "ssh": SshHostConfig(name="a")}
    assert set(samples) == set(TARGET_MODELS)

    async def go():
        for kind, host in samples.items():
            reached.clear()
            assert (await targets.shutdown(host, 1))[0]
            assert (await targets.test_connection(host, 1)).ok
            assert reached == [kind, "test-" + kind], kind

    asyncio.run(go())


# =========================================================================================
# Configuration: storage, the settings page, backups, keys
# =========================================================================================
def _ssh_cfg(**kw) -> AppConfig:
    private, public = ssh.generate_key_pair("x")
    host = dict(id="nas", name="nas", host="10.0.0.5", username="ups", private_key=private,
                public_key=public, password="sudo-pw", sudo="password",
                host_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIB4n")
    host.update(kw)
    return AppConfig(hosts=[SshHostConfig(**host),
                            PveHostConfig(id="p", name="p", api_url="https://x:8006",
                                          token_id="a@pve!b", token_secret="tok")],
                     session_secret="s" * 64)


def test_an_ssh_entry_survives_save_load_unchanged(tmp_path):
    cfg = _ssh_cfg()
    save_config(cfg, tmp_path / "c.yaml")
    assert _to_serialisable(load_config(tmp_path / "c.yaml")) == _to_serialisable(cfg)


def test_the_settings_page_never_sees_the_private_key_or_password():
    cfg = _ssh_cfg()
    sent = json.dumps(main._sanitized_config(cfg))
    secret = cfg.hosts[0].private_key.get_secret_value()
    assert "PRIVATE KEY" not in sent and secret[40:80] not in sent
    assert "sudo-pw" not in sent
    assert cfg.hosts[0].public_key in sent  # the public half is what the form shows


def test_saving_the_settings_page_unchanged_keeps_the_ssh_secrets():
    cfg = _ssh_cfg()
    merged = main._merge_config(json.loads(json.dumps(main._sanitized_config(cfg))), cfg)
    assert _to_serialisable(merged) == _to_serialisable(cfg)


def test_a_backup_carries_the_ssh_key():
    cfg = _ssh_cfg()
    data = main._exportable_config(cfg)
    assert data["hosts"][0]["private_key"].startswith("-----BEGIN OPENSSH PRIVATE KEY-----")
    again = AppConfig.model_validate({**data, "session_secret": cfg.session_secret})
    assert _to_serialisable(again) == _to_serialisable(cfg)


def test_switching_the_type_inherits_no_secret():
    cfg = _ssh_cfg()
    form = json.loads(json.dumps(main._sanitized_config(cfg)))
    form["hosts"][0]["type"] = "pve"
    form["hosts"][0]["api_url"] = "https://10.0.0.5:8006"
    form["hosts"][1]["type"] = "ssh"
    merged = main._merge_config(form, cfg)
    assert merged.hosts[0].token_secret.get_secret_value() == ""
    assert merged.hosts[1].password.get_secret_value() == ""
    assert merged.hosts[1].private_key.get_secret_value() == ""


@pytest.mark.asyncio
async def test_a_generated_key_stays_on_the_appliance_until_saved():
    cfg = _ssh_cfg()
    gen = await main.api_ssh_keygen({"name": "nas"})
    assert gen["private_key"].startswith("@generated:")
    assert "PRIVATE" not in json.dumps(gen)
    form = json.loads(json.dumps(main._sanitized_config(cfg)))
    form["hosts"][0]["private_key"] = gen["private_key"]
    merged = main._merge_config(form, cfg)
    host = merged.hosts[0]
    assert host.private_key.get_secret_value().startswith("-----BEGIN OPENSSH PRIVATE KEY")
    # The public half is derived from the stored private key, and it is the one offered.
    assert host.public_key.split()[:2] == gen["public_key"].split()[:2]
    assert ssh.fingerprint(host.public_key) == gen["fingerprint"]


def test_the_public_key_is_always_the_half_of_the_stored_private_key():
    cfg = _ssh_cfg()
    form = json.loads(json.dumps(main._sanitized_config(cfg)))
    other = ssh.generate_key_pair("other")[1]
    form["hosts"][0]["public_key"] = other  # a form must not decide what is shown
    merged = main._merge_config(form, cfg)
    assert merged.hosts[0].public_key.split()[:2] == cfg.hosts[0].public_key.split()[:2]
    # A rename keeps the line (and its comment) as it was.
    form = json.loads(json.dumps(main._sanitized_config(cfg)))
    form["hosts"][0]["name"] = "renamed"
    assert main._merge_config(form, cfg).hosts[0].public_key == cfg.hosts[0].public_key


def test_a_pasted_unusable_key_is_refused_but_a_stored_one_blocks_no_save():
    cfg = _ssh_cfg()
    form = json.loads(json.dumps(main._sanitized_config(cfg)))
    form["hosts"][0]["private_key"] = "garbage"
    with pytest.raises(ValueError, match="not a usable private key"):
        main._merge_config(form, cfg)
    # The same garbage already stored (a hand-edited file): saving anything else works.
    broken = _ssh_cfg(private_key="garbage")
    form = json.loads(json.dumps(main._sanitized_config(broken)))
    form["dry_run"] = False
    merged = main._merge_config(form, broken)
    assert merged.hosts[0].private_key.get_secret_value() == "garbage"
    assert merged.dry_run is False


@pytest.mark.asyncio
async def test_an_unreadable_stored_key_is_a_reported_failure():
    async with FakeSshd() as sshd:
        h = _entry(sshd, private_key="garbage")
        ok, msg = await ssh.shutdown_node(h, 5)
        res = await ssh.test_connection(h, 5)
    assert not ok and msg and not res.ok and res.message
    assert sshd.runs == []


def test_an_unknown_generated_key_is_refused_not_saved_empty():
    cfg = _ssh_cfg()
    form = json.loads(json.dumps(main._sanitized_config(cfg)))
    form["hosts"][0]["private_key"] = "@generated:does-not-exist"
    with pytest.raises(ValueError, match="no longer available"):
        main._merge_config(form, cfg)


def test_pasted_keys():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    rsa_pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()).decode()
    assert ssh.public_key_of(rsa_pem).startswith("ssh-rsa ")
    encrypted = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"pass")).decode()
    with pytest.raises(ValueError, match="encrypted"):
        ssh.public_key_of(encrypted)
    with pytest.raises(ValueError):
        ssh.public_key_of("not a key")


def test_the_authorized_keys_line_restricts_the_key_to_the_command():
    private, public = ssh.generate_key_pair("nas")
    h = SshHostConfig(name="nas", public_key=public, sudo="nopasswd")
    line = ssh.authorized_keys_line(h)
    assert line == f'restrict,command="sudo -n systemctl poweroff" {public}'
    h = SshHostConfig(name="x", public_key=public, command_preset="custom",
                      command='echo "a\\b"')
    assert 'command="echo \\"a\\\\b\\""' in ssh.authorized_keys_line(h)


# =========================================================================================
# The client against a real SSH server
# =========================================================================================
@pytest.mark.asyncio
async def test_key_login_runs_exactly_the_command():
    async with FakeSshd() as sshd:
        ok, msg = await ssh.shutdown_node(_entry(sshd), 5)
    assert ok, msg
    assert [r.requested for r in sshd.runs] == ["systemctl poweroff"]
    assert sshd.passwords_seen() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kbdint", [False, True])
async def test_password_login_works_with_either_server_method(kbdint):
    async with FakeSshd(kbdint_only=kbdint) as sshd:
        sshd.accounts["ups"] = Account(password="pw")
        h = _entry(sshd, auth="password", password="pw", private_key="")
        ok, msg = await ssh.shutdown_node(h, 5)
    assert ok, msg
    assert [r.requested for r in sshd.runs] == ["systemctl poweroff"]


@pytest.mark.asyncio
async def test_sudo_with_password_sends_it_on_stdin_only():
    async with FakeSshd() as sshd:
        h = _entry(sshd, sudo="password", password="sudo-secret")
        ok, msg = await ssh.shutdown_node(h, 5)
    assert ok, msg
    run = sshd.runs[0]
    assert run.requested == "sudo -S -p '' systemctl poweroff"
    assert run.stdin == "sudo-secret\n"
    assert "sudo-secret" not in msg


@pytest.mark.asyncio
async def test_a_failing_command_is_a_failure_with_its_error_text():
    async with FakeSshd() as sshd:
        sshd.respond = lambda cmd, stdin: Reply(1, "sudo: a password is required\n" + "x" * 900)
        ok, msg = await ssh.shutdown_node(_entry(sshd, sudo="nopasswd"), 5)
    assert not ok
    assert "exit status 1" in msg and "sudo: a password is required" in msg
    assert len(msg) < 500


@pytest.mark.asyncio
async def test_a_host_dropping_the_connection_after_the_command_counts_as_sent():
    async with FakeSshd() as sshd:
        sshd.respond = lambda cmd, stdin: Reply(mode="drop")
        ok, msg = await ssh.shutdown_node(_entry(sshd), 5)
    assert ok, msg
    assert "closed the connection" in msg


@pytest.mark.asyncio
async def test_a_host_refusing_the_session_before_the_command_is_a_failure():
    """Only a hang-up AFTER the command was accepted counts as "going down"."""
    async with FakeSshd(refuse_sessions=True) as sshd:
        ok, msg = await ssh.shutdown_node(_entry(sshd), 5)
    assert not ok, msg
    assert sshd.runs == []


def test_no_connection_option_set_exists_without_a_pinned_host_key():
    """Defence in depth: even past missing_settings(), no unverified connection."""
    import asyncssh

    h = SshHostConfig(name="x", host="h", username="u",
                      private_key=ssh.generate_key_pair()[0])
    with pytest.raises(ValueError, match="host key not confirmed"):
        ssh._options(asyncssh, h, 5, None)


@pytest.mark.asyncio
async def test_a_command_that_never_returns_is_bounded():
    async with FakeSshd() as sshd:
        sshd.respond = lambda cmd, stdin: Reply(mode="hang")
        started = time.monotonic()
        ok, msg = await ssh.shutdown_node(_entry(sshd), 2)
    assert not ok and "did not finish" in msg
    assert time.monotonic() - started < 4


@pytest.mark.asyncio
async def test_a_silent_port_is_bounded_and_never_raises():
    server, port, never = await silent_tcp_server()
    try:
        h = SshHostConfig(name="x", host="127.0.0.1", port=port, username="u",
                          private_key=ssh.generate_key_pair()[0], host_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIB4n")
        started = time.monotonic()
        ok, msg = await targets.shutdown(h, 2)
        res = await targets.test_connection(h, 2)
    finally:
        never.set()
        server.close()
    assert not ok and not res.ok
    assert time.monotonic() - started < 2 * (2 + targets.DEADLINE_GRACE_S)


@pytest.mark.asyncio
async def test_a_closed_port_is_reported():
    async with FakeSshd() as sshd:
        port = sshd.port
        h = _entry(sshd)
    h = h.model_copy(update={"port": port})
    ok, msg = await ssh.shutdown_node(h, 3)
    assert not ok and msg


@pytest.mark.asyncio
async def test_a_changed_host_key_sends_nothing_at_all():
    """Neither the password nor the command may reach a server with another key."""
    async with FakeSshd() as sshd, FakeSshd() as other:
        sshd.accounts["ups"] = Account(password="pw")
        h = _entry(sshd, auth="password", password="pw", private_key="",
                   host_key=other.public_host_key())
        ok, msg = await ssh.shutdown_node(h, 5)
        res = await ssh.test_connection(h, 5)
    assert not ok and "does NOT match" in msg
    assert not res.ok and "does NOT match" in res.message
    assert res.host_key_offer == sshd.public_host_key()  # what it presents now
    assert sshd.logins == [] and sshd.runs == [] and sshd.sessions == 0


@pytest.mark.asyncio
async def test_without_a_confirmed_host_key_nothing_is_sent_and_the_key_is_offered():
    async with FakeSshd() as sshd:
        h = _entry(sshd, host_key="")
        ok, msg = await ssh.shutdown_node(h, 5)
        res = await ssh.test_connection(h, 5)
    assert not ok and "host key not confirmed" in msg
    assert not res.ok
    assert res.host_key_offer == sshd.public_host_key()
    assert res.host_key_fingerprint == ssh.fingerprint(sshd.public_host_key())
    assert res.host_key_fingerprint in res.message
    assert sshd.logins == [] and sshd.runs == []


@pytest.mark.asyncio
async def test_the_test_logs_in_but_never_opens_a_session():
    """With a key restricted to the shutdown command, ANY session would be the shutdown."""
    async with FakeSshd() as sshd:
        h = _entry(sshd)
        sshd.accounts["ups"].forced_command = "systemctl poweroff"
        res = await ssh.test_connection(h, 5)
    assert res.ok, res.message
    assert res.power_mgmt_verifiable is False
    # (A key login shows up twice on the server: the "would you take it" query, then
    # the signed attempt.)
    assert sshd.logins and all(lg.accepted and lg.method == "publickey" for lg in sshd.logins)
    assert sshd.sessions == 0 and sshd.runs == []


@pytest.mark.asyncio
async def test_a_refused_login_is_reported_not_raised():
    async with FakeSshd() as sshd:
        sshd.accounts["ups"] = Account(password="right")
        h = _entry(sshd, auth="password", password="wrong", private_key="")
        res = await ssh.test_connection(h, 5)
        ok, msg = await ssh.shutdown_node(h, 5)
    assert not res.ok and "permission denied" in res.message.lower()
    assert not ok and sshd.runs == []


@pytest.mark.asyncio
@pytest.mark.parametrize("pin", [0, 1])
async def test_a_server_with_several_host_keys_proves_the_confirmed_one(pin):
    async with FakeSshd(key_types=("ssh-ed25519", "ssh-rsa")) as sshd:
        h = _entry(sshd, host_key=sshd.public_host_key(pin))
        ok, msg = await ssh.shutdown_node(h, 5)
    assert ok, msg


@pytest.mark.asyncio
async def test_nothing_is_read_from_the_environment(tmp_path, monkeypatch):
    """~/.ssh/config, keys in ~/.ssh and an SSH agent must play no part."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    stray_private, stray_public = ssh.generate_key_pair("stray")
    (home / ".ssh" / "id_ed25519").write_text(stray_private)
    # HostName is the line that would bite: port and user are passed explicitly anyway,
    # but a config that is read redirects 127.0.0.1 to an address nobody listens on.
    (home / ".ssh" / "config").write_text(
        "Host *\n  HostName 127.0.0.2\n  Port 1\n  User nobody\n")
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(home))
    monkeypatch.setenv("SSH_AUTH_SOCK", str(tmp_path / "no-agent"))
    async with FakeSshd() as sshd:
        sshd.accounts["ups"] = Account(password="right", keys=[stray_public])
        # The stray key would get in; the configured (wrong) password must be all there is.
        h = _entry(sshd, auth="password", password="wrong", private_key="")
        ok, _ = await ssh.shutdown_node(h, 5)
        assert not ok and sshd.runs == []
        assert all(lg.method != "publickey" for lg in sshd.logins)
        # And the configured entry works despite that config.
        ok, msg = await ssh.shutdown_node(_entry(sshd), 5)
        assert ok, msg


@pytest.mark.asyncio
async def test_no_secret_ever_appears_in_a_message():
    async with FakeSshd() as sshd:
        sshd.accounts["ups"] = Account(password="pw-123456")
        h = _entry(sshd, auth="password", password="pw-123456", private_key="",
                   sudo="password")
        sshd.respond = lambda cmd, stdin: Reply(1, "Sorry, try again.\n")
        messages = [(await ssh.shutdown_node(h, 5))[1], (await ssh.test_connection(h, 5)).message]
        k = _entry(sshd)
        messages += [(await ssh.shutdown_node(k, 5))[1], (await ssh.test_connection(k, 5)).message]
    key_body = k.private_key.get_secret_value().splitlines()[1]
    for m in messages:
        assert "pw-123456" not in m and key_body not in m


@pytest.mark.asyncio
async def test_a_hard_command_is_warned_about_in_the_test():
    async with FakeSshd() as sshd:
        h = _entry(sshd, command_preset="custom", command="poweroff -f")
        res = await ssh.test_connection(h, 5)
    assert res.ok and "hard power-off" in res.message


# =========================================================================================
# Without asyncssh
# =========================================================================================
def test_the_appliance_starts_and_loads_ssh_entries_without_asyncssh(tmp_path):
    """An update whose pip step failed must cost the SSH targets, never the appliance."""
    cfg_path = tmp_path / "c.yaml"
    save_config(_ssh_cfg(), cfg_path)
    code = (
        "import sys, asyncio; sys.modules['asyncssh'] = None\n"
        "from app import main, ssh, targets\n"
        "from app.config import load_config\n"
        "from app.engine import Engine\n"
        f"cfg = load_config(__import__('pathlib').Path(r'{cfg_path}'))\n"
        "eng = Engine(cfg, sandbox=True); eng.snapshot()\n"
        "h = cfg.hosts[0]\n"
        "ok, msg = asyncio.run(targets.shutdown(h, 2))\n"
        "res = asyncio.run(targets.test_connection(h, 2))\n"
        "assert not ok and 'asyncssh' in msg, msg\n"
        "assert not res.ok and 'asyncssh' in res.message, res.message\n"
        "priv, pub = ssh.generate_key_pair('x'); assert ssh.public_key_of(priv)\n"
        "print('OK')\n"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                         text=True, timeout=60)
    assert out.returncode == 0 and "OK" in out.stdout, out.stderr


# =========================================================================================
# The engine: shutdown path, self-test, simulation — a mixed estate
# =========================================================================================
def _estate(sshd: FakeSshd, **ssh_kw) -> AppConfig:
    return AppConfig(
        dry_run=False,
        ups=[SnmpConfig(id="u", name="U", host="10.0.0.1")],
        hosts=[
            PveHostConfig(id="pve", name="pve01", api_url="https://10.0.0.11:8006",
                          token_id="a@pve!b", token_secret="t", ups_ids=["u"], order=0),
            _entry(sshd, ups_ids=["u"], order=1, **ssh_kw),
            PbsHostConfig(id="pbs", name="pbs", api_url="https://10.0.0.20:8007",
                          token_id="a@pbs!b", token_secret="t", ups_ids=["u"],
                          this_host=True),
        ],
        thresholds=Thresholds(runtime_below_minutes=5),
    )


def _api_recorder(monkeypatch, order: list):
    async def fake(host, timeout, **kw):
        order.append(host.name)
        return True, "ok"

    monkeypatch.setattr(proxmox, "shutdown_node", fake)
    monkeypatch.setattr(pbs, "shutdown_node", fake)
    real = ssh.shutdown_node

    async def traced(host, timeout):
        order.append(host.name)
        return await real(host, timeout)

    monkeypatch.setattr(ssh, "shutdown_node", traced)


@pytest.mark.asyncio
async def test_a_mixed_estate_goes_down_in_order_with_the_ssh_host_in_its_stage(monkeypatch):
    order: list = []
    _api_recorder(monkeypatch, order)
    async with FakeSshd() as sshd:
        eng = Engine(_estate(sshd))
        events = _recorder(eng)
        eng.ups_rt["u"].state = _low()
        await eng._evaluate()
    assert order == ["pve01", "nas", "pbs"]
    assert [r.requested for r in sshd.runs] == ["systemctl poweroff"]
    assert eng.host_states["nas"]["shutdown_state"] == "sent"
    sent = [e for e in events if e[0] == EV.HOST_SHUTDOWN_SENT.code]
    assert len(sent) == 3


@pytest.mark.asyncio
async def test_a_failing_ssh_host_is_retried_given_up_loudly_and_blocks_nobody(monkeypatch):
    order: list = []
    _api_recorder(monkeypatch, order)
    async with FakeSshd() as sshd:
        sshd.respond = lambda cmd, stdin: Reply(1, "sudo: a password is required\n")
        eng = Engine(_estate(sshd, sudo="nopasswd"))
        events = _recorder(eng)
        for _ in range(MAX_SHUTDOWN_ATTEMPTS + 1):
            eng.ups_rt["u"].state = _low()
            await eng._evaluate()
    st = eng.host_states["nas"]
    assert st["shutdown_state"] == "failed"
    assert st["shutdown_attempts"] == MAX_SHUTDOWN_ATTEMPTS
    assert "a password is required" in st["last_error"]
    assert len(sshd.runs) == MAX_SHUTDOWN_ATTEMPTS
    assert "pbs" in order and "pve01" in order  # the others went regardless
    assert EV.HOST_SHUTDOWN_FAILED.code in [e[0] for e in events]


@pytest.mark.asyncio
async def test_an_incomplete_ssh_entry_is_critical_and_sends_nothing(monkeypatch):
    order: list = []
    _api_recorder(monkeypatch, order)
    async with FakeSshd() as sshd:
        eng = Engine(_estate(sshd, host_key=""))
        events = _recorder(eng)
        await eng._warn_about_incomplete_entries()
        eng.ups_rt["u"].state = _low()
        await eng._evaluate()
    crit = [e for e in events if e[0] == EV.CONFIG_INCOMPLETE.code]
    assert crit and "host key not confirmed" in crit[0][2]
    assert sshd.logins == [] and sshd.runs == []
    assert eng.host_states["nas"]["shutdown_state"] == "failed"


@pytest.mark.asyncio
async def test_the_self_test_counts_a_working_ssh_login_as_ok(monkeypatch):
    async def api_ok(host, timeout=10, **kw):
        return targets.TestResult(True, "ok", has_power_mgmt=True)

    monkeypatch.setattr(proxmox, "test_connection", api_ok)
    monkeypatch.setattr(pbs, "test_connection", api_ok)
    async with FakeSshd() as sshd:
        h_cfg = _estate(sshd)
        sshd.accounts["ups"].forced_command = "systemctl poweroff"
        eng = Engine(h_cfg)
        events = _recorder(eng)
        ok, msg = await eng.run_selftest_now()
    assert ok, msg
    st = eng.host_states["nas"]
    assert st["credentials_ok"] is True and st["power_mgmt_ok"] is None
    assert st["power_mgmt_verifiable"] is False and host_check_ok(st)
    assert sshd.sessions == 0  # the self-test never ran the (forced) command
    assert EV.SELFTEST_HOST_FAILED.code not in [e[0] for e in events]
    snap = next(h for h in eng.snapshot()["hosts"] if h["id"] == "nas")
    assert host_check_ok(snap)


@pytest.mark.asyncio
async def test_the_self_test_reports_a_broken_ssh_login_as_critical(monkeypatch):
    async def api_ok(host, timeout=10, **kw):
        return targets.TestResult(True, "ok", has_power_mgmt=True)

    monkeypatch.setattr(proxmox, "test_connection", api_ok)
    monkeypatch.setattr(pbs, "test_connection", api_ok)
    async with FakeSshd() as sshd:
        cfg = _estate(sshd)
        sshd.accounts["ups"].keys.clear()
        eng = Engine(cfg)
        events = _recorder(eng)
        ok, _ = await eng.run_selftest_now()
    assert not ok
    failed = [e for e in events if e[0] == EV.SELFTEST_HOST_FAILED.code]
    assert len(failed) == 1 and failed[0][3] == "critical"
    assert not host_check_ok(eng.host_states["nas"])


def test_the_api_targets_self_test_verdict_is_unchanged():
    """host_check_ok must read the old states exactly as before."""
    assert host_check_ok({"credentials_ok": True, "power_mgmt_ok": True})
    assert not host_check_ok({"credentials_ok": True, "power_mgmt_ok": False})
    assert not host_check_ok({"credentials_ok": True, "power_mgmt_ok": None})
    assert not host_check_ok({"credentials_ok": False, "power_mgmt_ok": True})
    assert not host_check_ok({})
    assert not host_check_ok({"credentials_ok": True, "power_mgmt_ok": False,
                              "power_mgmt_verifiable": True})
    assert host_check_ok({"credentials_ok": True, "power_mgmt_ok": None,
                          "power_mgmt_verifiable": False})


@pytest.mark.asyncio
async def test_the_simulation_includes_the_ssh_host_and_sends_nothing():
    async with FakeSshd() as sshd:
        eng = Engine(_estate(sshd))
        result = await simulate.simulate(eng, {"u": "low"})
    down = [r["name"] for r in result["why"] if r["result"] == "down"]
    assert down == ["pve01", "nas", "pbs"]
    assert sshd.logins == [] and sshd.runs == []


@pytest.mark.asyncio
async def test_every_engine_path_takes_a_mixed_estate(monkeypatch):
    """Status, startup checks, self-test warnings, trace and history with an SSH entry:
    any place still reading an API field off every host fails here."""
    async def api_ok(host, timeout=10, **kw):
        return targets.TestResult(True, "ok", has_power_mgmt=True)

    monkeypatch.setattr(proxmox, "test_connection", api_ok)
    monkeypatch.setattr(pbs, "test_connection", api_ok)
    async with FakeSshd() as sshd:
        cfg = _estate(sshd)
        cfg.dry_run = True
        eng = Engine(cfg)
        _recorder(eng)
        eng.snapshot()
        eng.cluster_snapshot()
        await eng._maybe_cluster_startup_check()
        await eng._maybe_node_startup_check()
        await eng._run_selftest(force_log=True)
        eng.ups_rt["u"].state = _low()
        await eng._evaluate()
        eng._trace_tick()
        eng._maybe_record_history()
        await eng.simulate_shutdown()
        snap = eng.snapshot()
    assert {h["id"] for h in snap["hosts"]} == {"pve", "nas", "pbs"}
    assert sshd.runs == []  # dry run


@pytest.mark.asyncio
async def test_the_status_endpoints_take_a_mixed_estate(monkeypatch):
    async with FakeSshd() as sshd:
        monkeypatch.setattr(main, "engine", Engine(_estate(sshd), sandbox=True))
        status = await main.api_status()
        health = await main.api_health()
    body = json.loads(health.body) if hasattr(health, "body") else health
    assert any(h["id"] == "nas" for h in status["hosts"])
    assert body["hosts_total"] == 3


# =========================================================================================
# Status, health, endpoints, secrets — with an SSH entry next to the API targets
# =========================================================================================
def _body(resp) -> dict:
    return json.loads(resp.body) if hasattr(resp, "body") else resp


@pytest.mark.asyncio
async def test_a_broken_ssh_host_changes_neither_the_health_status_nor_its_code(monkeypatch):
    """As for the API targets: a host failing its self-test is reported in hosts_ok, never
    by turning the appliance's own health red (that would page someone for a password)."""
    async def api_ok(host, timeout=10, **kw):
        return targets.TestResult(True, "ok", has_power_mgmt=True)

    monkeypatch.setattr(proxmox, "test_connection", api_ok)
    monkeypatch.setattr(pbs, "test_connection", api_ok)
    async with FakeSshd() as sshd:
        eng = Engine(_estate(sshd))
        _recorder(eng)
        monkeypatch.setattr(main, "engine", eng)
        await eng._run_selftest(force_log=True)
        good = await main.api_health()
        sshd.accounts["ups"].keys.clear()
        await eng._run_selftest(force_log=True)
        bad = await main.api_health()

    g, b = _body(good), _body(bad)
    assert (g["hosts_ok"], g["hosts_selftest_ok"]) == (3, True)
    assert (b["hosts_ok"], b["hosts_selftest_ok"]) == (2, False)
    assert g["status"] == b["status"]
    assert getattr(good, "status_code", 200) == getattr(bad, "status_code", 200)


@pytest.mark.asyncio
async def test_the_host_test_endpoint_logs_in_but_never_runs_the_command(monkeypatch):
    """Through the endpoint, with the form's masked key reconciled from the stored entry,
    against a key restricted to the shutdown command: still no session, no command."""
    async with FakeSshd() as sshd:
        h = _entry(sshd, ups_ids=[])
        sshd.accounts["ups"].forced_command = "systemctl poweroff"
        monkeypatch.setattr(main, "engine", Engine(AppConfig(hosts=[h]), sandbox=True))
        form = json.loads(json.dumps(main._sanitized_config(main.engine.cfg)))["hosts"][0]
        assert form["private_key"] == main.SECRET_PLACEHOLDER
        res = await main.api_test_host(form)

    assert res["ok"] is True and res["power_mgmt_verifiable"] is False
    assert sshd.sessions == 0 and sshd.runs == []
    assert res["authorized_keys"].startswith('restrict,command="systemctl poweroff" ')
    assert res["host_key_offer"] == ""


def test_the_ssh_endpoints_require_a_login(monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(main, "engine", Engine(AppConfig(ui_password_hash="x")))
    client = TestClient(main.app)
    assert client.post("/api/ssh/keygen", json={"name": "x"}).status_code == 401
    assert client.post("/api/test/host", json={"type": "ssh"}).status_code == 401


@pytest.mark.asyncio
async def test_no_ssh_secret_reaches_any_record(monkeypatch):
    """Login password, sudo password and private key: never in an event (log, webhook),
    the status page, the settings page or the outage trace — not even when the server's
    error text is about exactly that password."""
    from app import trace

    async with FakeSshd() as sshd:
        sshd.accounts["ups"] = Account(password="login-pw-123")
        by_key = _entry(sshd, sudo="password", password="sudo-pw-456", ups_ids=["u"])
        by_pw = SshHostConfig(id="pw", name="pw", host="127.0.0.1", port=sshd.port,
                              username="ups", auth="password", password="login-pw-123",
                              host_key=sshd.public_host_key(), ups_ids=["u"])
        sshd.respond = lambda cmd, stdin: Reply(1, "sudo: 1 incorrect password attempt\n")
        cfg = AppConfig(dry_run=False, ups=[SnmpConfig(id="u", name="U", host="10.0.0.1")],
                        hosts=[by_key, by_pw], thresholds=Thresholds(runtime_below_minutes=5))
        eng = Engine(cfg)
        events = _recorder(eng)
        await eng._run_selftest(force_log=True)
        for _ in range(MAX_SHUTDOWN_ATTEMPTS):
            eng.ups_rt["u"].state = _low()
            await eng._evaluate()
        eng._trace_tick()
        await eng._trace_flush(2)
        monkeypatch.setattr(main, "engine", eng)
        status = await main.api_status()
        page = main._sanitized_config(cfg)
        assert any(r.stdin.startswith("sudo-pw-456") for r in sshd.runs)  # it was used

    key_line = by_key.private_key.get_secret_value().splitlines()[1]
    haystack = json.dumps([events, eng.snapshot(), status, page], default=str)
    trace_bytes = trace.TRACE_PATH.read_bytes() if trace.TRACE_PATH.exists() else b""
    for secret in ("login-pw-123", "sudo-pw-456", key_line):
        assert secret not in haystack, secret
        assert secret.encode() not in trace_bytes, secret
    assert any(e[0] == EV.HOST_SHUTDOWN_FAILED.code for e in events)


@pytest.mark.asyncio
async def test_two_api_hosts_sharing_a_url_are_named_without_tripping_over_an_ssh_entry():
    """The duplicate-URL hint reads api_url off the hosts it names. An SSH entry has none:
    it must be skipped, not read — that hint runs at startup and in every self-test."""
    cfg = AppConfig(hosts=[
        PveHostConfig(id="a", name="pve01", api_url="https://10.0.0.11:8006",
                      token_id="t@pve!x", token_secret="s"),
        PveHostConfig(id="b", name="pve02", api_url="https://10.0.0.11:8006/",
                      token_id="t@pve!x", token_secret="s"),
        SshHostConfig(id="nas", name="nas", host="10.0.0.11", username="u"),
    ])
    eng = Engine(cfg, sandbox=True)
    events = _recorder(eng)
    await eng._warn_about_duplicate_api_urls()
    shared = [e for e in events if e[0] == EV.HOSTS_SHARE_API_URL.code]
    assert len(shared) == 1
    assert "pve01, pve02" in shared[0][2] and "nas" not in shared[0][2]


@pytest.mark.asyncio
@pytest.mark.parametrize("gap", [
    {"command_preset": "custom", "command": ""},
    {"username": ""},
    {"auth": "password", "password": ""},
])
async def test_an_incomplete_entry_is_not_even_logged_in(gap):
    """Defence in depth inside the client: an entry missing a piece is refused before any
    connection. Without a command, a login would open a session anyway — and behind a key
    restricted to the shutdown command, ANY session is the shutdown."""
    async with FakeSshd() as sshd:
        sshd.accounts.setdefault("ups", Account()).forced_command = "systemctl poweroff"
        h = _entry(sshd, **gap)
        ok, msg = await ssh.shutdown_node(h, 5)
    assert not ok and msg.startswith("Not sent:")
    assert sshd.logins == [] and sshd.sessions == 0 and sshd.runs == []


@pytest.mark.asyncio
async def test_a_connect_timeout_reports_the_time_it_took_not_the_budget(monkeypatch):
    """Seen in the lab: a powered-off machine gave up after the 10 s connect timeout while
    the message said "within 30s" — the shutdown budget, not what happened."""
    monkeypatch.setattr(ssh, "CONNECT_TIMEOUT_S", 1)
    server, port, never = await silent_tcp_server()
    try:
        h = SshHostConfig(name="x", host="127.0.0.1", port=port, username="u",
                          private_key=ssh.generate_key_pair()[0],
                          host_key=" ".join(ssh.generate_key_pair()[1].split()[:2]))
        ok, msg = await ssh.shutdown_node(h, 30)
    finally:
        never.set()
        server.close()
    assert not ok and msg in ("No answer within 1s.", "No answer within 2s."), msg
