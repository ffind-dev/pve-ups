"""apcupsd client: reads a UPS from the network information server (NIS) of apcupsd.

apcupsd is the classic daemon for APC devices on USB or serial cables, and the UPS
manager built into some NAS and firewall systems. With ``NETSERVER on`` it serves its
status report over TCP (default port 3551) — the same report ``apcaccess status`` prints.
Where a UPS is already managed by apcupsd, this reads it without replacing the daemon.
Where the choice is free, NUT remains the recommended way (see the manuals).

The protocol has a single request. Every message in either direction is a frame: a 2-byte
big-endian length, then that many bytes. The client sends ``status``; the server answers
with one frame per report line and ends with a zero-length frame:

    > status
    < APC      : 001,036,0868
    < DATE     : 2026-12-16 22:00:00 +0200
    < STATUS   : ONBATT LOWBATT
    < ...
    < END APC  : 2026-12-16 22:00:01 +0200
    < (empty frame)

Read-only by design: NIS cannot send anything to the UPS, and this module never asks it to.
PVE-UPS does not register with apcupsd either, so apcupsd does not wait for this appliance
before it shuts its own machine down and, typically, switches the UPS output off. Its own
thresholds therefore have to fire later than the ones configured here.

Like the other sources, ``poll()`` never raises: a failure yields ``reachable = False``,
which is an alarm and never a shutdown (fail safe, not fail shutdown).

Contributed in #65 by Michael A. Revenko.
Copyright 2026 Florian Finder
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import struct
from datetime import datetime, timezone
from typing import Optional

from .config import ApcupsdConfig
from .ups import ProbeEntry, ProbeResult, UpsState

log = logging.getLogger("pve-usv.apcupsd")

# Bounds on one answer. A real report is 40-60 lines and about 1.5 KiB, so these only ever
# stop a misbehaving or foreign service on the port from holding memory or the poll.
_MAX_RESPONSE = 128 * 1024
_MAX_FRAMES = 1024

# DATE is when apcupsd last read the UPS, END APC when it wrote this report. Both come from
# the daemon's own clock, so their difference says how old the reading is without trusting
# the clock of this appliance. apcupsd polls every few seconds (POLLTIME, 60 s at most in
# practice); three minutes without a fresh reading means it has lost the UPS in a way it
# does not itself report as COMMLOST.
_MAX_DATA_AGE_S = 180
# The two stamps are taken a moment apart; anything clearly negative is not a clock tick.
_MIN_DATA_AGE_S = -5

# Report fields this module reads. Only these are kept in UpsState.raw, which reaches the
# event log and the unauthenticated status endpoint: a report also names the host, the
# serial number and the daemon's configuration, none of which belongs there.
_FIELDS = (
    "STATUS", "BCHARGE", "TIMELEFT", "LOADPCT", "TONBATT", "LINEV", "NOMINV",
    "NOMPOWER", "MODEL", "SELFTEST", "DATE", "ENDAPC",
)

# field -> (UpsState attribute, unit, upper sanity bound, conversion). Values outside
# 0..bound are dropped rather than clamped: a charge of 250 % is a broken reading, and a
# broken reading must not feed a trigger.
_NUMERIC = {
    "BCHARGE": ("battery_charge_pct", "Percent", 100, int),
    "TIMELEFT": ("runtime_remaining_min", "Minutes", 10080, math.floor),
    "LOADPCT": ("load_pct", "Percent", 1000, int),
    "TONBATT": ("seconds_on_battery", "Seconds", 31536000, int),
    "LINEV": ("input_voltage", "Volts", 10000, lambda n: round(n, 1)),
    "NOMINV": ("input_voltage_nominal", "Volts", 10000, lambda n: round(n, 1)),
    "NOMPOWER": ("power_nominal_w", "Watts", 100000, int),
}

# Fields the manual test reports on, in display order, and the triggers each one feeds
# (see ups.PROBE_TRIGGERS).
_PROBE_FIELDS = ("STATUS", "BCHARGE", "TIMELEFT", "LOADPCT", "TONBATT", "LINEV", "MODEL")
_TRIGGER_FIELDS = {
    "STATUS": ("on_battery", "battery_low"),
    "BCHARGE": ("charge",),
    "TIMELEFT": ("runtime",),
}

# STATUS flags. apcupsd builds the value from flags (TRIM, BOOST, ONLINE, ONBATT, OVERLOAD,
# LOWBATT, REPLACEBATT, NOBATT, SLAVE, SLAVEDOWN) — except for two states that REPLACE the
# whole string (apcstatus.c, strcpy rather than strcat), so neither carries ONLINE/ONBATT:
#   COMMLOST       apcupsd has lost the UPS; everything else in the report is old.
#   SHUTTING DOWN  apcupsd has decided to shut its machine down; see _SHUTTING_DOWN.
_LOW_FLAGS = {"LOWBATT", "NOBATT"}
_STALE_FLAGS = {"COMMLOST", "SLAVEDOWN"}
_SHUTTING_DOWN = "SHUTTING DOWN"

# SELFTEST codes -> readable result. "NO" means there is no result since apcupsd started;
# shown verbatim it read as "the test failed" on the dashboard.
_SELFTEST = {
    "OK": "Passed",
    "BT": "Failed: battery capacity",
    "NG": "Failed: overload",
    "NO": None,
}

# Probe statuses (ups.PROBE_STATUSES) for an answer that cannot be used.
_STALE = "stale"   # apcupsd answers, but its reading of the UPS is not current
_ERROR = "error"   # no answer, or not a usable report at all


class ProtocolError(Exception):
    """The endpoint sent something, but not a usable apcupsd status report."""


class _StaleReport(Exception):
    """apcupsd answered with a complete report whose data it no longer stands behind."""


def _parse_report(data: bytes) -> dict[str, str]:
    """Report lines -> {FIELD: value}. Raises ProtocolError for anything incomplete."""
    records: dict[str, str] = {}
    # ASCII with replacement never raises; a stray byte only spoils the value it sits in.
    for line in data.decode("ascii", errors="replace").splitlines():
        key, sep, value = line.partition(":")
        key = key.strip().upper()
        # The end marker is the one key with a space in it; "ENDAPC" is accepted as well.
        if key == "END APC":
            key = "ENDAPC"
        if not sep or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            continue
        if key in records:
            # A field this module acts on must be unambiguous — two STATUS lines could be
            # two different answers. A duplicate of anything else is ignored: refusing the
            # whole report over a field nobody reads would leave the UPS unmonitored.
            if key in _FIELDS or key == "APC":
                raise ProtocolError(f"apcupsd report repeats the {key} field")
            continue
        records[key] = value.strip()
    if not records.get("APC") or not records.get("ENDAPC"):
        # Both ends of the report must be there; without them a cut-off answer would pass
        # for a complete one.
        raise ProtocolError("Incomplete apcupsd report (APC or END APC line missing)")
    return records


async def _read_report(cfg: ApcupsdConfig, state: UpsState) -> dict[str, str]:
    """One exchange under ONE absolute deadline: connect, request and every frame.

    Bounding each read on its own would not be enough: a server dripping one frame just
    inside the timeout could hold the poll indefinitely, and the engine evaluates every UPS
    behind the slowest one.
    """
    writer = None

    async def exchange() -> dict[str, str]:
        nonlocal writer
        reader, writer = await asyncio.open_connection(cfg.host, cfg.port)
        writer.write(struct.pack("!H", 6) + b"status")
        await writer.drain()
        response = bytearray()
        for _ in range(_MAX_FRAMES):
            first = await reader.readexactly(1)
            # Recorded on the first byte, before anything is validated: a service that
            # answers with garbage has not gone silent (see UpsState.answered), and only
            # silence may arm the comms-loss opt-in.
            state.answered = True
            length = struct.unpack("!H", first + await reader.readexactly(1))[0]
            if length == 0:
                return _parse_report(bytes(response))
            if len(response) + length > _MAX_RESPONSE:
                raise ProtocolError("apcupsd status report is too large")
            response.extend(await reader.readexactly(length))
        raise ProtocolError("apcupsd status report has too many lines")

    try:
        return await asyncio.wait_for(exchange(), timeout=cfg.timeout_s)
    finally:
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
            except (OSError, asyncio.TimeoutError):
                pass


def _number(value: str, unit: str, upper: float) -> Optional[float]:
    """``"83.5 Percent"`` -> 83.5, or None when the value is missing, foreign or insane.

    The unit is matched as the START of the text after the number: apcupsd releases before
    3.14.11 wrote e.g. ``LOADPCT : 15.0 Percent Load Capacity``, and requiring the bare unit
    would silently drop such a value — for BCHARGE or TIMELEFT, a whole trigger.
    """
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?|\.\d+)\s*(.*)", value)
    if not match or not match[2].lower().startswith(unit.lower()):
        return None
    number = float(match[1])
    return number if math.isfinite(number) and 0 <= number <= upper else None


def _timestamp(value: str) -> Optional[datetime]:
    """A report time stamp, or None when it is in no format this module reads.

    apcupsd 3.14 writes ``2026-12-16 22:00:00 +0200``. Older releases used the C library's
    ``Wed Dec 16 22:00:00 CET 2026``; the zone name cannot be parsed portably, but both
    stamps of one report come from the same daemon in the same zone, so it is dropped and
    the two are compared as local times.
    """
    value = value.strip()
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        pass
    parts = value.split()
    if len(parts) == 6:
        try:
            return datetime.strptime(" ".join(parts[:4] + parts[5:]), "%a %b %d %H:%M:%S %Y")
        except ValueError:
            return None
    return None


def _data_age_s(records: dict[str, str]) -> Optional[float]:
    """Seconds between apcupsd's last reading and this report, or None if unknown."""
    date = _timestamp(records.get("DATE", ""))
    end = _timestamp(records.get("ENDAPC", ""))
    if date is None or end is None:
        return None
    try:
        return (end - date).total_seconds()
    except TypeError:  # one stamp carries an offset and the other does not
        return None


