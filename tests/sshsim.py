"""An in-process SSH server for the SSH target tests (asyncssh), like nutsim/apcupsdsim.

It records what a real server would see — every login attempt (with the method and the
password it carried), every session channel that is opened, every command and what came
on its stdin — so the tests can assert on the wire, not on the client's opinion of it.

Behaviour per command, set through ``respond(command, stdin) -> Reply``:

* ``Reply(status, stderr)``  exit with this status;
* ``Reply(mode="drop")``     close the connection once the command started (a host
                              going down);
* ``Reply(mode="hang")``     never answer.

``forced_command`` emulates ``command="..."`` in authorized_keys: whatever the client
asks for, that command is what runs.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Callable, Optional

import asyncssh


@dataclass
class Reply:
    status: int = 0
    stderr: str = ""
    mode: str = "exit"  # exit | drop | hang


@dataclass
class Login:
    username: str
    method: str  # password | kbdint | publickey
    secret: str  # the password tried, or the key fingerprint
    accepted: bool


@dataclass
class Run:
    username: str
    requested: Optional[str]  # what the client asked to run (None: a bare session)
    executed: Optional[str]   # what ran (the forced command, if there is one)
    stdin: str


@dataclass
class Account:
    password: Optional[str] = None
    keys: list = field(default_factory=list)  # authorized public key lines
    forced_command: Optional[str] = None


class FakeSshd:
    def __init__(self, *, key_types=("ssh-ed25519",), kbdint_only=False,
                 refuse_sessions=False):
        self.host_keys = [asyncssh.generate_private_key(t) for t in key_types]
        self.accounts: dict[str, Account] = {}
        self.kbdint_only = kbdint_only
        # Log in, then refuse every session: a server that hangs up before the command.
        self.refuse_sessions = refuse_sessions
        self.respond: Callable[[str, str], Reply] = lambda cmd, stdin: Reply()
        self.logins: list[Login] = []
        self.sessions = 0
        self.runs: list[Run] = []
        self._server = None
        self.port = 0
        self._never = asyncio.Event()

    # -- what the tests read ---------------------------------------------------------
    def public_host_key(self, index: int = 0) -> str:
        line = self.host_keys[index].export_public_key("openssh").decode().strip()
        return " ".join(line.split()[:2])

    def passwords_seen(self) -> list[str]:
        return [lg.secret for lg in self.logins if lg.method in ("password", "kbdint")]

    # -- server ----------------------------------------------------------------------
    async def __aenter__(self) -> "FakeSshd":
        sim = self

        class _Server(asyncssh.SSHServer):
            def connection_made(self, conn):
                self._conn = conn

            def begin_auth(self, username):
                self._user = username
                return True

            def password_auth_supported(self):
                return not sim.kbdint_only

            def validate_password(self, username, password):
                ok = sim._check_password(username, password)
                sim.logins.append(Login(username, "password", password, ok))
                return ok

            def kbdint_auth_supported(self):
                return sim.kbdint_only

            def get_kbdint_challenge(self, username, lang, submethods):
                return "", "", "", [("Password: ", False)]

            def validate_kbdint_response(self, username, responses):
                pw = responses[0] if responses else ""
                ok = sim._check_password(username, pw)
                sim.logins.append(Login(username, "kbdint", pw, ok))
                return ok

            def public_key_auth_supported(self):
                return True

            def validate_public_key(self, username, key):
                line = " ".join(key.export_public_key("openssh").decode().split()[:2])
                acct = sim.accounts.get(username)
                ok = bool(acct) and any(
                    " ".join(k.split()[:2]) == line for k in acct.keys
                )
                sim.logins.append(Login(username, "publickey", line, ok))
                return ok

            def session_requested(self):
                sim.sessions += 1
                if sim.refuse_sessions:
                    return False
                conn = self._conn
                user = self._user

                async def handler(proc):
                    await sim._run(proc, conn, user)

                return asyncssh.SSHServerProcess(handler, None, 0, False)

        self._server = await asyncssh.create_server(
            _Server, "127.0.0.1", 0, server_host_keys=self.host_keys
        )
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        self._never.set()
        self._server.close()
        await self._server.wait_closed()

    def _check_password(self, username, password) -> bool:
        acct = self.accounts.get(username)
        return bool(acct and acct.password is not None and password == acct.password)

    async def _run(self, proc, conn, user) -> None:
        requested = proc.command
        acct = self.accounts.get(user) or Account()
        executed = acct.forced_command if acct.forced_command else requested
        stdin = ""
        if executed and "sudo -S" in executed:
            try:
                stdin = await asyncio.wait_for(proc.stdin.readline(), 1.0)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                stdin = ""
        self.runs.append(Run(user, requested, executed, stdin))
        reply = self.respond(executed or "", stdin)
        if reply.mode == "drop":
            conn.abort()
            return
        if reply.mode == "hang":
            await self._never.wait()
            return
        if reply.stderr:
            proc.stderr.write(reply.stderr)
        proc.exit(reply.status)


async def silent_tcp_server():
    """A port that accepts TCP and never says anything (no SSH banner)."""
    never = asyncio.Event()

    async def handle(reader, writer):
        await never.wait()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1], never
