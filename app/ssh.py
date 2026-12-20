"""SSH shutdown target: log in to any machine and run one shutdown command.

Same contract as app/proxmox.py and app/pbs.py, behind app/targets.py: ``shutdown_node``
and ``test_connection`` never raise and never run past their timeout.

Three rules make this safe to point at machines this appliance knows nothing about:

* **The host key is pinned.** Nothing is sent to a server whose key the operator has not
  confirmed (SshHostConfig.host_key), and a key that changed is refused — otherwise a
  password, or the shutdown itself, would go to whatever answers on the address.
* **The test never runs a command.** The recommended setup restricts the entry's key to
  the shutdown command alone (``command="..."`` in authorized_keys), and there EVERY
  command that is executed is the shutdown. So the test connects, checks the host key and
  logs in, and opens no session at all; whether the account may shut the machine down
  can only be proven by doing it, and the result says so (``power_mgmt_verifiable``).
* **Nothing is read from the environment.** asyncssh would otherwise pick up
  ~/.ssh/config, the keys in ~/.ssh and an SSH agent, and a key lying around on the
  appliance (or in a Docker volume) could log in where the configured one cannot.

asyncssh is imported only when an SSH target is actually used. A missing library — an
in-app update whose pip step could not reach the package index — then costs the SSH
targets, with a message saying so, and never the appliance: everything else, including
loading a configuration with SSH entries, works without it.

Copyright 2026 Florian Finder
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Any, Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from .config import SshHostConfig
from .proxmox import CONNECT_TIMEOUT_S, TestResult

log = logging.getLogger("pve-usv.ssh")

# What the stderr of a failed command may contribute to a message: enough to read
# "sudo: a password is required", never a wall of text in the event log.
STDERR_MAX = 300

UNAVAILABLE = (
    "SSH support is not installed on this appliance (Python package asyncssh missing). "
    "Re-run the update with internet access, or install it into the appliance's venv."
)


@dataclass
class SshTestResult(TestResult):
    """TestResult plus what only an SSH check can offer: a host key to confirm."""

    # The server's key in OpenSSH form when none is pinned yet (or it changed): what the
    # form offers to confirm. Empty once the pinned key matched.
    host_key_offer: str = ""
    host_key_fingerprint: str = ""


class _Unavailable(Exception):
    pass


def _asyncssh():
    """The asyncssh module, imported on first use (see the module docstring)."""
    try:
        import asyncssh  # noqa: PLC0415 - deliberately lazy
    except Exception as exc:  # noqa: BLE001 - ImportError, or a broken install
        raise _Unavailable(UNAVAILABLE) from exc
    return asyncssh


# --- keys (cryptography only: works without asyncssh) ----------------------------------
def generate_key_pair(comment: str = "pve-ups") -> tuple[str, str]:
    """A new ed25519 key pair: (private key in OpenSSH form, public key line)."""
    key = ed25519.Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    ).decode("ascii")
    public = key.public_key().public_bytes(
        serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
    ).decode("ascii")
    return private, f"{public} {_safe_comment(comment)}".strip()


def public_key_of(private_key: str, comment: str = "pve-ups") -> str:
    """The public key line for a private key. ValueError if it cannot be used.

    OpenSSH and PEM (PKCS#1/PKCS#8) are accepted; an encrypted key is refused — there is
    nowhere to keep its passphrase, and asking for it at shutdown time is no option.
    """
    data = (private_key or "").strip().encode("ascii", "replace") + b"\n"
    if not data.strip():
        raise ValueError("no private key")
    key: Any = None
    errors = []
    for loader in (serialization.load_ssh_private_key, serialization.load_pem_private_key):
        try:
            key = loader(data, password=None)
            break
        except TypeError:
            raise ValueError("the private key is encrypted - paste an unencrypted key") from None
        except (ValueError, binascii.Error) as exc:
            errors.append(str(exc))
        except Exception as exc:  # noqa: BLE001 - unsupported key type and the like
            errors.append(str(exc))
    if key is None:
        raise ValueError("not a usable private key (" + "; ".join(errors)[:200] + ")")
    try:
        public = key.public_key().public_bytes(
            serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
        ).decode("ascii")
    except Exception as exc:  # noqa: BLE001 - e.g. a key type OpenSSH has no format for
        raise ValueError(f"unsupported key type ({exc})") from None
    return f"{public} {_safe_comment(comment)}".strip()


def fingerprint(public_key: str) -> str:
    """OpenSSH's SHA256 fingerprint of a public key line ("" if it cannot be read)."""
    try:
        blob = base64.b64decode((public_key or "").split()[1], validate=True)
    except (IndexError, ValueError, binascii.Error):
        return ""
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


def _safe_comment(comment: str) -> str:
    # The comment ends up in authorized_keys: one word, printable, no quotes.
    out = "".join(c if c.isalnum() or c in "-_.@" else "-" for c in (comment or ""))
    return out.strip("-")[:64] or "pve-ups"


def authorized_keys_line(host: SshHostConfig) -> str:
    """The line to put into authorized_keys on the target: the key, restricted to the
    shutdown command. Empty without a public key or a command."""
    if not host.public_key or not host.remote_command:
        return ""
    cmd = host.remote_command.replace("\\", "\\\\").replace('"', '\\"')
    return f'restrict,command="{cmd}" {host.public_key}'


# --- connection -------------------------------------------------------------------------
def _host_key_algorithm(host_key: str) -> str:
    try:
        return host_key.split()[0]
    except IndexError:
        return ""


def _options(asyncssh, host: SshHostConfig, connect_timeout: float, pinned) -> dict:
    """Connection options with every environment lookup switched off explicitly.

    Refuses outright without a pinned host key. missing_settings() already keeps such an
    entry from getting here, but this is the one place where a gap would mean trusting
    whatever answers (known_hosts=None switches asyncssh's check off), so it does not rely
    on that.
    """
    if pinned is None:
        raise ValueError("host key not confirmed - nothing is sent to an unverified server")
    opts: dict[str, Any] = {
        "port": host.port,
        "username": host.username,
        "known_hosts": ([pinned], [], []),
        "config": [],              # no ~/.ssh/config
        "agent_path": None,        # no SSH agent
        "agent_forwarding": False,
        "pkcs11_provider": None,
        "client_certs": [],
        "x509_trusted_certs": None,
        "x509_trusted_cert_paths": [],
        "gss_auth": False,
        "gss_kex": False,
        "host_based_auth": False,
        "connect_timeout": connect_timeout,
        "login_timeout": connect_timeout,
    }
    # Offer only the pinned key's type, so a server with several host keys proves itself
    # with the one that was confirmed instead of failing on another type.
    alg = _host_key_algorithm(host.host_key)
    opts["server_host_key_algs"] = (
        ["rsa-sha2-512", "rsa-sha2-256", "ssh-rsa"] if alg == "ssh-rsa" else [alg]
    )
    if host.auth == "password":
        opts.update(
            client_keys=None,
            public_key_auth=False,
            password=host.password.get_secret_value(),
            password_auth=True,
            kbdint_auth=True,
            preferred_auth="keyboard-interactive,password",
        )
    else:
        opts.update(
            client_keys=[asyncssh.import_private_key(host.private_key.get_secret_value())],
            password=None,
            password_auth=False,
            kbdint_auth=False,
            public_key_auth=True,
            preferred_auth="publickey",
        )
    return opts


def _pinned_key(asyncssh, host: SshHostConfig):
    if not host.host_key:
        return None
    return asyncssh.import_public_key(host.host_key)


def _describe(exc: BaseException) -> str:
    """One line for a connection failure, without anything secret in it."""
    name = type(exc).__name__
    text = str(exc).strip() or name
    low = text.lower()
    if name == "HostKeyNotVerifiable" or "host key is not trusted" in low:
        return ("The server's host key does NOT match the confirmed one - refused. If the "
                "machine was reinstalled, confirm its new key with the test button.")
    if name == "PermissionDenied" or "permission denied" in low:
        return "Login refused (permission denied) - check user name, key or password."
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "No answer in time."
    if isinstance(exc, ConnectionRefusedError):
        return "Connection refused - is the SSH server running on this port?"
    if isinstance(exc, OSError):
        return f"Connection failed: {text}"
    return f"{name}: {text}"[:300]


async def fetch_host_key(host: SshHostConfig, timeout: float) -> tuple[str, str]:
    """The server's host key (OpenSSH line, fingerprint), without logging in."""
    asyncssh = _asyncssh()
    key = await asyncio.wait_for(
        asyncssh.get_server_host_key(host.host, host.port, config=[]), timeout=timeout
    )
    if key is None:
        raise ValueError("the server sent no host key")
    line = key.export_public_key("openssh").decode("ascii").strip()
    line = " ".join(line.split()[:2])  # algorithm + key, no comment
    return line, fingerprint(line)


def _not_ready(host: SshHostConfig) -> str:
    missing = host.missing_settings()
    return ("Not sent: " + ", ".join(missing) + ".") if missing else ""


async def shutdown_node(host: SshHostConfig, timeout: float) -> tuple[bool, str]:
    """Run the shutdown command. Never raises; bounded by ``timeout`` (plus targets' grace).

    Success is an exit status of 0 — or the server closing the connection after it
    accepted the command, which is how many systems answer while they go down. A non-zero
    status is a failure with the first part of stderr ("sudo: a password is required").
    """
    not_ready = _not_ready(host)
    if not_ready:
        return False, not_ready
    command = host.remote_command
    started = time.monotonic()
    accepted = False
    try:
        asyncssh = _asyncssh()
        opts = _options(asyncssh, host, min(CONNECT_TIMEOUT_S, timeout),
                        _pinned_key(asyncssh, host))
        async with asyncssh.connect(host.host, **opts) as conn:
            remaining = max(1.0, timeout - (time.monotonic() - started))
            stdin = (host.password.get_secret_value() + "\n") if host.sudo == "password" else None
            proc = await asyncio.wait_for(
                conn.create_process(command, input=stdin, encoding="utf-8",
                                    errors="replace", request_pty=False),
                timeout=remaining,
            )
            accepted = True
            remaining = max(1.0, timeout - (time.monotonic() - started))
            result = await asyncio.wait_for(proc.wait(), timeout=remaining)
    except _Unavailable as exc:
        return False, str(exc)
    except (asyncio.TimeoutError, TimeoutError):
        if accepted:
            return False, (f"The command was sent but did not finish within {timeout:.0f}s; "
                           f"it may still be running.")
        # The time it actually took, not the budget: connecting gives up after
        # CONNECT_TIMEOUT_S already, and "no answer within 30s" after ten seconds sent
        # people looking for a slow server instead of a missing one.
        return False, f"No answer within {time.monotonic() - started:.0f}s."
    except Exception as exc:  # noqa: BLE001 - total by contract
        if accepted:
            # The server dropped the connection after it started the command: the usual
            # way a machine answers while it goes down.
            return True, f"Shutdown command sent; the host closed the connection ({command})."
        return False, _describe(exc)

    status = result.exit_status
    if status == 0:
        return True, f"Shutdown command accepted ({command})."
    if status is None and result.exit_signal is None:
        # Channel closed without a status: the same "going down" as above.
        return True, f"Shutdown command sent; the host closed the connection ({command})."
    err = " ".join(str(result.stderr or "").split())[:STDERR_MAX]
    if status is None:
        return False, f"The command was ended by signal {result.exit_signal[0]}. {err}".strip()
    return False, f"The command failed with exit status {status}: {err or 'no error text'}"


async def test_connection(host: SshHostConfig, timeout: float = 10.0) -> SshTestResult:
    """Host key + login, and nothing else. Never raises; never runs a command.

    Without a confirmed host key the server's key is fetched (no login) and offered for
    confirmation. With one, the connection is opened against it and closed again right
    after the login — no session, so even a key restricted to the shutdown command is
    safe to test.
    """
    try:
        asyncssh = _asyncssh()
    except _Unavailable as exc:
        return SshTestResult(False, str(exc), power_mgmt_verifiable=False)
    if not host.host:
        return SshTestResult(False, "No address.", power_mgmt_verifiable=False)

    if not host.host_key:
        try:
            line, fp = await fetch_host_key(host, timeout)
        except Exception as exc:  # noqa: BLE001 - total by contract
            return SshTestResult(False, _describe(exc), power_mgmt_verifiable=False)
        return SshTestResult(
            False,
            f"The server answers. Its host key has not been confirmed yet: {fp}. Compare "
            f"it with the server's, confirm it and save, then test again.",
            power_mgmt_verifiable=False, host_key_offer=line, host_key_fingerprint=fp,
        )

    missing = [m for m in host.missing_settings() if m != "host key not confirmed"]
    if missing:
        return SshTestResult(False, "Missing: " + ", ".join(missing) + ".",
                             power_mgmt_verifiable=False)

    try:
        opts = _options(asyncssh, host, min(CONNECT_TIMEOUT_S, timeout),
                        _pinned_key(asyncssh, host))
        conn = await asyncio.wait_for(asyncssh.connect(host.host, **opts), timeout=timeout)
        conn.close()
        try:
            await asyncio.wait_for(conn.wait_closed(), timeout=2)
        except Exception:  # noqa: BLE001 - closing is best effort
            pass
    except Exception as exc:  # noqa: BLE001 - total by contract
        result = SshTestResult(False, _describe(exc), power_mgmt_verifiable=False)
        if "does NOT match" in result.message:
            # Offer the key it now presents, so a reinstall can be confirmed from here.
            try:
                result.host_key_offer, result.host_key_fingerprint = await fetch_host_key(
                    host, min(5.0, timeout))
            except Exception:  # noqa: BLE001
                pass
        return result

    how = "key" if host.auth == "key" else "password"
    message = (f"SSH login works ({host.username}@{host.host}, {how}, host key "
               f"{fingerprint(host.host_key)}). Whether this account may shut the machine "
               f"down cannot be checked without doing it; the command is: "
               f"{host.remote_command}")
    if host.hard_command:
        message += (" WARNING: this command looks like a hard power-off, not a shutdown - "
                    "services and file systems would not be stopped cleanly.")
    return SshTestResult(True, message, has_power_mgmt=False, power_mgmt_verifiable=False)
