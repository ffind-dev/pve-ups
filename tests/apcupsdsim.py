"""Minimal fake apcupsd network information server (NIS) — the apcupsd counterpart of
tests/nutsim.py.

Used by tests/test_apcupsd.py, and runnable on its own to click through the wizard without
any UPS hardware::

    python -m tests.apcupsdsim --port 3551 --scenario battery
    # then add a UPS of type "apcupsd", host 127.0.0.1, port 3551

The report is modelled on real apcupsd 3.14.14 output captured in the lab (#65): one frame
per line, keys padded to nine characters, two trailing blanks after every time stamp, a
trailing blank after STATUS flags — and none after "SHUTTING DOWN", which replaces the
whole flag list. ``mode`` makes the server misbehave in the ways the client must survive.
"""

from __future__ import annotations

import argparse
import asyncio
import struct
from datetime import datetime, timedelta
from typing import Optional

# Scenario name -> report fields (in apcupsd's order) on top of BASE.
BASE: dict[str, str] = {
    "HOSTNAME": "lab",
    "VERSION": "3.14.14 (31 May 2016) debian",
    "UPSNAME": "lab-ups",
    "CABLE": "Ethernet Link",
    "DRIVER": "SNMP UPS Driver",
    "UPSMODE": "Stand Alone",
    "MODEL": "Smart-UPS 1500",
    "STATUS": "ONLINE ",
    "LINEV": "231.0 Volts",
    "LOADPCT": "37.0 Percent",
    "BCHARGE": "100.0 Percent",
    "TIMELEFT": "42.0 Minutes",
    "MBATTCHG": "5 Percent",
    "MINTIMEL": "3 Minutes",
    "MAXTIME": "0 Seconds",
    "BATTV": "13.6 Volts",
    "NUMXFERS": "0",
    "TONBATT": "0 Seconds",
    "CUMONBATT": "0 Seconds",
    "XOFFBATT": "N/A",
    "SELFTEST": "NO",
    "STATFLAG": "0x05000008",
    "SERIALNO": "AS1234567890",
    "NOMINV": "230 Volts",
    "NOMPOWER": "1000 Watts",
    "FIRMWARE": "1.0",
}

SCENARIOS: dict[str, dict[str, str]] = {
    # On mains, fully charged.
    "mains": {},
    # Power outage, still plenty of runtime.
    "battery": {"STATUS": "ONBATT ", "LINEV": "0.0 Volts", "BCHARGE": "80.0 Percent",
                "TIMELEFT": "30.0 Minutes", "TONBATT": "60 Seconds"},
    # Outage, the UPS reports a low battery -> immediate trigger.
    "low": {"STATUS": "ONBATT LOWBATT ", "LINEV": "0.0 Volts", "BCHARGE": "12.0 Percent",
            "TIMELEFT": "2.0 Minutes", "TONBATT": "540 Seconds"},
    # apcupsd hit its own threshold and is taking its machine down -> immediate trigger.
    "shutting": {"STATUS": "SHUTTING DOWN", "LINEV": "0.0 Volts", "BCHARGE": "8.0 Percent",
                 "TIMELEFT": "2.0 Minutes", "TONBATT": "23 Seconds"},
    # apcupsd has lost the UPS; the figures are the last ones it had.
    "commlost": {"STATUS": "COMMLOST "},
    # apcupsd stopped refreshing without saying so: DATE ten minutes behind END APC.
    "stale": {"STATUS": "ONBATT ", "BCHARGE": "80.0 Percent", "TIMELEFT": "30.0 Minutes"},
    # An older apcupsd: C-library time stamps and unit texts with a suffix.
    "legacy": {"STATUS": "ONBATT ", "LOADPCT": " 15.0 Percent Load Capacity",
               "BCHARGE": " 80.0 Percent", "TIMELEFT": " 30.0 Minutes"},
}

