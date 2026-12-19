"""Dispatch between the UPS source types.

The engine polls through this module and never imports a specific source, so adding a
way to read a UPS is: a model in config.py (a member of the ``UpsSource`` union), a
module with ``poll``/``probe``, a branch here, and the matching i18n keys.

Every source produces the same ``UpsState``, which is why the trigger logic, the host
policy, the fail-safe rules and their whole test suite apply unchanged.

Copyright 2026 Florian Finder
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from . import apcupsd, nut, ups
from .config import ApcupsdConfig, NutConfig, SnmpConfig, UpsBase
from .ups import ProbeResult, UpsState

log = logging.getLogger("pve-usv.sources")

# Headroom over what a source can legitimately spend, exactly like targets.DEADLINE_GRACE_S:
# the source's own finer timeouts are what should normally fire, so their error messages
# survive. This is the backstop for what they do not bound.
POLL_GRACE_S = 5.0


def poll_budget_s(cfg: UpsBase) -> float:
    """Longest a single poll of this source may legitimately take, in seconds.

    Derived from the source's OWN settings rather than from the poll interval. That
    distinction is the whole point: SNMP in "auto" mode may issue two sequential GETs, each
    costing timeout_s x (retries + 1), so ~12 s with the defaults — well past the 8 s
    battery interval and still perfectly healthy. Cutting a poll off at the interval would
    turn working installations into permanently "unreachable" ones, which is an alarm and
    a fail-safe refusal to shut down.

    A profile read one object per request (ups.MibProfile.single_varbind) fits the same
    budget: it pays a round trip per object, and its first timeout ends the poll.
    """
    if isinstance(cfg, SnmpConfig):
        # Two profiles' worth of GETs under "auto", each timeout_s per try plus retries.
        return max(1.0, float(cfg.timeout_s)) * (max(0, int(cfg.retries)) + 1) * 2
    if isinstance(cfg, NutConfig):
        # Login plus the variable list. Each read is bounded individually, but the list
        # loop is not bounded as a whole — a upsd that answers one line just inside the
        # timeout could otherwise hold the poll for the better part of an hour.
        return max(1.0, float(cfg.timeout_s)) * 8
    if isinstance(cfg, ApcupsdConfig):
        # One request under one absolute deadline (apcupsd._read_report), plus up to half
        # a second for closing the connection.
        return float(cfg.timeout_s) + 1.0
    return 10.0


async def poll(cfg: UpsBase) -> UpsState:
    """Read one UPS. Never raises, and never runs longer than its budget plus the grace.

    The bound matters as much as the totality. The engine polls every source in one
    gather and then does everything else — countdowns, host eligibility, the staged
    shutdown — sequentially behind it, so a single source that accepts a connection and
    then goes quiet used to freeze the whole decision engine, for every other UPS too.
    """
    try:
        state = await asyncio.wait_for(
            _poll(cfg), timeout=poll_budget_s(cfg) + POLL_GRACE_S
        )
    except (asyncio.TimeoutError, TimeoutError):
        # Same outcome as any other failed read: unreachable is an alarm, never a shutdown.
        return UpsState(error=f"No answer within {poll_budget_s(cfg) + POLL_GRACE_S:.0f}s")
    except Exception as exc:  # noqa: BLE001 - the poll loop must never see an exception
        log.warning("Poll of %s failed: %s", getattr(cfg, "label", "?"), exc)
        return UpsState(error=str(exc))
    estimate_power(cfg, state)
    return state


def estimate_power(cfg: UpsBase, state: UpsState) -> None:
    """Fill in the watts from load x rated power where the device reports none (#47).

    In one place for every source rather than per module, so SNMP gets the estimate from
    the configured rating exactly as NUT does. Order: what the device measured, then the
    rating the operator entered, then the rating the device reports. Never raises — it
    sits on the poll path, whose contract is that nothing escapes.
    """
    try:
        if state.power_w is not None or state.load_pct is None:
            return
        rated = getattr(cfg, "nominal_power_w", None) or state.power_nominal_w
        if not rated:
            return
        state.power_w = int(round(state.load_pct * rated / 100))
        state.power_estimated = True
    except Exception as exc:  # noqa: BLE001 - informational only, never worth a failed poll
        log.debug("Power estimate for %s failed: %s", getattr(cfg, "label", "?"), exc)


async def _poll(cfg: UpsBase) -> UpsState:
    if isinstance(cfg, ApcupsdConfig):
        return await apcupsd.poll(cfg)
    if isinstance(cfg, NutConfig):
        return await nut.poll(cfg)
    if isinstance(cfg, SnmpConfig):
        return await ups.poll(cfg)
    # Unknown type: stay unreachable, which is an alarm and never a shutdown.
    return UpsState(error=f"Unsupported UPS source type: {getattr(cfg, 'type', '?')}")


def poll_hint(cfg: UpsBase, state: UpsState, result: ProbeResult) -> Optional[str]:
    """Advice for when the production poll and the per-object probe disagree, if any."""
    if isinstance(cfg, SnmpConfig):
        return ups.batching_hint(cfg, state, result)
    return None


async def probe(cfg: UpsBase) -> ProbeResult:
    """Per-object diagnosis for the manual test button. Never raises."""
    if isinstance(cfg, ApcupsdConfig):
        return await apcupsd.probe(cfg)
    if isinstance(cfg, NutConfig):
        return await nut.probe(cfg)
    if isinstance(cfg, SnmpConfig):
        return await ups.probe(cfg)
    return ProbeResult(summary=f"Unsupported UPS source type: {getattr(cfg, 'type', '?')}")


# --- UPS power-off (#45) --------------------------------------------------------------
# The shutdown path waits for this, so it is bounded to a few seconds. A source that has
# no power-off yet answers "unsupported" here (RFC 1628 upsShutdownAfterDelay could slot
# in as an SNMP branch later).
POWER_OFF_BUDGET_S = 8.0
# The power cycle that replaces a pending cut when mains returns first. Named here so the
# engine knows this module only.
CMD_REBOOT = nut.CMD_REBOOT


def _unsupported(cfg: UpsBase) -> nut.PowerOffResult:
    return nut.PowerOffResult(
        False, f"UPS power-off is not supported for {getattr(cfg, 'type', '?')} UPS devices"
    )


async def power_off(cfg: UpsBase, command: str) -> nut.PowerOffResult:
    """Send one power-off command. Never raises, never runs past POWER_OFF_BUDGET_S."""
    if not isinstance(cfg, NutConfig):
        return _unsupported(cfg)
    try:
        return await asyncio.wait_for(nut.power_off(cfg, command), timeout=POWER_OFF_BUDGET_S)
    except (asyncio.TimeoutError, TimeoutError):
        return nut.PowerOffResult(
            False, f"No complete answer within {POWER_OFF_BUDGET_S:g} s — {command} may or "
                   f"may not have reached the UPS."
        )
    except Exception as exc:  # noqa: BLE001 - the shutdown path must never see an exception
        return nut.PowerOffResult(False, f"{command} not sent: {exc}")


async def power_cycle(cfg: UpsBase) -> nut.PowerOffResult:
    """Replace a pending cut with an off-and-on-again. Same bounds as power_off."""
    return await power_off(cfg, CMD_REBOOT)


async def power_off_check(cfg: UpsBase) -> nut.PowerOffResult:
    """LIST CMD and test availability for the UPS form. Read-only, never raises."""
    if not isinstance(cfg, NutConfig):
        return _unsupported(cfg)
    return await nut.power_off_check(cfg)


async def power_off_test(cfg: UpsBase) -> nut.PowerOffResult:
    """The manual countdown test. Never raises; see nut.power_off_test for its bound."""
    if not isinstance(cfg, NutConfig):
        return _unsupported(cfg)
    return await nut.power_off_test(cfg)
