"""Interactive outage simulation (#58) — the real engine, in a sandbox.

There is no second implementation of the shutdown logic here. A simulation is a second
``Engine`` built from a copy of the configuration and driven poll by poll, exactly like
the real one: ``_evaluate()`` decides every trigger, stage, cluster preparation and site
failover with the same code an outage runs through. Only three things are swapped:

* **the outside world** — a ``SandboxIO`` stands in for ``EngineIO``: a shutdown is
  "accepted", a cluster preparation "succeeds", the cluster is the one the last self-test
  saw, and nothing is sent, logged or notified;
* **the clock** — simulated time, through ``engine._CLOCK``, set only inside the
  simulation's own task, so the real engine running next to it never sees it;
* **the UPS readings** — set from the scenario instead of polled. A UPS on battery drains
  linearly from the runtime and charge it reports right now; back on mains it recovers.

The sandbox runs armed (dry-run off), so it shows what a real outage would do, and it
keeps its record in memory with the outage-replay recorder (#59). What the player shows
is therefore literally the event log a real outage would write.

A session is interactive: start it, change a UPS at any moment ("on battery, then
unreachable two minutes later"), and let simulated time run.
"""

from __future__ import annotations

import asyncio
import copy
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Optional

from . import cluster, engine as engine_mod, nut, trace
from .config import HostConfig, Notifications, PveHostConfig
from .ups import UpsState

if TYPE_CHECKING:  # pragma: no cover
    from .engine import Engine

MAINS, BATTERY, LOW, LOST = "mains", "battery", "low", "lost"
SCENARIO_STATES = (MAINS, BATTERY, LOW, LOST)

# A UPS reports "battery low" by itself once this little runtime is left (a typical
# default; the device's own setting is not readable). Below it the engine's
# battery-low trigger fires, as it would on the real device.
LOW_BATTERY_RUNTIME_MIN = 2
# Back on mains, the runtime recovers at a third of the rate it drained.
RECHARGE_RATIO = 1 / 3
# Bounds for one advance call: simulated seconds, and wall-clock seconds spent. The wall
# bound is also what one played-to-the-end scenario may cost in total (run_to_end).
MAX_ADVANCE_S = 12 * 3600
MAX_WALL_S = 5.0


class SandboxIO(engine_mod.EngineIO):
    """The outside world of a simulation: answers like a healthy estate, touches nothing."""

    def __init__(self, session: "SimSession"):
        self.session = session

    async def shutdown(self, host, **kw):
        self.session.down.add(host.name)
        return True, "simulated: the node accepted the shutdown"

    async def test_connection(self, host, **kw):
        raise RuntimeError("not available in a simulation")

    async def verify_node(self, host, **kw):
        raise RuntimeError("not available in a simulation")

    async def inspect(self, host, *args, **kw):
        info = self.session.cluster_info_for(host)
        if info is None:
            return cluster.ClusterInfo(
                reachable=False,
                error="not inspected yet — run the self-test so the simulation knows it",
            )
        return copy.deepcopy(info)

    async def prepare(self, host, *, want_ceph=False, want_disarm=False, want_guests=False,
                      guests=None, self_guest=None, hostname="", **kw):
        steps = []
        if want_disarm:
            steps.append("HA disarmed")
        if want_guests:
            stop = cluster.stop_targets(list(guests or []), self_guest, hostname)
            steps.append(f"{len(stop)} guests stopped")
        if want_ceph:
            steps.append("Ceph flags " + ",".join(cluster.CEPH_MAINTENANCE_FLAGS) + " set")
        return cluster.ActionResult(
            ok=True, message="simulated: " + ("; ".join(steps) or "nothing to do"),
            steps=steps,
        )

    async def restore(self, host, **kw):
        return cluster.ActionResult(ok=True, message="simulated", steps=[])

    async def online_nodes(self, host, **kw):
        # The nodes the last inspection saw online, minus every node this simulation has
        # shut down; a node that is down itself cannot answer.
        if host.name in self.session.down:
            return None
        return [n for n in self.session.online if n not in self.session.down]

    async def notify(self, *args, **kw):
        return None

    def log_event(self, *args, **kw):
        return None

    def prune(self) -> None:
        return None

    async def power_off(self, ups, command: str):
        # The engine logs "would send" in a sandbox and never gets here; kept total anyway.
        return nut.PowerOffResult(False, "not available in a simulation")

    async def power_cycle(self, ups):
        return nut.PowerOffResult(False, "not available in a simulation")


