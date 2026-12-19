"""Read-only apcupsd NIS source (TCP, normally 3551)."""
from __future__ import annotations

import asyncio
import logging
import math
import re
import struct
from datetime import datetime, timezone

from .config import ApcupsdConfig
from .ups import ProbeEntry, ProbeResult, UpsState

log = logging.getLogger('pve-usv.apcupsd')
MAX_RESPONSE = 128 * 1024
MAX_FRAMES = 1024
MAX_DATA_AGE_S = 180
# Limit raw output to telemetry, not server identity or arbitrary configuration.
FIELDS = ('STATUS', 'BCHARGE', 'TIMELEFT', 'LOADPCT', 'TONBATT', 'LINEV',
          'NOMPOWER', 'MODEL', 'SELFTEST', 'DATE', 'ENDAPC')
NUMERIC = {
    'BCHARGE': ('battery_charge_pct', 'Percent', 100, int),
    'TIMELEFT': ('runtime_remaining_min', 'Minutes', 10080, math.floor),
    'LOADPCT': ('load_pct', 'Percent', 1000, int),
    'TONBATT': ('seconds_on_battery', 'Seconds', 31536000, int),
    'LINEV': ('input_voltage', 'Volts', 10000, lambda n: round(n, 1)),
    'NOMPOWER': ('power_nominal_w', 'Watts', 100000, int),
}
TRIGGERS = {'STATUS': ('on_battery', 'battery_low'), 'BCHARGE': ('charge',),
            'TIMELEFT': ('runtime',)}


class ProtocolError(Exception):
    """The endpoint sent a response, but it was not usable NIS telemetry."""


def parse_report(data: bytes) -> dict[str, str]:
    try:
        lines = data.decode('ascii', errors='replace').splitlines()
    except UnicodeError as exc:
        raise ProtocolError('Invalid apcupsd status encoding') from exc
    records = {}
    for line in lines:
        key, sep, val = line.partition(':')
        key = key.strip().upper()
        # apcupsd emits 'END APC' on the wire; keep the internal key ENDAPC.
        if key == 'END APC':
            key = 'ENDAPC'
        if not sep or not re.fullmatch(r'[A-Z][A-Z0-9_]*', key):
            continue
        if key in records:
            raise ProtocolError('Duplicate apcupsd status field')
        records[key] = val.strip()
    if not records.get('APC') or not records.get('ENDAPC'):
        raise ProtocolError('Incomplete apcupsd report (APC/ENDAPC missing)')
    return records


async def read_report(cfg: ApcupsdConfig, state: UpsState) -> dict[str, str]:
    """One absolute deadline for connect, request and all response frames."""
    writer = None

    async def exchange():
        nonlocal writer
        reader, writer = await asyncio.open_connection(cfg.host, cfg.port)
        writer.write(struct.pack('!H', 6) + b'status')
        await writer.drain()
        response = bytearray()
        for _ in range(MAX_FRAMES):
            # Record partial headers too: a responding but broken endpoint is not silent.
            first = await reader.readexactly(1)
            state.answered = True
            length = struct.unpack('!H', first + await reader.readexactly(1))[0]
            if length == 0:
                return parse_report(bytes(response))
            if len(response) + length > MAX_RESPONSE:
                raise ProtocolError('Oversized apcupsd status response')
            response.extend(await reader.readexactly(length))
        raise ProtocolError('Too many apcupsd response frames')

    try:
        return await asyncio.wait_for(exchange(), timeout=cfg.timeout_s)
    finally:
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
            except (OSError, asyncio.TimeoutError):
                pass


def number(value: str, unit: str, upper: float):
    match = re.fullmatch(r'\s*(\d+(?:\.\d+)?|\.\d+)\s*' + re.escape(unit) + r'\s*',
                         value, flags=re.I)
    if not match:
        return None
    try:
        n = float(match[1])
    except ValueError:
        return None
    return n if math.isfinite(n) and 0 <= n <= upper else None