def _apply_report(state: UpsState, records: dict[str, str]) -> None:
    """Map a complete report onto ``state``. Raises _StaleReport for unusable data."""
    state.answered = True
    state.raw = {key: records[key] for key in _FIELDS if key in records}
    status = " ".join(records.get("STATUS", "").upper().split())
    flags = set(status.split())
    state.battery_status_detail = f"STATUS={status}"
    state.model = records.get("MODEL") or None
    selftest = records.get("SELFTEST", "").strip()
    state.test_result = _SELFTEST.get(selftest.upper(), selftest or None)

    if status == _SHUTTING_DOWN:
        # apcupsd has decided its battery will not last — battery level, remaining runtime,
        # time on battery, or a shutdown order from its master — and is taking its machine
        # down. With the default configuration it then switches the UPS output off, whatever
        # this appliance is still waiting for. The string replaces ONBATT, so read naively it
        # names no power source, and an unreadable UPS never fires: exactly the moment the
        # hosts most need to go down, they would have stayed up until the power was cut.
        # Honoured as on battery with a low battery, the same rule as NUT's FSD flag
        # (nut._LOW_FLAGS): it can only bring a shutdown forward, never cancel one. Checked
        # before the age of the data on purpose: this is the daemon's decision, not a
        # measurement, and a daemon on its way down may well have stopped polling.
        state.power_source = "battery"
        state.battery_status = "low"
        # The figures that led apcupsd here are still in the report; the event log should
        # carry them. They decide nothing any more — the trigger above already has.
        _apply_numbers(state, records)
        state.reachable = True
        return

    if flags & _STALE_FLAGS:
        # apcupsd has lost the UPS (COMMLOST), or as a network slave its master (SLAVEDOWN).
        # It still answers, so this is "answers, but cannot be read" — like NUT's
        # DATA-STALE: an alarm, and never the comms-loss shutdown, which needs silence.
        raise _StaleReport("apcupsd reports that it has lost contact with the UPS")

    age = _data_age_s(records)
    if age is not None and not _MIN_DATA_AGE_S <= age <= _MAX_DATA_AGE_S:
        raise _StaleReport(
            f"apcupsd's last reading of the UPS is {int(age)} s old (more than "
            f"{_MAX_DATA_AGE_S} s, or the time stamps disagree)"
        )

    on_battery = "ONBATT" in flags
    on_line = "ONLINE" in flags
    if on_battery == on_line:
        # Neither or both. "Unknown" left reachable would read as MAINS (UpsState.on_battery
        # is power_source == "battery"), and mid-outage that clears the running timer and
        # drops a latched trigger — so this is unreadable, as in the NUT and SNMP pollers.
        raise ProtocolError(f"apcupsd STATUS '{status}' names no unambiguous power source")

    state.power_source = "battery" if on_battery else "mains"
    state.battery_status = "low" if flags & _LOW_FLAGS else "normal"
    _apply_numbers(state, records)
    if not on_battery:
        # apcupsd keeps the length of the last outage here; on mains it is not a duration.
        state.seconds_on_battery = None
    state.reachable = True


