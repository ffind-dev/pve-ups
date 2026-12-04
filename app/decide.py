"""The shutdown decisions as pure functions — shared by the engine and the simulation.

Everything here takes its inputs as arguments and returns an answer: no runtime state,
no clock, no I/O. The engine calls these with what it has just read (Engine._evaluate_hosts,
Engine._decide_failover); the interactive test shutdown (app/simulate.py, #58) calls the
very same functions with a hypothetical state. That is the point of the module: a
simulation that re-implemented the rules would drift from them, and a test that shows
something the real outage would not do is worse than no test.

Total like the rest of the decision path: nothing here raises on a well-typed input.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import groupby
from typing import Callable, Iterable, Mapping, Optional, Sequence, TypeVar

from . import cluster
from .config import HostConfig, PveHostConfig

T = TypeVar("T")


# --- per host: do its feeds make it due? ---------------------------------------------
def host_trigger(
    policy: str,
    feed_ids: Sequence[str],
    known: Iterable[str],
    fired: Mapping[str, str],
    label: Callable[[str], str] = lambda uid: uid,
) -> Optional[str]:
    """Why a host is due, or None while it is not.

    ``feed_ids``: the UPS devices feeding the host (config.feed_ids_for — empty ``ups_ids``
    already resolved to every UPS). ``known``: the UPS ids that exist at run time; a feed
    pointing at anything else is ignored, as it always was. ``fired``: the UPS ids whose
    trigger has fired, with their reason.

    ``all`` (default, redundant PSUs): every known feed must have fired. ``any``: one is
    enough. No known feed at all: never due.
    """
    known_set = set(known)
    feeds = [uid for uid in feed_ids if uid in known_set]
    if not feeds:
        return None
    hit = [uid for uid in feeds if uid in fired]
    ready = len(hit) >= 1 if policy == "any" else len(hit) == len(feeds)
    if not ready:
        return None
    return "; ".join(f"{label(uid)}: {fired[uid]}" for uid in hit)


# --- stages ------------------------------------------------------------------------------
def stage_key(host: HostConfig) -> tuple[bool, int]:
    """Hosts with the same key go down together; ``this_host`` always last, alone."""
    return (bool(host.this_host), host.order)


def stages(items: Sequence[T], host_of: Callable[[T], HostConfig]) -> list[list[T]]:
    """Group items already sorted like ``ordered_hosts()`` into their shutdown stages."""
    return [list(g) for _, g in groupby(items, key=lambda it: stage_key(host_of(it)))]


# --- site failover -----------------------------------------------------------------------
@dataclass
class FailoverDecision:
    """What site failover decided for one cluster (Engine._failover_decision).

    ``partial`` True: a complete site stays up, so only the due nodes go down and HA moves
    the guests. False: no complete site would remain, so the cluster is prepared and goes
    down as a whole — the path every cluster without sites always takes.
    """

    partial: bool
    intact: list[str] = field(default_factory=list)   # sites that stay up complete
    reason: str = ""                                   # why not partial, for the event log
    # A complete site would remain, but the nodes left running could not keep the cluster
    # quorate (#57): three single-node sites, two of them gone, leave one node that HA
    # fences and on which Ceph stops all I/O. The event names that instead of "no site".
    quorum_lost: bool = False


def sites_of(members: Iterable[PveHostConfig]) -> dict[str, list[PveHostConfig]]:
    """Site label -> the members carrying it. Members without a site are left out."""
    out: dict[str, list[PveHostConfig]] = {}
    for m in members:
        if m.cluster_site:
            out.setdefault(m.cluster_site, []).append(m)
    return out


def every_site_loses_a_node(
    sites: Mapping[str, list[PveHostConfig]], going: set[str]
) -> bool:
    """True when no answer about who is online could save any site."""
    return all(any(h.key in going for h in hosts) for hosts in sites.values())


def decide_failover(
    members: list[PveHostConfig],
    going: set[str],
    online: Optional[set[str]],
    secured: Callable[[PveHostConfig], bool],
    info: Optional[cluster.ClusterInfo],
) -> FailoverDecision:
    """Does at least one site stay up complete — every node online and on mains — and do
    the nodes left running keep the cluster quorate?

    ``going``: keys of the members going down in this episode (due now, already fired,
    taken along as a unit). ``online``: node names the cluster reports online, from a node
    that stays up; None when that is unknown. ``secured``: every feed of a host is
    demonstrably on mains. ``info``: the cluster's last inspection (node list, votes,
    monitors). Every doubt answers "full", never "partial".
    """
    sites = sites_of(members)
    # Every site loses a node anyway: no answer about who is online could change the
    # outcome — and with nobody left to ask, report "unreachable, or without quorum" when
    # the plain truth is "both rooms".
    if every_site_loses_a_node(sites, going):
        return FailoverDecision(
            partial=False,
            reason="no site would stay up complete (" + "; ".join(
                f"site {site}: "
                + ", ".join(f"{h.name} going down" for h in hosts if h.key in going)
                for site, hosts in sites.items()
            ) + ")",
        )
    if online is None:
        return FailoverDecision(
            partial=False,
            reason="no node that stays up could confirm which nodes are online "
            "(unreachable, or without quorum)",
        )

    def gap(h: PveHostConfig) -> str:
        if h.key in going:
            return "going down"
        if h.name not in online:
            return "offline"
        if not secured(h):
            return "UPS not confirmed on mains"
        return ""

    intact: list[str] = []
    missing: list[str] = []
    for site, hosts in sites.items():
        bad = [f"{h.name} {gap(h)}" for h in hosts if gap(h)]
        if bad:
            missing.append(f"site {site}: {', '.join(bad)}")
        else:
            intact.append(site)
    if not intact:
        return FailoverDecision(
            partial=False,
            reason="no site would stay up complete (" + "; ".join(missing) + ")",
        )
    # A complete site is necessary, not sufficient (#57): what stays up must also keep the
    # cluster quorate, counted over ALL nodes of the cluster — not only the ones with a
    # site or a card here — and cumulatively over the whole episode. Without the cluster's
    # node list there is nothing to count, and not knowing is a full shutdown.
    if info is None or not info.nodes:
        return FailoverDecision(
            partial=False, quorum_lost=True,
            reason="the cluster's node list is not known, so it cannot be shown that the "
            "nodes left running keep quorum",
        )
    going_names = {m.name for m in members if m.key in going}
    staying = {n for n in online if n not in going_names}
    outlook = cluster.quorum_after(info, staying)
    if not outlook.ok:
        return FailoverDecision(
            partial=False, quorum_lost=True,
            reason=(
                f"site {', '.join(intact)} would stay up complete, but the nodes left "
                f"running ({', '.join(sorted(staying)) or 'none'}) would lose "
                f"{outlook.reason}"
                + (": HA would fence them" if not outlook.corosync_ok else "")
                + ("; Ceph would stop all I/O" if not outlook.mon_ok else "")
            ),
        )
    return FailoverDecision(partial=True, intact=intact)
