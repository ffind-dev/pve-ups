"""Is there a newer release? Asked on GitHub, and only when somebody wants to know.

An appliance on a management network is not expected to talk to the internet, so this is
strictly opt-in: a request leaves the machine when the button in the settings is pressed,
or once a day while ``AppConfig.update_check`` is on (off by default, on every
installation). Nothing else in PVE-UPS may call this module, and nothing here downloads or
installs anything.

One HEAD request to the releases page: GitHub answers with a redirect to the newest
release (drafts and pre-releases do not count), whose address ends in the version. The
request says nothing about this appliance, not even which version it runs. It is sent from
here and not from the browser because a browser would add the address of the appliance
(the Origin header).

``check()`` is total, like everything that talks to the network: it never raises and never
outlives its deadline. The result is kept in memory only. A failure is shown next to the
button and logged, never reported as an event: no internet is a normal state here.

Copyright 2026 Florian Finder
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Callable, Optional

import httpx

from . import __version__

log = logging.getLogger("pve-usv.release")

RELEASES_URL = "https://github.com/ffind-dev/pve-ups/releases"
TIMEOUT_S = 10.0
DEADLINE_S = 15.0  # backstop for what httpx does not bound, as in targets.py
INTERVAL_S = 24 * 3600.0
TICK_S = 60.0

# The whole address, not just its end: only a release of this project counts.
_RELEASE_RE = re.compile(re.escape(RELEASES_URL) + r"/tag/v(\d{1,6})\.(\d{1,6})\.(\d{1,6})")

_latest: Optional[tuple[int, int, int]] = None
_checked_at: Optional[float] = None  # wall clock, for the page
_error: Optional[str] = None
_asked: Optional[float] = None  # monotonic, for the interval


def _parse(version: str) -> Optional[tuple[int, int, int]]:
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version)
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=TIMEOUT_S, follow_redirects=False, headers={"User-Agent": "pve-ups"}
    )


async def _ask() -> tuple[int, int, int]:
    async with _client() as client:
        r = await client.head(f"{RELEASES_URL}/latest")
    m = _RELEASE_RE.fullmatch(r.headers.get("location", ""))
    if not r.is_redirect or not m:
        raise ValueError(f"unexpected answer (HTTP {r.status_code})")
    return int(m[1]), int(m[2]), int(m[3])


async def check() -> dict:
    """Ask once, remember the answer and return state(). Never raises, always bounded."""
    global _latest, _checked_at, _error, _asked
    _asked = time.monotonic()
    try:
        latest = await asyncio.wait_for(_ask(), timeout=DEADLINE_S)
    except (asyncio.TimeoutError, TimeoutError):
        error = "no answer in time"
    except ValueError as exc:
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 - DNS, TLS, proxy, no route
        error = f"no connection ({type(exc).__name__})"
    else:
        _latest, _checked_at, _error = latest, time.time(), None
        return state()
    # What an earlier check found stays true, so it is kept.
    _checked_at, _error = time.time(), error
    log.info("Looking for a new release failed: %s", error)
    return state()


def available() -> Optional[str]:
    """The newest release if it is newer than the running version, else None."""
    running = _parse(__version__)
    if _latest is None or running is None or _latest <= running:
        return None
    return "%d.%d.%d" % _latest


def state() -> dict:
    new = available()
    return {
        "available": new,
        "latest": "%d.%d.%d" % _latest if _latest else None,
        # Built from the parsed version, never taken from the answer.
        "url": f"{RELEASES_URL}/tag/v{new}" if new else f"{RELEASES_URL}",
        "checked_at": _checked_at,
        "error": _error,
    }


async def run_daily(wanted: Callable[[], bool]) -> None:
    """Ask once a day for as long as ``wanted()`` says so. Runs until it is cancelled.

    A task of its own: the engine's loop neither starts it nor waits for it.
    """
    while True:
        await asyncio.sleep(TICK_S)
        try:
            due = _asked is None or time.monotonic() - _asked >= INTERVAL_S
            if due and wanted():
                await check()
        except Exception as exc:  # noqa: BLE001 - a side task must not die silently
            log.warning("The daily release check failed: %s", exc)