def _apply_numbers(state: UpsState, records: dict[str, str]) -> None:
    for key, (attribute, unit, upper, convert) in _NUMERIC.items():
        number = _number(records.get(key, ""), unit, upper)
        # A rated power of 0 W is "not known", not a rating; the estimate would be 0 W.
        if number is not None and (key != "NOMPOWER" or number > 0):
            setattr(state, attribute, convert(number))


async def _read(cfg: ApcupsdConfig) -> tuple[UpsState, dict[str, str], str]:
    """Poll once. Returns the state, the report (possibly empty) and the probe status for
    an unusable answer ("" when the reading is usable). Never raises."""
    state = UpsState(last_poll=datetime.now(timezone.utc))
    records: dict[str, str] = {}
    if not cfg.configured:
        state.error = "apcupsd server not configured"
        return state, records, _ERROR
    failure = _ERROR
    try:
        records = await _read_report(cfg, state)
        _apply_report(state, records)
        return state, records, ""
    except _StaleReport as exc:
        state.error = str(exc)
        failure = _STALE
    except ProtocolError as exc:
        state.answered = True
        state.error = str(exc)
    except (asyncio.TimeoutError, TimeoutError):
        # state.answered stays as the exchange left it: a server that sent a byte and then
        # stalled has answered; one that accepted the connection and said nothing has not.
        state.error = f"apcupsd did not answer completely within {cfg.timeout_s:g} s"
    except asyncio.IncompleteReadError as exc:
        state.answered = state.answered or bool(exc.partial)
        state.error = "apcupsd closed the connection before the report was complete"
    except Exception as exc:  # noqa: BLE001 - poller must never crash the loop
        # Refused connection, unknown host, unreachable network: silence, not an answer.
        state.error = f"apcupsd not reachable: {exc or type(exc).__name__}"
    log.warning("apcupsd poll of %s:%s failed: %s", cfg.host, cfg.port, state.error)
    return state, records, failure