def timestamp(value: str):
    # Typical apcupsd date: 2026-12-16 21:15:00 +0200.
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def apply_report(state: UpsState, records: dict[str, str]) -> None:
    state.answered = True
    state.raw = {k: records[k] for k in FIELDS if k in records}
    status = records.get('STATUS', '').upper().strip()
    flags = set(status.split())
    state.battery_status_detail = 'STATUS=' + status
    if flags & {'COMMLOST', 'SLAVEDOWN'}:
        state.error = 'apcupsd reports loss of communication with the UPS'
        return
    # Compare two timestamps from the same daemon, avoiding host clock differences.
    date = timestamp(records.get('DATE', ''))
    end = timestamp(records.get('ENDAPC', ''))
    if date is not None and end is not None:
        try:
            age = (end - date).total_seconds()
        except TypeError:  # one timestamp is timezone-aware and the other is not
            age = None
        if age is not None and (age > MAX_DATA_AGE_S or age < -5):
            state.error = 'apcupsd reports stale or inconsistent UPS timestamps'
            return
    on_battery = bool(flags & {'ONBATT', 'ON-BATT'})
    on_line = 'ONLINE' in flags
    # No inferred power source for ambiguous, unknown, or daemon-shutdown states.
    if on_battery == on_line or 'SHUTTING' in flags:
        state.error = 'apcupsd STATUS does not identify an unambiguous power source'
        return
    state.power_source = 'battery' if on_battery else 'mains'
    state.battery_status = 'low' if flags & {'LOWBATT', 'NOBATT'} else 'normal'
    state.model = records.get('MODEL') or None
    state.manufacturer = 'APC'
    state.test_result = records.get('SELFTEST') or None
    for key, (attribute, unit, upper, convert) in NUMERIC.items():
        value = number(records.get(key, ''), unit, upper)
        if value is not None and (key != 'NOMPOWER' or value > 0):
            setattr(state, attribute, convert(value))
    if not on_battery:
        state.seconds_on_battery = None
    state.reachable = True


async def _read(cfg: ApcupsdConfig):
    state = UpsState(last_poll=datetime.now(timezone.utc))
    records = {}
    if not cfg.configured:
        state.error = 'apcupsd server not configured'
        return state, records
    try:
        records = await read_report(cfg, state)
        apply_report(state, records)
    except asyncio.TimeoutError:
        state.error = f'apcupsd response timed out after {cfg.timeout_s:g} s'
    except ProtocolError as exc:
        state.answered = True
        state.error = str(exc)
    except asyncio.IncompleteReadError as exc:
        state.answered = state.answered or bool(exc.partial)
        state.error = 'apcupsd connection closed before complete status response'
    except Exception as exc:
        state.error = 'apcupsd read failed: ' + type(exc).__name__
        log.debug('apcupsd read failed', exc_info=True)
    return state, records


async def poll(cfg: ApcupsdConfig) -> UpsState:
    state, _ = await _read(cfg)
    return state


async def probe(cfg: ApcupsdConfig) -> ProbeResult:
    state, records = await _read(cfg)
    keys = ('STATUS', 'BCHARGE', 'TIMELEFT', 'LOADPCT', 'TONBATT', 'LINEV', 'MODEL')
    result = ProbeResult(total=len(keys), reachable=state.reachable)
    for key in keys:
        raw = records.get(key)
        if not state.reachable:
            result.entries.append(ProbeEntry(name=key, status='stale' if state.answered else 'error', error=state.error))
        elif raw is None or not raw or (key in NUMERIC and number(raw, NUMERIC[key][1], NUMERIC[key][2]) is None):
            result.entries.append(ProbeEntry(name=key, status='missing'))
            result.missing_triggers.extend(TRIGGERS.get(key, ()))
        else:
            result.entries.append(ProbeEntry(name=key, status='ok', raw=raw, value=raw))
            result.ok_count += 1
    result.summary = (f'{result.ok_count} of {result.total} fields returned by apcupsd.' if state.reachable
                      else f'No usable apcupsd status: {state.error}. Check NETSERVER, NISIP and TCP {cfg.port}.')
    return result
