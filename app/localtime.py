"""The appliance's own time zone, for everything a person reads (#55).

Timestamps are stored in UTC throughout (event log, history, engine state) and stay that
way. What changes is only the presentation: the event log, the history and the webhooks
show the wall-clock time of the appliance — the zone set under Settings (LXC, applied by
the root agent through /etc/localtime) or the ``TZ`` variable (Docker) — instead of UTC or
whatever the browser happens to be set to. One zone for every reader, so a webhook, the
dashboard and a colleague's browser on another continent agree on what "08:29" means.

Total: every function here falls back instead of raising. A time stamp must never be the
reason a notification or a status read fails.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from pathlib import Path

_ZONEINFO_MARK = "zoneinfo/"


def zone_name() -> str:
    """The IANA name of the local zone ("Australia/Brisbane"), or "" when unknown.

    In the order that decides at run time: ``TZ`` (Docker, or an override), the target
    of the /etc/localtime symlink (what the agent sets and timedatectl reads), then
    /etc/timezone (Debian's copy of the same). A bare abbreviation such as "CET" is not
    an IANA name and is not returned — the browser could not use it.
    """
    tz = os.environ.get("TZ", "").strip().lstrip(":")
    if tz and ("/" in tz or tz.upper() == "UTC"):
        if _ZONEINFO_MARK in tz:  # TZ=:/usr/share/zoneinfo/Europe/Berlin
            tz = tz.split(_ZONEINFO_MARK, 1)[1]
        return tz
    try:
        link = os.readlink("/etc/localtime")
        if _ZONEINFO_MARK in link:
            return link.split(_ZONEINFO_MARK, 1)[1]
    except OSError:
        pass
    try:
        name = Path("/etc/timezone").read_text(encoding="utf-8").strip()
        if name and ("/" in name or name.upper() == "UTC"):
            return name
    except OSError:
        pass
    return ""


def now_local() -> datetime:
    """The current time as an aware datetime in the process's local zone."""
    try:
        return datetime.now().astimezone()
    except Exception:  # noqa: BLE001 - never let a clock lookup break a caller
        return datetime.now(timezone.utc)


def format_local(dt: datetime | None = None) -> str:
    """"2026-12-04 08:29:13 AEST (+10:00)" — unambiguous, in the appliance's zone."""
    try:
        local = (dt or now_local()).astimezone()
        offset = local.strftime("%z")
        offset = f"{offset[:3]}:{offset[3:]}" if len(offset) == 5 else offset
        abbrev = local.tzname() or ""
        # Some zones have no abbreviation and report the offset instead ("+10"); then
        # printing both would only say the same thing twice.
        label = f"{abbrev} ({offset})" if abbrev and not abbrev.startswith(("+", "-")) else offset
        return f"{local.strftime('%Y-%m-%d %H:%M:%S')} {label}".rstrip()
    except Exception:  # noqa: BLE001
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def utc_offset_s() -> int:
    """The local zone's current offset from UTC in seconds (fallback for the browser)."""
    try:
        return int(now_local().utcoffset().total_seconds())  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        return -time.timezone
