"""Fixed event codes: one number per kind of event, explained in the manuals.

Every entry in the event log — and every notification — carries one of the codes below,
next to its English subject line. The subject stays free text (it names the UPS, the
host, the cluster); the code is what stays the same, so a webhook receiver, a SIEM rule
or a support question can refer to "event 3203" instead of matching words that may be
reworded in the next release. Both manuals explain every code under the anchor
``#ev-<code>`` (tests/test_events.py checks that, and that no code is used twice).

Ranges:
    1xxx  UPS and power
    2xxx  hosts and the shutdown itself
    30xx  cluster preparation on the shutdown path
    31xx  cluster checks of the self-test
    32xx  site failover
    4xxx  self-test and configuration of hosts, UPS and thresholds
    5xxx  the appliance itself: settings, updates, notifications

Rules: a code is never reused for a different meaning and never renumbered. A retired
event keeps its number reserved (RETIRED below).

How a call site uses it — the subject is still the first argument of _emit(), so the
three-argument signature (and every test recorder that replaces it) stays as it is::

    await self._emit(EV.UPS_ON_BATTERY(f"Power outage — {name} on battery", ups=u.id),
                     body, db.WARNING)

``params`` are small structured facts (ids, not secrets) stored with the event, so the
log can be filtered by UPS, host or cluster and the outage replay (#59) can reconstruct
what happened without parsing English.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional


class EventSubject(str):
    """A subject line that also carries its event code and structured parameters.

    A ``str`` on purpose: everything downstream — the log line, the event log column, the
    webhook text and the tests comparing subjects — keeps working on the text unchanged.
    """

    code: Optional[int]
    params: dict[str, Any]

    def __new__(cls, text: str, code: Optional[int] = None,
                params: Optional[dict[str, Any]] = None) -> "EventSubject":
        obj = super().__new__(cls, text)
        obj.code = code
        obj.params = dict(params or {})
        return obj


@dataclass(frozen=True)
class EventDef:
    code: int
    key: str
    title: str  # short English title, the heading of the manual entry

    def __call__(self, text: str, **params: Any) -> EventSubject:
        return EventSubject(
            text, self.code, {k: v for k, v in params.items() if v not in (None, "")}
        )


def code_of(subject: object) -> Optional[int]:
    """The event code a subject carries, or None for a plain string. Never raises."""
    code = getattr(subject, "code", None)
    return code if isinstance(code, int) else None


def params_of(subject: object) -> dict[str, Any]:
    params = getattr(subject, "params", None)
    return dict(params) if isinstance(params, dict) else {}


CATALOG: dict[int, EventDef] = {}


class _Registry:
    """Attribute access to the definitions: ``EV.UPS_ON_BATTERY``."""

    def __getattr__(self, key: str) -> EventDef:  # pragma: no cover - only on a typo
        raise AttributeError(f"unknown event {key}")


EV = _Registry()


def _ev(code: int, key: str, title: str) -> None:
    if code in CATALOG or code in RETIRED:
        raise ValueError(f"event code {code} is used twice")
    if key in vars(EV):
        raise ValueError(f"event key {key} is used twice")
    d = EventDef(code, key, title)
    CATALOG[code] = d
    setattr(EV, key, d)


# Codes that once existed and must never be handed out again.
RETIRED: frozenset[int] = frozenset()

# --- 1xxx UPS and power ---------------------------------------------------------------
_ev(1001, "UPS_ON_BATTERY", "Power outage — UPS on battery")
_ev(1002, "UPS_MAINS_RESTORED", "Mains power restored")
_ev(1003, "UPS_TRIGGER_ARMED", "UPS armed the shutdown trigger")
_ev(1004, "BATTERY_TIMER_RESTORED", "On-battery timer restored after a restart")
_ev(1010, "UPS_CONNECTION_LOST", "Network connection to the UPS lost")
_ev(1011, "UPS_CONNECTION_RESTORED", "Network connection to the UPS restored")
_ev(1012, "UPS_UNREACHABLE", "UPS unreachable")
_ev(1013, "UPS_UNREADABLE", "UPS answers, but cannot be read")
_ev(1014, "UPS_UNREACHABLE_LATCHED", "UPS unreachable — trigger stays latched")
_ev(1015, "UPS_UNREACHABLE_COUNTDOWN_HOLD", "UPS unreachable — restored countdown on hold")
_ev(1016, "UPS_UNREACHABLE_COUNTDOWN_CONTINUES", "UPS unreachable — countdown continues")
_ev(1017, "UPS_UNREACHABLE_PROLONGED", "UPS unreachable — shutdown on prolonged loss")
_ev(1020, "UPS_POWER_OFF_SENT", "UPS output power-off sent")
_ev(1021, "UPS_POWER_OFF_FAILED", "UPS output power-off failed")
_ev(1022, "UPS_POWER_OFF_WITHHELD", "UPS output power-off withheld")
_ev(1023, "UPS_POWER_OFF_DRY_RUN", "Dry-run: UPS output power-off would be sent")
_ev(1024, "UPS_POWER_CYCLE_SENT", "Mains back before the cut — UPS power cycle sent")
_ev(1025, "UPS_POWER_CYCLE_FAILED", "Mains back before the cut — no power cycle")
_ev(1026, "UPS_POWER_OFF_TEST", "UPS power-off test")
_ev(1027, "UPS_POWER_OFF_UNDECIDED", "UPS output power-off not sent — outage ended undecided")

# --- 2xxx hosts and the shutdown ------------------------------------------------------
_ev(2001, "HOST_SHUTDOWN_SENT", "Shutdown sent to a host")
_ev(2002, "HOST_SHUTDOWN_RETRY", "Host shutdown failed — retrying")
_ev(2003, "HOST_SHUTDOWN_FAILED", "Host shutdown failed")
_ev(2004, "HOST_SHUTDOWN_DRY_RUN", "Dry-run: shutdown would be triggered")
_ev(2005, "HOST_SHUTDOWN_ABORTED", "Host shutdown aborted")
_ev(2010, "TEST_SHUTDOWN", "Test shutdown executed")
_ev(2011, "APPLIANCE_REARMED", "Appliance re-armed")

# --- 30xx cluster preparation ---------------------------------------------------------
_ev(3001, "CLUSTER_PREPARING", "Cluster: preparing for shutdown")
_ev(3002, "CLUSTER_PREPARED", "Cluster: preparation done")
_ev(3003, "CLUSTER_PREP_FAILED", "Cluster: preparation failed")
_ev(3004, "CLUSTER_PREP_DRY_RUN", "Dry-run: cluster would be prepared")
_ev(3005, "CLUSTER_NOTHING_TO_PREPARE", "Cluster: nothing to prepare")
_ev(3006, "CLUSTER_SHUTDOWN_ABORTED", "Cluster: shutdown aborted")
_ev(3007, "CLUSTER_PARTIAL_SHUTDOWN", "Cluster: only part of the cluster is shut down")
_ev(3008, "CLUSTER_UNREACHABLE_FOR_PREP", "Cluster not reachable for preparation")
_ev(3009, "CLUSTER_PREP_NOT_APPLICABLE", "Cluster preparation does not apply")
_ev(3010, "CLUSTER_GUEST_STOP_SKIPPED", "Cluster: guest shutdown skipped")
_ev(3011, "CLUSTER_STILL_PREPARED", "Cluster still prepared for shutdown")
_ev(3012, "CLUSTER_RESTORED", "Cluster restored")
_ev(3013, "CLUSTER_RESTORE_FAILED", "Cluster restore failed")

# --- 31xx cluster checks of the self-test ---------------------------------------------
_ev(3101, "CLUSTER_OK", "Cluster check ok")
_ev(3102, "CLUSTER_PRIVILEGES_INCOMPLETE", "Cluster: token privileges incomplete")
_ev(3103, "CLUSTER_CEPH_NOT_FOUND", "Cluster: Ceph flags enabled, but no Ceph found")
_ev(3104, "CLUSTER_NO_QUORUM", "Cluster: no quorum")
_ev(3105, "CLUSTER_NODES_NOT_COVERED", "Cluster: not every node is a configured target")
_ev(3106, "CLUSTER_CEPH_FLAGS_STILL_SET", "Cluster: Ceph maintenance flags still set")
_ev(3107, "CLUSTER_HA_STILL_DISARMED", "Cluster: HA is still disarmed")
_ev(3108, "CLUSTER_HA_DISARM_UNAVAILABLE", "Cluster: HA disarm not available")
_ev(3109, "CLUSTER_SHUTDOWN_POLICY", "Cluster: HA shutdown_policy")
_ev(3110, "CLUSTER_MIXED_FEEDS", "Cluster: nodes fed by different UPS devices")
_ev(3111, "CLUSTER_SWITCH_DISAGREEMENT", "Cluster: a switch is not set the same on every node")
_ev(3112, "CLUSTER_NODES_LEFT_OUT", "Cluster: nodes left out of the cluster handling")
_ev(3113, "CLUSTER_GUESTS_UNREADABLE", "Cluster: the guest list cannot be read")
_ev(3114, "CLUSTER_SELF_GUEST_UNKNOWN", "Cluster: this appliance's own guest is unknown")
_ev(3115, "CLUSTER_SELF_ON_CEPH", "Cluster: this appliance runs on Ceph storage")
_ev(3116, "CLUSTER_SELF_NODE_NOT_THIS_HOST", "Cluster: the appliance's node is not 'this host'")
_ev(3117, "CLUSTER_STORAGE_CHECK_UNAVAILABLE", "Cluster: storage check unavailable")
_ev(3118, "CLUSTER_MON_ORDER", "Cluster: MON nodes are not shut down last")

# --- 32xx site failover ---------------------------------------------------------------
_ev(3201, "SITE_PARTIAL_OUTAGE", "Site failover: partial outage")
_ev(3202, "SITE_FULL_NO_COMPLETE_SITE", "Site failover: no complete site left")
_ev(3203, "SITE_FULL_QUORUM_LOST", "Site failover: the rest would lose quorum")
_ev(3210, "SITE_FAILOVER_OFF", "Site failover is off")
_ev(3211, "SITE_APPLIANCE_INSIDE", "Appliance seems to run inside the cluster")
_ev(3212, "SITE_SHARED_UPS", "Two sites share their UPS devices")
_ev(3213, "SITE_SHUTDOWN_POLICY", "Site failover: HA shutdown_policy")
_ev(3214, "SITE_FULL_OUTAGE_UNPREPARED", "Site failover: a full outage cannot be prepared")
_ev(3215, "SITE_REARM_OFF", "Site failover: automatic re-arm is off")
_ev(3216, "SITE_CEPH_QUORUM_LOST", "Ceph loses its quorum without a site")
_ev(3217, "SITE_COROSYNC_QUORUM_LOST", "The rest has no quorum without a site")
_ev(3218, "SITE_PARTIAL_ADD_UP", "Partial outages add up")
_ev(3219, "SITE_UNSITED_NODES", "Nodes without a site")

# --- 4xxx self-test and configuration -------------------------------------------------
_ev(4001, "SELFTEST_HOST_OK", "Self-test of a host ok")
_ev(4002, "SELFTEST_HOST_FAILED", "Self-test of a host failed")
_ev(4003, "HOST_NODE_NAME_MISMATCH", "Host: node name does not match the API")
_ev(4004, "HOST_UNKNOWN_UPS", "Host: unknown UPS assignment")
_ev(4005, "CONFIG_INCOMPLETE", "Incomplete configuration")
_ev(4006, "HOSTS_SHARE_API_URL", "Several hosts share one API URL")
_ev(4007, "SETTING_CORRECTED", "Setting out of range — corrected")
_ev(4008, "BATTERY_RESERVE_SHORT", "Battery reserve shorter than the shutdown")
_ev(4009, "DRY_RUN_ON", "Dry-run is on")
_ev(4010, "UPS_POWER_OFF_NO_HOST", "UPS power-off on, but the UPS feeds no host")

# --- 5xxx the appliance ---------------------------------------------------------------
_ev(5001, "CONFIG_SAVED", "Configuration saved")
_ev(5002, "CONFIG_EXPORTED", "Configuration exported")
_ev(5003, "CONFIG_IMPORTED", "Configuration imported")
_ev(5004, "SYSTEM_SETTINGS_NOT_APPLIED", "System settings not applied")
_ev(5005, "STATE_RESET", "State reset")
_ev(5006, "EVENT_LOG_CLEARED", "Event log cleared")
_ev(5007, "HISTORY_CLEARED", "History cleared")
_ev(5010, "UPDATE_UPLOADED", "Update uploaded")
_ev(5011, "UPDATE_APPLIED", "Update applied")
_ev(5012, "UPDATE_FAILED", "Update failed")
_ev(5020, "WEBHOOK_FAILED", "Webhook delivery failed")
_ev(5021, "EMAIL_FAILED", "E-mail delivery failed")