# How the server behaves on a connection.
MODES = (
    "normal",   # a well-formed report
    "split",    # the same, with frames cut at odd byte boundaries
    "stall",    # accept, read the request, say nothing
    "partial",  # send one byte of a frame header, then nothing
    "close",    # close the connection without a byte
    "garbage",  # answer like a web server
    "drip",     # the report one byte at a time, slowly
    "no_end",   # the report without the terminating empty frame
)


def _stamp(when: datetime, legacy: bool) -> str:
    if legacy:
        return when.strftime("%a %b %d %H:%M:%S CET %Y")
    return when.strftime("%Y-%m-%d %H:%M:%S %z")


def build_report(scenario: str = "mains", extra: Optional[dict[str, str]] = None,
                 now: Optional[datetime] = None) -> list[str]:
    """The report lines of one scenario, each ending in a newline."""
    now = now or datetime.now().astimezone()
    legacy = scenario == "legacy"
    date = now - timedelta(minutes=10) if scenario == "stale" else now - timedelta(seconds=2)
    fields = {**BASE, **SCENARIOS[scenario], **(extra or {})}
    lines = ["APC      : 001,032,0771", f"DATE     : {_stamp(date, legacy)}  "]
    lines += [f"{key:<9}: {value}" for key, value in fields.items()]
    lines.append(f"END APC  : {_stamp(now, legacy)}  ")
    return [line + "\n" for line in lines]


class FakeNis:
    """An apcupsd NIS. Change ``scenario``/``mode``/``extra``/``lines`` at any time."""

    def __init__(self, scenario: str = "mains", mode: str = "normal"):
        self.scenario = scenario
        self.mode = mode
        self.extra: dict[str, str] = {}
        self.lines: Optional[list[str]] = None  # verbatim report instead of a scenario
        self.received: list[bytes] = []          # every request received
        self._server: Optional[asyncio.AbstractServer] = None
        self._handlers: set[asyncio.Task] = set()
        self.port = 0

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> int:
        self._server = await asyncio.start_server(self._serve, host, port)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            for task in list(self._handlers):
                task.cancel()
            await self._server.wait_closed()
            self._server = None

    async def __aenter__(self) -> "FakeNis":
        await self.start()
        return self

    async def __aexit__(self, *_exc) -> None:
        await self.stop()

    def _frames(self) -> bytes:
        lines = self.lines if self.lines is not None else build_report(self.scenario, self.extra)
        out = b"".join(struct.pack("!H", len(b)) + b for b in (ln.encode() for ln in lines))
        return out if self.mode == "no_end" else out + b"\x00\x00"

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._handlers.add(task)
        try:
            if self.mode == "close":
                return
            length = struct.unpack("!H", await reader.readexactly(2))[0]
            self.received.append(await reader.readexactly(length))
            if self.mode == "stall":
                await reader.read()
            elif self.mode == "partial":
                writer.write(b"\x00")
                await writer.drain()
                await reader.read()
            elif self.mode == "garbage":
                writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
            elif self.mode == "drip":
                for byte in self._frames():
                    writer.write(bytes([byte]))
                    await writer.drain()
                    await asyncio.sleep(0.05)
            elif self.mode == "split":
                data = self._frames()
                for i in range(0, len(data), 7):
                    writer.write(data[i:i + 7])
                    await writer.drain()
            else:
                writer.write(self._frames())
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.CancelledError):
            pass
        finally:
            writer.close()
            if task is not None:
                self._handlers.discard(task)


async def _main() -> None:
    ap = argparse.ArgumentParser(description="Fake apcupsd NIS for development")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=3551)
    ap.add_argument("--scenario", default="mains", choices=sorted(SCENARIOS))
    args = ap.parse_args()

    server = FakeNis(args.scenario)
    port = await server.start(args.host, args.port)
    print(f"fake apcupsd NIS on {args.host}:{port}, scenario '{args.scenario}'")
    print("Ctrl-C to stop.")
    try:
        await asyncio.Event().wait()
    finally:
        await server.stop()


if __name__ == "__main__":
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