class SimSession:
    """One interactive simulation: a sandboxed engine, its clock and its UPS scenario."""

    def __init__(self, real: "Engine"):
        cfg = real.cfg.model_copy(deep=True)
        cfg.dry_run = False                    # show what a real outage would do
        cfg.notifications = Notifications()
        cfg.history.enabled = False
        self.real_cfg = real.cfg
        # The live engine, asked between steps: a simulation never runs on while a real
        # outage is being handled next to it on the same event loop (#58).
        self.real = real
        self.blocked = False
        self.started = datetime.now(timezone.utc)
        self.now = self.started
        self.step_s = max(1, int(cfg.thresholds.poll_interval_battery_s or 8))
        self.down: set[str] = set()
        self.lock = asyncio.Lock()
        self.used = time.monotonic()
        # The cluster as the last self-test saw it, and who was online then.
        self.clusters = copy.deepcopy(real.cluster_states)
        self.online = sorted({n for i in self.clusters.values()
                              for n in (i.online_nodes or i.nodes)})
        self.stamps = {key: st["cluster_name"] for key, st in real.host_states.items()
                       if st.get("cluster_name")}
        self.engine: "Engine" = engine_mod.Engine(cfg, io=SandboxIO(self), sandbox=True)
        self.engine.cluster_states = copy.deepcopy(real.cluster_states)
        for key, name in self.stamps.items():
            self.engine.host_states.setdefault(key, {})["cluster_name"] = name
        # Per UPS: the scenario state, and the readings the drain starts from — what the
        # UPS reports right now, or nothing where it reports nothing.
        self.state: dict[str, str] = {u.id: MAINS for u in cfg.ups}
        self.runtime: dict[str, Optional[float]] = {}
        self.full_runtime: dict[str, Optional[float]] = {}
        self.charge0: dict[str, Optional[int]] = {}
        self.load: dict[str, Optional[int]] = {}
        for u in cfg.ups:
            rt = real.ups_rt.get(u.id)
            st = rt.state if rt is not None else UpsState()
            r = st.runtime_remaining_min if st.reachable else None
            self.runtime[u.id] = float(r) if r is not None else None
            self.full_runtime[u.id] = float(r) if r is not None else None
            self.charge0[u.id] = st.battery_charge_pct if st.reachable else None
            self.load[u.id] = st.load_pct if st.reachable else None
        self.uninspected = [
            h.name for h in cfg.ordered_hosts()
            if isinstance(h, PveHostConfig) and h.cluster and self.cluster_info_for(h) is None
        ]
        self._baseline_done = False

    # -- helpers ---------------------------------------------------------------------
    def cluster_info_for(self, host: HostConfig) -> Optional[cluster.ClusterInfo]:
        name = self.stamps.get(host.key)
        if name and name in self.clusters:
            return self.clusters[name]
        for info in self.clusters.values():
            if host.name in info.nodes:
                return info
        return None

    def elapsed(self) -> float:
        return (self.now - self.started).total_seconds()

    def set_ups(self, changes: dict[str, str]) -> None:
        for uid, st in (changes or {}).items():
            if uid in self.state and st in SCENARIO_STATES:
                self.state[uid] = st

    def _reading(self, uid: str, dt: float) -> UpsState:
        """This UPS's next reading: drain on battery, recover on mains, silence when lost."""
        st = self.state[uid]
        r, full = self.runtime[uid], self.full_runtime[uid]
        if r is not None:
            if st in (BATTERY, LOW):
                r = max(0.0, r - dt / 60)
            elif st == MAINS and full is not None:
                r = min(full, r + dt / 60 * RECHARGE_RATIO)
            self.runtime[uid] = r
        if st == LOST:
            return UpsState(reachable=False, error="no answer (simulated)", last_poll=self.now)
        charge = None
        if self.charge0[uid] is not None:
            charge = (round(self.charge0[uid] * r / full) if r is not None and full
                      else self.charge0[uid])
        on_battery = st in (BATTERY, LOW)
        low = st == LOW or (on_battery and r is not None and r <= LOW_BATTERY_RUNTIME_MIN)
        return UpsState(
            reachable=True, answered=True, last_poll=self.now,
            power_source="battery" if on_battery else "mains",
            battery_status="low" if low else "normal",
            runtime_remaining_min=int(r) if r is not None else None,
            battery_charge_pct=charge, load_pct=self.load[uid],
        )

    async def _tick(self, dt: float) -> None:
        for uid in self.state:
            rt = self.engine.ups_rt.get(uid)
            if rt is not None:
                rt.state = self._reading(uid, dt)
        await self.engine._evaluate()
        # The sandbox IO answers at once, so _evaluate() never suspends: without this the
        # whole run would hold the event loop, and the REAL engine shares that loop - its
        # polls, its timeouts and a shutdown in flight would all wait for the simulation.
        await asyncio.sleep(0)

    def _real_outage(self) -> bool:
        """Whether the live engine is handling an outage right now. Never raises."""
        try:
            if self.real.outage_active():
                self.blocked = True
        except Exception:  # noqa: BLE001 - in doubt, stop: the real engine comes first
            self.blocked = True
        return self.blocked

    def _events(self) -> int:
        return sum(1 for op in self.engine._trace_buf if op[0] == "record" and op[3] == "event")

    def all_down(self) -> bool:
        hosts = self.engine.cfg.ordered_hosts()
        return bool(hosts) and all(
            self.engine.host_states.get(h.key, {}).get("shutdown_state") == "sent"
            for h in hosts
        )

    # -- driving it --------------------------------------------------------------------
    async def advance(self, seconds: float, until_event: bool = False,
                      wall_deadline: Optional[float] = None) -> None:
        """Let simulated time run, one poll interval per step, through the real engine.

        Stops early once MAX_WALL_S of wall-clock time is spent (or ``wall_deadline``, a
        time.monotonic() value, passes): a simulation is a preview, never a load.
        """
        self.used = time.monotonic()
        seconds = max(0.0, min(float(seconds), MAX_ADVANCE_S))
        clock_token = engine_mod._CLOCK.set(lambda: self.now)
        quiet_token = engine_mod._SANDBOX.set(True)
        wall_end = time.monotonic() + MAX_WALL_S
        if wall_deadline is not None:
            wall_end = min(wall_end, wall_deadline)
        try:
            if not self._baseline_done:
                # One poll with everything on mains before T+0, so the engine has seen the
                # UPS devices answer — a real outage never starts from a cold engine.
                saved = dict(self.state)
                self.state = {u: MAINS for u in self.state}
                self.now = self.started - timedelta(seconds=self.step_s)
                await self._tick(0)
                self.state = saved
                self.now = self.started
                await self._tick(0)
                self._baseline_done = True
                if until_event and self._events():
                    return
            target = self.elapsed() + seconds
            before = self._events()
            while self.elapsed() + self.step_s <= target + 1e-6:
                if time.monotonic() > wall_end or self._real_outage():
                    break
                self.now += timedelta(seconds=self.step_s)
                await self._tick(self.step_s)
                if until_event and self._events() > before:
                    break
        finally:
            engine_mod._SANDBOX.reset(quiet_token)
            engine_mod._CLOCK.reset(clock_token)

    async def run_to_end(self, max_s: Optional[float] = None) -> None:
        """Advance until every host is down or nothing can change any more (tests, API)."""
        deadline = time.monotonic() + MAX_WALL_S
        await self.advance(0, wall_deadline=deadline)
        horizon = max_s if max_s is not None else self._horizon()
        while (self.elapsed() + self.step_s <= horizon and not self.all_down()
               and time.monotonic() < deadline and not self.blocked):
            await self.advance(min(600, horizon - self.elapsed()), wall_deadline=deadline)

    def _horizon(self) -> float:
        cands = [600.0]
        for u in self.engine.cfg.ups:
            th = self.engine.cfg.effective_thresholds(u)
            if self.state[u.id] in (BATTERY, LOW) and self.runtime[u.id] is not None:
                cands.append(self.runtime[u.id] * 60 + 120)
            if th.on_battery_seconds:
                cands.append(th.on_battery_seconds + 120)
            if th.comm_loss_shutdown_after_min:
                cands.append(th.comm_loss_shutdown_after_min * 60 + 120)
        return min(max(cands), MAX_ADVANCE_S)

    # -- the answer -------------------------------------------------------------------
    def result(self) -> dict:
        ops = list(self.engine._trace_buf)
        opened = next((op for op in ops if op[0] == "open"), None)
        outage = {
            "started": opened[2] if opened else self.started.timestamp(),
            "ended": None,
            "topology": opened[3] if opened else self.engine._trace_topology(),
            "records": [
                {"ts": op[2], "kind": op[3], "code": op[4], "data": op[5]}
                for op in ops if op[0] == "record"
            ],
        }
        out = trace.to_steps(outage)
        # Offsets from T+0, not from the moment the recording opened.
        shift = outage["started"] - self.started.timestamp()
        for s in out["steps"]:
            if s["t"] is not None:
                s["t"] = round(s["t"] + shift, 1)
        out.pop("replay", None)
        if out["steps"] and out["steps"][-1]["kind"] == "end":
            out["steps"][-1]["t"] = round(self.elapsed(), 1)
        out["warnings"] = self._warnings()
        out["clock_s"] = round(self.elapsed(), 1)
        out["scenario"] = dict(self.state)
        out["readings"] = {
            uid: {"runtime_min": (int(r) if r is not None else None)}
            for uid, r in self.runtime.items()
        }
        out["all_down"] = self.all_down()
        out["dry_run"] = self.real_cfg.dry_run
        return out

    def _warnings(self) -> list[dict]:
        warnings: list[dict] = []
        if self.uninspected:
            warnings.append({"kind": "uninspected", "hosts": self.uninspected})
        hosts = self.engine.cfg.ordered_hosts()
        down = {h.key for h in hosts
                if self.engine.host_states.get(h.key, {}).get("shutdown_state") == "sent"}
        if not down or len(down) == len(hosts):
            return warnings
        own = [h for h in hosts if h.this_host and h.key in down]
        staying = [h.name for h in hosts if h.key not in down]
        if own:
            warnings.append({"kind": "own_node_down", "host": own[0].name, "staying": staying})
        for name, info in self.clusters.items():
            members = self.engine._cluster_members(info, name)
            keys = {m.key for m in members}
            if not keys & down or keys <= down:
                continue
            gone = {m.name for m in members if m.key in down}
            outlook = cluster.quorum_after(info, set(info.online_nodes or info.nodes) - gone)
            if not outlook.ok:
                # Facts, not an English sentence: the UI words them in its own language.
                warnings.append({
                    "kind": "quorum", "cluster": name, "reason": outlook.reason,
                    "corosync_ok": outlook.corosync_ok, "mon_ok": outlook.mon_ok,
                    "kept": outlook.kept_votes, "total": outlook.total_votes,
                    "mons_up": outlook.mons_up, "mons": outlook.mons_total,
                })
        return warnings


async def simulate(real: "Engine", scenario: dict[str, Any]) -> dict:
    """One scenario, played to its end (all hosts down, or nothing left to happen)."""
    s = SimSession(real)
    s.set_ups({k: str(v) for k, v in (scenario or {}).items()})
    await s.run_to_end()
    return s.result()