async def poll(cfg: ApcupsdConfig) -> UpsState:
    """Poll the UPS once via apcupsd's NIS. Never raises; failures return reachable=False."""
    state, _, _ = await _read(cfg)
    return state


def _describe(key: str, raw: str) -> str:
    """Readable form of one probed field."""
    if key == "STATUS":
        status = " ".join(raw.upper().split())
        if status == _SHUTTING_DOWN:
            return "apcupsd is shutting down -> on battery, battery low"
        flags = set(status.split())
        source = "battery" if "ONBATT" in flags else "mains" if "ONLINE" in flags else "unknown"
        return f"{source}, battery {'low' if flags & _LOW_FLAGS else 'normal'}"
    return raw


def _probe_summary(cfg: ApcupsdConfig, state: UpsState, result: ProbeResult,
                   records: dict[str, str]) -> str:
    """Short English overall diagnosis."""
    where = f"{cfg.host}:{cfg.port}"
    if not state.answered:
        return (
            f"No answer from apcupsd on {where}: {state.error}. Check the address and port, "
            f"that apcupsd runs with NETSERVER on, that its NISIP covers this host (it is "
            f"often 127.0.0.1, which serves the local machine only), and any firewall on "
            f"TCP {cfg.port}."
        )
    if not state.reachable:
        return f"apcupsd on {where} answers, but the reading cannot be used: {state.error}."
    parts = []
    if state.battery_status_detail == f"STATUS={_SHUTTING_DOWN}":
        parts.append(
            "apcupsd is shutting its own machine down (STATUS SHUTTING DOWN). Treated as on "
            "battery with a low battery: the hosts this UPS feeds are due for shutdown."
        )
    missing = [e.name for e in result.entries if e.status == "missing"]
    if missing:
        parts.append(f"{result.ok_count} of {result.total} fields answered on {where}. "
                     f"Not provided: {', '.join(missing)}.")
    else:
        parts.append(f"All {result.total} fields answered on {where}.")
    if _data_age_s(records) is None:
        parts.append("The report's time stamps are in no format this appliance reads, so "
                     "data apcupsd has stopped refreshing cannot be recognised as old.")
    return " ".join(parts)


async def probe(cfg: ApcupsdConfig) -> ProbeResult:
    """Report every field individually — manual test button only. Never raises."""
    result = ProbeResult(total=len(_PROBE_FIELDS))
    if not cfg.configured:
        result.entries = [ProbeEntry(name=key, status="skipped") for key in _PROBE_FIELDS]
        result.summary = "apcupsd server not configured (the host is required)."
        return result

    state, records, failure = await _read(cfg)
    result.reachable = state.reachable
    if not state.reachable:
        result.entries = [
            ProbeEntry(name=key, status=failure or _ERROR, error=state.error)
            for key in _PROBE_FIELDS
        ]
        result.summary = _probe_summary(cfg, state, result, records)
        return result

    for key in _PROBE_FIELDS:
        raw = records.get(key, "")
        usable = bool(raw) and (key not in _NUMERIC or _number(raw, *_NUMERIC[key][1:3]) is not None)
        if not usable:
            result.entries.append(ProbeEntry(name=key, status="missing"))
            result.missing_triggers.extend(_TRIGGER_FIELDS.get(key, ()))
            continue
        result.entries.append(ProbeEntry(name=key, status="ok", raw=raw, value=_describe(key, raw)))
        result.ok_count += 1
    result.summary = _probe_summary(cfg, state, result, records)
    return result
