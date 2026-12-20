"""The shutdown path as one piece — from a UPS reading to the HTTP request that stops a host.

Most engine tests replace targets.shutdown() and the client tests run on their own, so a
change at the seam between them (a renamed argument, a different path, a lost header)
would leave every one of them green while no shutdown leaves the appliance any more. The
tests here deliberately cross those seams:

1. end to end, dry-run OFF: a fake UPS source -> the real engine -> targets -> the PVE/PBS
   clients -> real httpx, with only the network replaced (httpx.MockTransport);
2. the poll loop itself (Engine._loop), which no other test runs;
3. source parity: SNMP, NUT and apcupsd must mean the same thing for the same situation;
4. safety invariants over seeded random sequences of readings;
5. the failure paths of the clients and of the engine's state file;
6. a mixed estate: Proxmox VE/Backup Server over real httpx and an SSH target over a real
   SSH connection (tests/sshsim.py) in ONE run — same stage, later stage, this_host — so
   neither kind of target can hold up, latch or silence the other.
"""

import asyncio
import json
import random
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from pysnmp.proto.rfc1902 import Integer

from app import apcupsd, cluster, nut, sources, ssh, targets, ups
from app import engine as engine_mod
from app.config import (
    ApcupsdConfig,
    AppConfig,
    NutConfig,
    NutPowerOff,
    PbsHostConfig,
    PveHostConfig,
    SnmpConfig,
    SshHostConfig,
    Thresholds,
)
from app.engine import MAX_SHUTDOWN_ATTEMPTS, Engine, EngineIO
from app.events import EV, code_of
from app.proxmox import NodeVerdict, TestResult
from app.ups import UpsState

from apcupsdsim import FakeNis, build_report  # tests/ is on sys.path under pytest
from sshsim import Account, FakeSshd, Reply, silent_tcp_server


async def _until(cond, timeout: float = 5.0, step: float = 0.01) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(step)


def _recorder(eng: Engine) -> list:
    events: list = []

    async def rec(subject, body, severity):
        events.append((code_of(subject), str(subject), body, severity))

    eng._emit = rec  # type: ignore[assignment]
    return events


def _codes(events) -> list:
    return [e[0] for e in events]


# =========================================================================================
# 1. End to end, dry-run off: UPS reading -> engine -> targets -> client -> HTTP request
# =========================================================================================
class FakeApi:
    """Every PVE/PBS API of the estate, behind httpx.MockTransport. Real httpx builds each
    request — URL, headers, form body — so what is asserted is what would hit the wire."""

    def __init__(self):
        self.requests: list[dict] = []
        self.behaviour: dict = {}  # API host -> callable(request) -> Response (or awaitable)
        self.t0 = time.monotonic()

    async def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append({
            "host": request.url.host,
            "method": request.method,
            "path": request.url.path,
            "auth": request.headers.get("authorization"),
            "body": request.content,
            "t": time.monotonic() - self.t0,
        })
        act = self.behaviour.get(request.url.host)
        if act is not None:
            result = act(request)
            if asyncio.iscoroutine(result):
                result = await result
            return result
        return httpx.Response(200, json={"data": "UPID:node:0001:shutdown"})

    def posts(self, host=None) -> list[dict]:
        return [r for r in self.requests
                if r["method"] == "POST" and (host is None or r["host"] == host)]


@pytest.fixture
def api(monkeypatch) -> FakeApi:
    fake = FakeApi()
    real_client = httpx.AsyncClient

    def client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(fake.handler)
        return real_client(*args, **kwargs)

    # app.proxmox and app.pbs both call httpx.AsyncClient(...) through the module.
    monkeypatch.setattr(httpx, "AsyncClient", client)
    return fake


def _estate(**th) -> AppConfig:
    """Two PVE nodes in stage 1, a PBS in stage 2, the appliance's own node last."""
    return AppConfig(
        dry_run=False,
        selftest_enabled=False,
        thresholds=Thresholds(host_shutdown_timeout_s=5, **th),
        ups=[ApcupsdConfig(id="a", name="Rack", host="127.0.0.1")],
        hosts=[
            PveHostConfig(name="pve01", api_url="https://10.0.0.11:8006", order=1,
                          token_id="ups@pve!sd", token_secret="s1", ups_ids=["a"]),
            PveHostConfig(name="pve02", api_url="https://10.0.0.12:8006", order=1,
                          token_id="ups@pve!sd", token_secret="s2", ups_ids=["a"]),
            PbsHostConfig(name="backup", api_url="https://10.0.0.20:8007", order=2,
                          token_id="ups@pbs!sd", token_secret="s3", ups_ids=["a"]),
            PveHostConfig(name="self", api_url="https://10.0.0.13:8006", this_host=True,
                          token_id="ups@pve!sd", token_secret="s4", ups_ids=["a"]),
        ],
    )


async def _poll_into(eng: Engine, nis: FakeNis, scenario: str) -> None:
    nis.scenario = scenario
    eng.ups_rt["a"].state = await sources.poll(
        ApcupsdConfig(id="a", host="127.0.0.1", port=nis.port, timeout_s=1))
    await eng._evaluate()


@pytest.mark.asyncio
async def test_a_low_battery_reaches_every_api_with_the_exact_request(api):
    eng = Engine(_estate())
    events = _recorder(eng)
    async with FakeNis() as nis:
        await _poll_into(eng, nis, "mains")
        await _poll_into(eng, nis, "battery")
        assert api.requests == []  # an outage alone, before any threshold, sends nothing
        await _poll_into(eng, nis, "low")

    posts = api.posts()
    assert len(posts) == 4, posts
    by_host = {p["host"]: p for p in posts}
    for ip, secret in (("10.0.0.11", "s1"), ("10.0.0.12", "s2"), ("10.0.0.13", "s4")):
        assert by_host[ip]["path"] == "/api2/json/nodes/localhost/status"
        assert by_host[ip]["auth"] == f"PVEAPIToken=ups@pve!sd={secret}"
        assert by_host[ip]["body"] == b"command=shutdown"
    pbs = by_host["10.0.0.20"]
    assert pbs["path"] == "/api2/json/nodes/localhost/status"
    assert pbs["auth"] == "PBSAPIToken=ups@pbs!sd:s3"  # colon, not "=" (#9/#16/#19)
    assert pbs["body"] == b"command=shutdown"

    # Stages in order: both order-1 nodes, then the PBS, then the appliance's own node.
    order = [p["host"] for p in posts]
    assert set(order[:2]) == {"10.0.0.11", "10.0.0.12"}
    assert order[2:] == ["10.0.0.20", "10.0.0.13"]

    assert eng.shutdown_triggered
    assert all(eng.host_states[h.key]["shutdown_state"] == "sent" for h in eng.cfg.hosts)
    assert _codes(events).count(EV.HOST_SHUTDOWN_SENT.code) == 4


@pytest.mark.asyncio
async def test_a_host_is_asked_once_and_nothing_is_sent_on_mains(api):
    eng = Engine(_estate())
    _recorder(eng)
    async with FakeNis() as nis:
        for _ in range(3):
            await _poll_into(eng, nis, "mains")
        assert api.requests == []
        await _poll_into(eng, nis, "low")
        sent = len(api.posts())
        for _ in range(3):
            await _poll_into(eng, nis, "low")
    assert len(api.posts()) == sent == 4  # latched: no second shutdown per host


@pytest.mark.asyncio
async def test_apcupsd_shutting_down_reaches_the_apis(api):
    """The #65 case end to end: thresholds that would not fire for half an hour, and
    apcupsd deciding its battery will not last."""
    eng = Engine(_estate(on_battery_seconds=None, runtime_below_minutes=5,
                         charge_below_percent=None, on_battery_low=False))
    _recorder(eng)
    async with FakeNis() as nis:
        await _poll_into(eng, nis, "battery")
        assert api.requests == []
        await _poll_into(eng, nis, "shutting")
    assert {p["host"] for p in api.posts()} == {"10.0.0.11", "10.0.0.12", "10.0.0.20", "10.0.0.13"}


@pytest.mark.asyncio
async def test_a_shared_api_url_keeps_the_node_name_in_the_path(api):
    cfg = _estate()
    cfg.hosts = [
        PveHostConfig(name="pve01", api_url="https://10.0.0.11:8006", token_id="t@pve!x",
                      token_secret="s", ups_ids=["a"]),
        PveHostConfig(name="pve02", api_url="https://10.0.0.11:8006", token_id="t@pve!x",
                      token_secret="s", ups_ids=["a"]),
    ]
    eng = Engine(cfg)
    _recorder(eng)
    async with FakeNis() as nis:
        await _poll_into(eng, nis, "low")
    assert sorted(p["path"] for p in api.posts()) == [
        "/api2/json/nodes/pve01/status", "/api2/json/nodes/pve02/status"]


@pytest.mark.asyncio
async def test_a_refused_first_form_is_retried_with_the_other(api):
    """403 for /nodes/localhost (a token scoped to /nodes/<name>) -> the named form."""
    api.behaviour["10.0.0.11"] = lambda r: (
        httpx.Response(403, text="permission check failed")
        if r.url.path.endswith("/nodes/localhost/status") else httpx.Response(200, json={"data": "x"}))
    eng = Engine(_estate())
    _recorder(eng)
    async with FakeNis() as nis:
        await _poll_into(eng, nis, "low")
    paths = [p["path"] for p in api.posts("10.0.0.11")]
    assert paths == ["/api2/json/nodes/localhost/status", "/api2/json/nodes/pve01/status"]
    state = eng.host_states[eng.cfg.hosts[0].key]
    assert state["shutdown_state"] == "sent"


@pytest.mark.asyncio
async def test_a_failing_host_is_retried_then_given_up_loudly(api):
    api.behaviour["10.0.0.11"] = lambda r: httpx.Response(500, text="pveproxy busy")
    cfg = _estate()
    cfg.hosts = [cfg.hosts[0]]  # pve01 alone: one attempt per poll
    eng = Engine(cfg)
    events = _recorder(eng)
    async with FakeNis() as nis:
        for _ in range(MAX_SHUTDOWN_ATTEMPTS):
            await _poll_into(eng, nis, "low")
        before = len(api.posts())
        await _poll_into(eng, nis, "low")
    state = eng.host_states[cfg.hosts[0].key]
    assert state["shutdown_state"] == "failed"
    assert state["shutdown_attempts"] == MAX_SHUTDOWN_ATTEMPTS
    assert "HTTP 500" in state["last_error"]
    assert _codes(events).count(EV.HOST_SHUTDOWN_RETRY.code) == MAX_SHUTDOWN_ATTEMPTS - 1
    assert EV.HOST_SHUTDOWN_FAILED.code in _codes(events)
    assert len(api.posts()) == before  # given up: no further requests this episode


@pytest.mark.asyncio
async def test_a_hanging_host_holds_neither_its_peer_nor_the_next_stage(api, monkeypatch):
    """One API that accepts and then says nothing. Its stage peer goes at once, the next
    stage waits at most for the hard deadline, and the appliance's own node still goes."""
    monkeypatch.setattr(targets, "DEADLINE_GRACE_S", 0.2)
    never = asyncio.Event()

    async def hang(_request):
        await never.wait()

    api.behaviour["10.0.0.12"] = hang
    cfg = _estate()
    cfg.thresholds.host_shutdown_timeout_s = 1
    eng = Engine(cfg)
    _recorder(eng)
    async with FakeNis() as nis:
        nis.scenario = "low"
        eng.ups_rt["a"].state = await sources.poll(
            ApcupsdConfig(id="a", host="127.0.0.1", port=nis.port, timeout_s=1))
    api.t0 = time.monotonic()
    started = time.monotonic()
    try:
        # Our own outer bound: without targets' deadline this would wait for ever, and a
        # suite that hangs is a much worse failure report than one that fails.
        await asyncio.wait_for(eng._evaluate(), timeout=10)
    except asyncio.TimeoutError:
        pytest.fail("a hanging API held the shutdown sweep: the per-target deadline is gone")
    elapsed = time.monotonic() - started

    t = {p["host"]: p["t"] for p in api.posts()}
    assert t["10.0.0.11"] < 0.5             # the peer was not held back
    assert 0.9 < t["10.0.0.20"] < 2.0       # next stage: after the deadline, not later
    assert "10.0.0.13" in t                 # the appliance's own node still went
    assert elapsed < 4.5                    # hang + its one retry before this_host, bounded
    hung = eng.host_states[cfg.hosts[1].key]
    assert hung["shutdown_state"] == "failed" and "gave up" in hung["last_error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("respond, expect", [
    (lambda r: httpx.Response(403, text="no Sys.PowerManagement"), "HTTP 403"),
    (lambda r: (_ for _ in ()).throw(httpx.ConnectError("connection refused")), "Error:"),
])
async def test_pbs_failures_are_reported_never_raised(api, respond, expect):
    api.behaviour["10.0.0.20"] = respond
    cfg = _estate()
    cfg.hosts = [cfg.hosts[2]]
    eng = Engine(cfg)
    events = _recorder(eng)
    async with FakeNis() as nis:
        await _poll_into(eng, nis, "low")
    state = eng.host_states[cfg.hosts[0].key]
    assert state["shutdown_state"] == "failed" and expect in state["last_error"]
    assert EV.HOST_SHUTDOWN_RETRY.code in _codes(events)


@pytest.mark.asyncio
async def test_pve_connection_errors_are_reported_never_raised(api):
    def refuse(_request):
        raise httpx.ConnectError("connection refused")

    api.behaviour["10.0.0.11"] = refuse
    cfg = _estate()
    cfg.hosts = [cfg.hosts[0]]
    eng = Engine(cfg)
    _recorder(eng)
    async with FakeNis() as nis:
        await _poll_into(eng, nis, "low")
    state = eng.host_states[cfg.hosts[0].key]
    assert state["shutdown_state"] == "failed" and "Error:" in state["last_error"]


# =========================================================================================
# 2. The poll loop itself
# =========================================================================================
class RecordingIO(EngineIO):
    """Answers like a healthy estate, records every shutdown, touches nothing."""

    def __init__(self):
        self.shutdowns: list[str] = []

    async def shutdown(self, host, **kw):
        self.shutdowns.append(host.name)
        return True, "accepted"

    async def test_connection(self, host, **kw):
        return TestResult(ok=True, message="ok", has_power_mgmt=True)

    async def verify_node(self, host, **kw):
        return NodeVerdict()

    async def inspect(self, host, *args, **kw):
        return cluster.ClusterInfo(reachable=False, error="not a cluster")

    async def notify(self, *args, **kw):
        return None

    def log_event(self, *args, **kw):
        return None

    def prune(self) -> None:
        return None


MAINS = dict(reachable=True, answered=True, power_source="mains", battery_status="normal",
             battery_charge_pct=100, runtime_remaining_min=40)
LOW = dict(reachable=True, answered=True, power_source="battery", battery_status="low",
           battery_charge_pct=10, runtime_remaining_min=2)


def _loop_engine(monkeypatch, readings: dict, normal=0.2, battery=0.02):
    cfg = AppConfig(
        dry_run=False,
        selftest_enabled=False,
        ups=[SnmpConfig(id="a", host="10.9.0.1"), SnmpConfig(id="b", host="10.9.0.2")],
        hosts=[
            PveHostConfig(name="h-a", api_url="https://10.9.1.1:8006", ups_ids=["a"]),
            PveHostConfig(name="h-b", api_url="https://10.9.1.2:8006", ups_ids=["b"]),
        ],
    )
    # Below the config's own floor of 1 s, so the loop turns over within a test.
    cfg.thresholds.poll_interval_normal_s = normal
    cfg.thresholds.poll_interval_battery_s = battery
    io = RecordingIO()
    eng = Engine(cfg, io=io)
    calls: list = []

    async def fake_poll(u):
        calls.append((u.id, time.monotonic()))
        reading = readings[u.id]
        if isinstance(reading, Exception):
            raise reading
        return UpsState(model=u.id.upper(), last_poll=datetime.now(timezone.utc), **reading)

    monkeypatch.setattr(engine_mod, "poll", fake_poll)
    return eng, io, calls


@pytest.mark.asyncio
async def test_the_loop_assigns_each_reading_to_its_own_ups(monkeypatch):
    eng, io, _ = _loop_engine(monkeypatch, {"a": MAINS, "b": MAINS})
    eng.start()
    try:
        await _until(lambda: eng.ups_rt["a"].state.model and eng.ups_rt["b"].state.model)
        assert eng.ups_rt["a"].state.model == "A"
        assert eng.ups_rt["b"].state.model == "B"
    finally:
        await eng.stop()
    assert eng._task.done()
    assert io.shutdowns == []


@pytest.mark.asyncio
async def test_a_source_that_raises_costs_only_itself(monkeypatch):
    readings = {"a": MAINS, "b": RuntimeError("driver exploded")}
    eng, io, calls = _loop_engine(monkeypatch, readings)
    eng.start()
    try:
        await _until(lambda: sum(1 for c in calls if c[0] == "a") >= 3)
        b = eng.ups_rt["b"].state
        assert not b.reachable and "driver exploded" in b.error
        assert eng.ups_rt["a"].state.reachable  # the other UPS kept its reading
        # And the loop keeps going: an outage on "a" still shuts its host down.
        readings["a"] = LOW
        await _until(lambda: "h-a" in io.shutdowns)
    finally:
        await eng.stop()
    assert io.shutdowns == ["h-a"]  # "b" raised — that is an alarm, never a shutdown


@pytest.mark.asyncio
async def test_the_loop_switches_to_the_battery_cadence(monkeypatch):
    readings = {"a": MAINS, "b": MAINS}
    eng, _, calls = _loop_engine(monkeypatch, readings, normal=0.25, battery=0.02)
    eng.start()
    try:
        await asyncio.sleep(0.6)
        on_mains = sum(1 for c in calls if c[0] == "a")
        readings["a"] = dict(MAINS, power_source="battery")  # outage, no threshold hit
        await _until(lambda: eng.ups_rt["a"].on_battery_since is not None)
        mark = len(calls)
        await asyncio.sleep(0.6)
        on_battery = sum(1 for c in calls[mark:] if c[0] == "a")
    finally:
        await eng.stop()
    assert on_mains <= 4
    assert on_battery >= 3 * on_mains  # countdown polled fast, as it must be


@pytest.mark.asyncio
async def test_stop_ends_the_loop_even_mid_wait(monkeypatch):
    eng, _, _ = _loop_engine(monkeypatch, {"a": MAINS, "b": MAINS}, normal=30, battery=8)
    eng.start()
    await asyncio.sleep(0.1)
    started = time.monotonic()
    await eng.stop()
    assert eng._task.done() and time.monotonic() - started < 1.0


# =========================================================================================
# 3. Source parity: the same situation means the same thing, whichever source reports it
# =========================================================================================
def _snmp(values: dict) -> UpsState:
    state = UpsState()
    ups._map_state(state, ups.RFC1628, {k: Integer(v) for k, v in values.items()})
    return state


def _nut(variables: dict) -> UpsState:
    state = UpsState()
    try:
        nut._apply_variables(state, variables)
    except Exception:  # noqa: BLE001 - mirrors nut.poll(): an unusable answer
        state.answered = True
    return state


def _apc(scenario: str, extra=None, drop=()) -> UpsState:
    lines = [ln for ln in build_report(scenario, extra or {}) if not ln.startswith(drop or "\0")]
    state = UpsState()
    try:
        apcupsd._apply_report(state, apcupsd._parse_report("".join(lines).encode()))
    except (apcupsd._StaleReport, apcupsd.ProtocolError) as exc:
        state.error = str(exc)
    return state


OS, BS, MIN, CHG = (ups.OID_OUTPUT_SOURCE, ups.OID_BATTERY_STATUS,
                    ups.OID_MINUTES_REMAINING, ups.OID_CHARGE_REMAINING)

# situation -> {source: reading}. RFC 1628: upsOutputSource normal(3)/battery(5),
# upsBatteryStatus normal(2)/low(3). NUT runtime is in seconds.
PARITY = {
    "mains": {
        "snmp": lambda: _snmp({OS: 3, BS: 2, MIN: 42, CHG: 100}),
        "nut": lambda: _nut({"ups.status": "OL", "battery.charge": "100", "battery.runtime": "2520"}),
        "apcupsd": lambda: _apc("mains"),
    },
    "outage": {
        "snmp": lambda: _snmp({OS: 5, BS: 2, MIN: 30, CHG: 80}),
        "nut": lambda: _nut({"ups.status": "OB DISCHRG", "battery.charge": "80", "battery.runtime": "1800"}),
        "apcupsd": lambda: _apc("battery"),
    },
    "low battery": {
        "snmp": lambda: _snmp({OS: 5, BS: 3, MIN: 2, CHG: 12}),
        "nut": lambda: _nut({"ups.status": "OB LB", "battery.charge": "12", "battery.runtime": "120"}),
        "apcupsd": lambda: _apc("low"),
    },
    "no power source named": {
        "snmp": lambda: _snmp({BS: 2, CHG: 100}),
        "nut": lambda: _nut({"ups.status": "RB", "battery.charge": "100"}),
        "apcupsd": lambda: _apc("mains", {"STATUS": "REPLACEBATT "}),
    },
}


def _meaning(s: UpsState) -> tuple:
    return (s.reachable, s.answered, s.power_source if s.reachable else "unknown",
            s.battery_low if s.reachable else None,
            s.battery_charge_pct if s.reachable else None)


@pytest.mark.parametrize("situation", list(PARITY))
def test_every_source_means_the_same_thing(situation):
    meanings = {src: _meaning(make()) for src, make in PARITY[situation].items()}
    assert len(set(meanings.values())) == 1, meanings


@pytest.mark.asyncio
@pytest.mark.parametrize("situation", list(PARITY))
async def test_every_source_leads_to_the_same_decision(situation):
    decisions = {}
    for src, make in PARITY[situation].items():
        cfg = AppConfig(dry_run=True, ups=[ApcupsdConfig(id="u", host="x")],
                        hosts=[PveHostConfig(name="h", api_url="x", ups_ids=["u"])])
        eng = Engine(cfg)
        _recorder(eng)
        eng.ups_rt["u"].state = make()
        await eng._evaluate()
        decisions[src] = (eng.shutdown_triggered, eng.ups_rt["u"].on_battery_since is not None)
    assert len(set(decisions.values())) == 1, decisions


def test_a_forced_shutdown_by_the_daemon_means_the_same_in_nut_and_apcupsd():
    """NUT's FSD and apcupsd's SHUTTING DOWN are the same message: another manager has
    decided the battery will not last. SNMP has no equivalent."""
    fsd = _nut({"ups.status": "OB FSD", "battery.charge": "8", "battery.runtime": "120"})
    shutting = _apc("shutting")
    assert _meaning(fsd) == _meaning(shutting)
    assert fsd.battery_low and shutting.battery_low


@pytest.mark.asyncio
async def test_silence_means_the_same_for_every_source():
    """A closed port: no source may call that an answer (the comms-loss opt-in hinges
    on it), and none may raise."""
    async with FakeNis() as nis:
        port = nis.port  # closed again once the context exits
    states = {
        "snmp": await ups.poll(SnmpConfig(id="s", host="127.0.0.1", port=port, mib="rfc1628",
                                          timeout_s=0.5, retries=0)),
        "nut": await nut.poll(NutConfig(id="n", host="127.0.0.1", port=port, ups_name="ups",
                                        timeout_s=3.0)),
        "apcupsd": await apcupsd.poll(ApcupsdConfig(id="a", host="127.0.0.1", port=port,
                                                    timeout_s=3.0)),
    }
    for src, s in states.items():
        assert (s.reachable, s.answered) == (False, False), (src, s.error)


# =========================================================================================
# 4. Safety invariants over seeded random sequences
# =========================================================================================
TH = dict(on_battery_seconds=None, runtime_below_minutes=10, charge_below_percent=30,
          on_battery_low=True, comm_loss_shutdown_after_min=None,
          keep_shutdown_on_comm_loss=True)


def _random_reading(rng: random.Random) -> tuple[str, UpsState]:
    kind = rng.choice(["mains", "mains", "battery", "drain", "low", "silent", "unusable"])
    now = datetime.now(timezone.utc)
    if kind == "mains":
        # A worn battery, a low charge after an outage: thresholds never fire on mains.
        return kind, UpsState(reachable=True, answered=True, last_poll=now, power_source="mains",
                              battery_status=rng.choice(["normal", "low"]),
                              battery_charge_pct=rng.randint(0, 100),
                              runtime_remaining_min=rng.randint(0, 90))
    if kind == "battery":
        return kind, UpsState(reachable=True, answered=True, last_poll=now,
                              power_source="battery", battery_status="normal",
                              battery_charge_pct=rng.randint(31, 100),
                              runtime_remaining_min=rng.randint(11, 90))
    if kind == "drain":
        return kind, UpsState(reachable=True, answered=True, last_poll=now,
                              power_source="battery", battery_status="normal",
                              battery_charge_pct=rng.choice([None, rng.randint(0, 100)]),
                              runtime_remaining_min=rng.choice([None, rng.randint(0, 60)]))
    if kind == "low":
        return kind, UpsState(reachable=True, answered=True, last_poll=now,
                              power_source="battery", battery_status="low",
                              battery_charge_pct=rng.randint(0, 100))
    if kind == "silent":
        return kind, UpsState(reachable=False, answered=False, last_poll=now, error="timeout")
    return kind, UpsState(reachable=False, answered=True, last_poll=now, error="unusable")


def _ups_should_fire(kind: str, s: UpsState) -> bool:
    if kind == "low":
        return True
    if kind in ("battery", "drain"):
        # Inclusive on purpose (engine._ups_trigger_reason): AT the threshold fires, so
        # together with the sources rounding down, a trigger is never a poll late.
        return ((s.battery_charge_pct is not None and s.battery_charge_pct <= 30)
                or (s.runtime_remaining_min is not None and s.runtime_remaining_min <= 10))
    return False


@pytest.mark.asyncio
async def test_safety_invariants_hold_for_random_reading_sequences():
    rng = random.Random(20261219)
    for seq in range(150):
        cfg = AppConfig(dry_run=True, thresholds=Thresholds(**TH),
                        ups=[ApcupsdConfig(id="u", host="x")],
                        hosts=[PveHostConfig(name="h", api_url="x", ups_ids=["u"])])
        eng = Engine(cfg)
        _recorder(eng)
        rt = eng.ups_rt["u"]
        seen_battery = False
        for step in range(25):
            kind, state = _random_reading(rng)
            was_triggered = rt.triggered
            rt.state = state
            await eng._evaluate()  # I0: never raises, whatever the sequence
            where = f"sequence {seq}, step {step}, {kind}"
            seen_battery = seen_battery or kind in ("battery", "drain", "low")
            # I1: never a shutdown without a single on-battery reading (opt-in is off).
            if not seen_battery:
                assert not eng.shutdown_triggered, where
            # I2: a fresh mains reading never demands a shutdown of this UPS.
            if kind == "mains":
                assert not rt.triggered and rt.on_battery_since is None, where
            # I3: a fresh on-battery reading fires exactly when a threshold says so.
            if kind in ("battery", "drain", "low"):
                assert rt.triggered == _ups_should_fire(kind, state), where
                if rt.triggered:
                    assert eng.shutdown_triggered, where
            # I4: going blind never takes a fired trigger back.
            if kind in ("silent", "unusable") and was_triggered:
                assert rt.triggered, where


# =========================================================================================
# 5. The engine's state file: damaged input, and a disk that refuses to write
# =========================================================================================
def _state_cfg(**th) -> AppConfig:
    return AppConfig(dry_run=True, thresholds=Thresholds(**th),
                     ups=[ApcupsdConfig(id="u", host="x")],
                     hosts=[PveHostConfig(name="h", api_url="x", ups_ids=["u"])])


@pytest.mark.parametrize("content", [
    "{ not json",
    json.dumps([1, 2, 3]),
    json.dumps({"on_battery_since": "yesterday"}),
    json.dumps({"on_battery_since": {"u": "not a date"}}),
    json.dumps({"on_battery_since": {"u": 12345}}),
    json.dumps({"on_battery_since": {"u": "2026-12-19T10:00:00"}}),  # no zone
    json.dumps({"on_battery_since": {"u": (datetime.now(timezone.utc)
                                           + timedelta(hours=1)).isoformat()}}),  # future
    json.dumps({"on_battery_since": {"u": (datetime.now(timezone.utc)
                                           - timedelta(hours=30)).isoformat()}}),  # too old
    json.dumps({"on_battery_since": {"gone": datetime.now(timezone.utc).isoformat()}}),
])
def test_a_damaged_state_file_restores_nothing_and_never_raises(content):
    engine_mod.STATE_PATH.write_text(content, encoding="utf-8")
    eng = Engine(_state_cfg())
    assert eng.ups_rt["u"].on_battery_since is None


@pytest.mark.asyncio
async def test_a_restored_timer_waits_for_the_device_then_counts_in_full():
    since = datetime.now(timezone.utc) - timedelta(seconds=700)
    engine_mod.STATE_PATH.write_text(json.dumps({"on_battery_since": {"u": since.isoformat()}}),
                                     encoding="utf-8")
    eng = Engine(_state_cfg(on_battery_seconds=600, runtime_below_minutes=None,
                            charge_below_percent=None, on_battery_low=False))
    _recorder(eng)
    rt = eng.ups_rt["u"]
    assert rt.on_battery_since == since and rt.restored_unconfirmed
    rt.state = UpsState(reachable=False, error="timeout")
    await eng._evaluate()
    assert not eng.shutdown_triggered  # nothing read off disk fires on its own
    rt.state = UpsState(reachable=True, answered=True, power_source="battery",
                        battery_status="normal")
    await eng._evaluate()
    assert eng.shutdown_triggered  # confirmed: the full 700 s count


@pytest.mark.asyncio
async def test_a_disk_that_refuses_to_write_does_not_stop_the_shutdown(monkeypatch, tmp_path):
    blocked = tmp_path / "is-a-directory"
    blocked.mkdir()
    monkeypatch.setattr(engine_mod, "STATE_PATH", blocked)  # os.replace() onto it fails
    eng = Engine(_state_cfg())
    _recorder(eng)
    eng.ups_rt["u"].state = UpsState(reachable=True, answered=True, power_source="battery",
                                     battery_status="low")
    await eng._evaluate()
    assert eng.shutdown_triggered


# =========================================================================================
# 6. A mixed estate: PVE/PBS over real httpx and SSH over a real connection, in one run
# =========================================================================================
# The SSH tests (test_ssh.py) replace the API clients by recorders, and the tests above
# know no SSH. Here both wires are real at once, so a target of one kind holding up,
# latching or silencing one of the other kind shows up as what would leave the appliance.
SSH_CMD = "systemctl poweroff"


def _ssh_host(sshd: FakeSshd, **kw) -> SshHostConfig:
    """A complete key-auth SSH entry for this server (account "ups"), fed by UPS "a"."""
    private, public = ssh.generate_key_pair("t")
    sshd.accounts.setdefault("ups", Account()).keys.append(public)
    base = dict(name="nas", host="127.0.0.1", port=sshd.port, username="ups",
                private_key=private, public_key=public, host_key=sshd.public_host_key(),
                ups_ids=["a"])
    base.update(kw)
    return SshHostConfig(**base)


def _mixed(sshd: FakeSshd, ssh_kw: dict | None = None, **th) -> AppConfig:
    """_estate() with the SSH host in place of pve02.

    Stage 1: pve01 (10.0.0.11) and nas (SSH). Stage 2: backup (PBS, 10.0.0.20).
    Last: self (PVE, 10.0.0.13, this_host).
    """
    cfg = _estate(**th)
    pve01, _pve02, backup, own = cfg.hosts
    cfg.hosts = [pve01, _ssh_host(sshd, order=1, **(ssh_kw or {})), backup, own]
    return cfg


class _Clock:
    """One time base for both wires: API requests (FakeApi "t") and SSH commands."""

    def __init__(self, api: FakeApi, sshd: FakeSshd, reply=None):
        self.api = api
        self.ssh: list[tuple[str, float]] = []
        self.reply = reply or (lambda cmd, stdin: Reply())

        def respond(cmd, stdin):
            self.ssh.append((cmd, time.monotonic() - self.api.t0))
            return self.reply(cmd, stdin)

        sshd.respond = respond

    def start(self) -> None:
        self.api.t0 = time.monotonic()

    def api_t(self) -> dict:
        return {p["host"]: p["t"] for p in self.api.posts()}


async def _low_into(eng: Engine, nis: FakeNis, clock: _Clock) -> None:
    """Read a low battery off the fake apcupsd, then start the clock and evaluate."""
    nis.scenario = "low"
    eng.ups_rt["a"].state = await sources.poll(
        ApcupsdConfig(id="a", host="127.0.0.1", port=nis.port, timeout_s=1))
    clock.start()
    # Our own outer bound: a sweep that hangs is a worse report than one that fails.
    await asyncio.wait_for(eng._evaluate(), timeout=30)


@pytest.mark.asyncio
async def test_mixed_pve_and_ssh_in_one_stage_both_go_before_the_next_stage(api):
    async with FakeSshd() as sshd, FakeNis() as nis:
        clock = _Clock(api, sshd)
        eng = Engine(_mixed(sshd))
        events = _recorder(eng)
        await _low_into(eng, nis, clock)

    # The PVE request is byte for byte what it was before SSH existed.
    pve = api.posts("10.0.0.11")
    assert len(pve) == 1
    assert pve[0]["path"] == "/api2/json/nodes/localhost/status"
    assert pve[0]["auth"] == "PVEAPIToken=ups@pve!sd=s1"
    assert pve[0]["body"] == b"command=shutdown"
    # The SSH host got exactly its command, once, over its key.
    assert [c for c, _ in clock.ssh] == [SSH_CMD]
    # (asyncssh offers the key, then signs with it: the server sees publickey twice)
    assert {lg.method for lg in sshd.logins} == {"publickey"}
    assert sshd.passwords_seen() == []
    # Stage 1 (pve01 + nas) is complete before stage 2 starts; this_host is last.
    t = clock.api_t()
    assert t["10.0.0.20"] >= max(t["10.0.0.11"], clock.ssh[0][1])
    assert t["10.0.0.13"] >= t["10.0.0.20"]
    assert len(api.posts()) == 3
    assert all(eng.host_states[h.key]["shutdown_state"] == "sent" for h in eng.cfg.hosts)
    assert _codes(events).count(EV.HOST_SHUTDOWN_SENT.code) == 4


@pytest.mark.asyncio
async def test_mixed_a_hanging_ssh_host_holds_neither_its_api_peer_nor_the_next_stage(
        api, monkeypatch):
    """The SSH server takes the command and never answers. Its API peer goes at once, the
    next stage waits for the deadline and not longer, and this_host still goes."""
    monkeypatch.setattr(targets, "DEADLINE_GRACE_S", 0.2)
    async with FakeSshd() as sshd, FakeNis() as nis:
        clock = _Clock(api, sshd, reply=lambda cmd, stdin: Reply(mode="hang"))
        cfg = _mixed(sshd)
        cfg.thresholds.host_shutdown_timeout_s = 1
        eng = Engine(cfg)
        _recorder(eng)
        started = time.monotonic()
        await _low_into(eng, nis, clock)
        elapsed = time.monotonic() - started

    t = clock.api_t()
    assert t["10.0.0.11"] < 0.5           # the API peer was not held back
    assert 0.9 < t["10.0.0.20"] < 2.5     # next stage: after the deadline, not later
    assert "10.0.0.13" in t               # the appliance's own node still went
    assert elapsed < 6                    # the hang + its one retry before this_host
    nas = eng.host_states[cfg.hosts[1].key]
    assert nas["shutdown_state"] == "failed" and "did not finish" in nas["last_error"]


@pytest.mark.asyncio
async def test_mixed_a_silent_ssh_port_holds_neither_its_api_peer_nor_the_next_stage(
        api, monkeypatch):
    """TCP accepted, no SSH banner ever: the handshake itself must be bounded."""
    monkeypatch.setattr(targets, "DEADLINE_GRACE_S", 0.2)
    server, port, never = await silent_tcp_server()
    try:
        async with FakeSshd() as sshd, FakeNis() as nis:
            clock = _Clock(api, sshd)
            cfg = _mixed(sshd, ssh_kw={"port": port})
            cfg.thresholds.host_shutdown_timeout_s = 1
            eng = Engine(cfg)
            _recorder(eng)
            started = time.monotonic()
            await _low_into(eng, nis, clock)
            elapsed = time.monotonic() - started
    finally:
        never.set()
        server.close()

    t = clock.api_t()
    assert t["10.0.0.11"] < 0.5
    assert 0.9 < t["10.0.0.20"] < 2.5
    assert "10.0.0.13" in t
    assert elapsed < 6
    assert clock.ssh == [] and sshd.logins == []
    assert eng.host_states[cfg.hosts[1].key]["shutdown_state"] == "failed"


@pytest.mark.asyncio
async def test_mixed_a_hanging_api_holds_neither_its_ssh_peer_nor_the_next_stage(
        api, monkeypatch):
    """The mirror image: pve01's API accepts and says nothing; the SSH host beside it goes
    at once — which also shows the stage really runs its hosts concurrently."""
    monkeypatch.setattr(targets, "DEADLINE_GRACE_S", 0.2)
    never = asyncio.Event()

    async def hang(_request):
        await never.wait()

    api.behaviour["10.0.0.11"] = hang
    async with FakeSshd() as sshd, FakeNis() as nis:
        clock = _Clock(api, sshd)
        cfg = _mixed(sshd)
        cfg.thresholds.host_shutdown_timeout_s = 1
        eng = Engine(cfg)
        _recorder(eng)
        await _low_into(eng, nis, clock)

    assert [c for c, _ in clock.ssh] == [SSH_CMD]
    assert clock.ssh[0][1] < 0.9          # did not wait for the hanging API
    t = clock.api_t()
    assert 0.9 < t["10.0.0.20"] < 2.5
    assert "10.0.0.13" in t
    assert eng.host_states[cfg.hosts[1].key]["shutdown_state"] == "sent"
    assert eng.host_states[cfg.hosts[0].key]["shutdown_state"] == "failed"


class _PowerRec(EngineIO):
    """The real shutdown path; only the UPS power-off is recorded instead of sent."""

    def __init__(self):
        self.order: list[str] = []

    async def shutdown(self, host, **kw):
        result = await super().shutdown(host, **kw)
        self.order.append(host.name)
        return result

    async def power_off(self, ups, command):
        self.order.append(f"power_off:{ups.id}")
        return nut.PowerOffResult(True, "sent", verified=True, delay_s=ups.power_off.delay_s)

    async def power_cycle(self, ups):
        return await self.power_off(ups, sources.CMD_REBOOT)


def _power_cfg(sshd: FakeSshd, *, ssh_this: bool) -> AppConfig:
    """A NUT UPS with power-off on, feeding pve01, a PBS and an SSH host — the SSH host
    either as this_host or in stage 1 next to pve01 with a PVE this_host."""
    hosts = [
        PveHostConfig(name="pve01", api_url="https://10.0.0.11:8006", order=1,
                      token_id="ups@pve!sd", token_secret="s1", ups_ids=["a"]),
        PbsHostConfig(name="backup", api_url="https://10.0.0.20:8007", order=2,
                      token_id="ups@pbs!sd", token_secret="s3", ups_ids=["a"]),
        _ssh_host(sshd, name="self" if ssh_this else "nas", this_host=ssh_this, order=1),
    ]
    if not ssh_this:
        hosts.append(PveHostConfig(name="self", api_url="https://10.0.0.13:8006",
                                   this_host=True, token_id="ups@pve!sd", token_secret="s4",
                                   ups_ids=["a"]))
    return AppConfig(
        dry_run=False,
        selftest_enabled=False,
        thresholds=Thresholds(host_shutdown_timeout_s=5, on_battery_seconds=None,
                              runtime_below_minutes=5, charge_below_percent=None,
                              on_battery_low=False),
        ups=[NutConfig(id="a", name="A", host="192.0.2.1", ups_name="ups",
                       power_off=NutPowerOff(enabled=True, delay_s=180))],
        hosts=hosts,
    )


def _nut_low(eng: Engine) -> None:
    eng.ups_rt["a"].state = UpsState(reachable=True, answered=True,
                                     last_poll=datetime.now(timezone.utc),
                                     power_source="battery", runtime_remaining_min=3)


@pytest.mark.asyncio
async def test_mixed_an_ssh_this_host_goes_last_and_the_ups_power_off_follows_it(api):
    async with FakeSshd() as sshd:
        clock = _Clock(api, sshd)
        io = _PowerRec()
        eng = Engine(_power_cfg(sshd, ssh_this=True), io=io)
        events = _recorder(eng)
        _nut_low(eng)
        clock.start()
        await eng._evaluate()
        await eng._evaluate()  # a second poll sends nothing more

    assert io.order == ["pve01", "backup", "self", "power_off:a"]
    assert [c for c, _ in clock.ssh] == [SSH_CMD]
    assert len(api.posts()) == 2
    assert _codes(events).count(EV.UPS_POWER_OFF_SENT.code) == 1


@pytest.mark.asyncio
async def test_mixed_an_ssh_this_host_that_fails_never_gets_the_ups_cut_under_it(api):
    async with FakeSshd() as sshd:
        clock = _Clock(api, sshd, reply=lambda cmd, stdin: Reply(1, "permission denied\n"))
        io = _PowerRec()
        eng = Engine(_power_cfg(sshd, ssh_this=True), io=io)
        events = _recorder(eng)
        for _ in range(MAX_SHUTDOWN_ATTEMPTS + 1):
            _nut_low(eng)
            await eng._evaluate()

    assert "power_off:a" not in io.order
    assert len(clock.ssh) == MAX_SHUTDOWN_ATTEMPTS
    assert EV.HOST_SHUTDOWN_FAILED.code in _codes(events)
    assert EV.UPS_POWER_OFF_SENT.code not in _codes(events)


@pytest.mark.asyncio
async def test_mixed_a_failing_ssh_host_costs_no_api_host_a_second_request(api):
    """The SSH host fails every attempt. Each API host is asked exactly once all the same,
    the SSH host is given up on loudly, and the UPS output is NOT cut under it."""
    async with FakeSshd() as sshd:
        clock = _Clock(api, sshd,
                       reply=lambda cmd, stdin: Reply(1, "sudo: a password is required\n"))
        io = _PowerRec()
        cfg = _power_cfg(sshd, ssh_this=False)
        eng = Engine(cfg, io=io)
        events = _recorder(eng)
        for _ in range(MAX_SHUTDOWN_ATTEMPTS + 1):
            _nut_low(eng)
            await eng._evaluate()

    for ip in ("10.0.0.11", "10.0.0.20", "10.0.0.13"):
        assert len(api.posts(ip)) == 1, ip
    assert len(clock.ssh) == MAX_SHUTDOWN_ATTEMPTS
    nas = eng.host_states[cfg.hosts[2].key]
    assert nas["shutdown_state"] == "failed"
    assert nas["shutdown_attempts"] == MAX_SHUTDOWN_ATTEMPTS
    assert "a password is required" in nas["last_error"]
    assert EV.HOST_SHUTDOWN_FAILED.code in _codes(events)
    assert EV.UPS_POWER_OFF_WITHHELD.code in _codes(events)
    assert "power_off:a" not in io.order


@pytest.mark.asyncio
async def test_mixed_an_ssh_command_that_never_finishes_is_sent_again_on_retry(
        api, monkeypatch):
    """Pinned on purpose (review R1): a command the server took but did not finish in
    time counts as failed, like an API that took the POST and then timed out — so the
    retry sends it again. Shutdown commands are idempotent; changing this is a decision."""
    monkeypatch.setattr(targets, "DEADLINE_GRACE_S", 0.2)
    async with FakeSshd() as sshd, FakeNis() as nis:
        clock = _Clock(api, sshd, reply=lambda cmd, stdin: Reply(mode="hang"))
        cfg = _mixed(sshd)
        cfg.hosts = cfg.hosts[:2]  # pve01 + nas: no this_host, so one attempt per poll
        cfg.thresholds.host_shutdown_timeout_s = 1
        eng = Engine(cfg)
        _recorder(eng)
        await _low_into(eng, nis, clock)
        await _poll_into(eng, nis, "low")

    nas = eng.host_states[cfg.hosts[1].key]
    assert nas["shutdown_attempts"] == 2
    assert [c for c, _ in clock.ssh] == [SSH_CMD, SSH_CMD]
    assert len(api.posts()) == 1


@pytest.mark.asyncio
async def test_mixed_mains_back_stops_every_retry(api):
    async with FakeSshd() as sshd, FakeNis() as nis:
        clock = _Clock(api, sshd, reply=lambda cmd, stdin: Reply(1, "nope\n"))
        cfg = _mixed(sshd)
        cfg.hosts = cfg.hosts[:2]
        eng = Engine(cfg)
        events = _recorder(eng)
        await _low_into(eng, nis, clock)
        for _ in range(3):
            await _poll_into(eng, nis, "mains")

    assert len(clock.ssh) == 1 and len(api.posts()) == 1
    aborted = [e for e in events if e[0] == EV.HOST_SHUTDOWN_ABORTED.code]
    # The failed SSH host is called out (CRITICAL: it never went down); pve01 did.
    assert len(aborted) == 1 and aborted[0][3] == "critical"


@pytest.mark.asyncio
async def test_mixed_dry_run_reaches_no_wire_at_all(api):
    async with FakeSshd() as sshd, FakeNis() as nis:
        clock = _Clock(api, sshd)
        cfg = _mixed(sshd)
        cfg.dry_run = True
        eng = Engine(cfg)
        events = _recorder(eng)
        await _low_into(eng, nis, clock)

    assert api.requests == []
    assert sshd.logins == [] and clock.ssh == []
    assert _codes(events).count(EV.HOST_SHUTDOWN_DRY_RUN.code) == 4


@pytest.mark.asyncio
async def test_mixed_a_silent_ups_reaches_no_target(api):
    """Fail safe: losing the UPS is an alarm, not an outage — for SSH as for the APIs."""
    async with FakeSshd() as sshd:
        clock = _Clock(api, sshd)
        eng = Engine(_mixed(sshd))
        _recorder(eng)
        for _ in range(5):
            eng.ups_rt["a"].state = UpsState(reachable=False, answered=False,
                                             last_poll=datetime.now(timezone.utc),
                                             error="timeout")
            await eng._evaluate()

    assert not eng.shutdown_triggered
    assert api.requests == [] and sshd.logins == [] and clock.ssh == []


@pytest.mark.asyncio
@pytest.mark.parametrize("with_ids", [True, False])
async def test_mixed_a_pve_node_and_an_ssh_host_of_one_name_keep_their_own_latch(
        api, with_ids):
    """Same name, different type — with stable ids, and in the old id-less form whose key
    is "<type>:<name>". Sharing one latch would leave the second machine running."""
    async with FakeSshd() as sshd, FakeNis() as nis:
        clock = _Clock(api, sshd)
        cfg = _estate()
        pve = cfg.hosts[0]
        twin = _ssh_host(sshd, name=pve.name, order=1)
        if with_ids:
            pve.id, twin.id = "pve01", "pve01-ssh"
        cfg.hosts = [pve, twin]
        assert pve.key != twin.key
        eng = Engine(cfg)
        _recorder(eng)
        await _low_into(eng, nis, clock)
        await _poll_into(eng, nis, "low")  # latched: nothing more

    assert len(api.posts()) == 1 and [c for c, _ in clock.ssh] == [SSH_CMD]
    assert eng.host_states[pve.key]["shutdown_state"] == "sent"
    assert eng.host_states[twin.key]["shutdown_state"] == "sent"


@pytest.mark.asyncio
async def test_an_ssh_call_cut_off_by_the_hard_deadline_leaves_nothing_behind(monkeypatch):
    """targets.shutdown()'s backstop cancels the SSH client in the middle of a command
    (ssh.py's own floor of 1 s per step outlasts a 0.3 s budget). The cut must be on time,
    leave no stray task error behind, and the same entry must work on the next call."""
    monkeypatch.setattr(targets, "DEADLINE_GRACE_S", 0.2)
    loop = asyncio.get_running_loop()
    errors: list = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: errors.append(ctx))
    try:
        async with FakeSshd() as sshd:
            sshd.respond = lambda cmd, stdin: Reply(mode="hang")
            host = _ssh_host(sshd)
            started = time.monotonic()
            ok, msg = await targets.shutdown(host, timeout=0.3)
            cut = time.monotonic() - started
            sshd.respond = lambda cmd, stdin: Reply()
            ok2, msg2 = await targets.shutdown(host, timeout=5)
            await asyncio.sleep(0.3)
        import gc
        gc.collect()
        await asyncio.sleep(0.05)
    finally:
        loop.set_exception_handler(previous)

    assert not ok and "gave up" in msg
    assert cut < 0.3 + 0.2 + 0.5
    assert ok2, msg2
    assert errors == [], errors


class _RandIO(EngineIO):
    """Targets that succeed or fail at random; records who was asked, in order."""

    def __init__(self, rng: random.Random):
        self.rng = rng
        self.calls: list = []

    async def shutdown(self, host, **kw):
        self.calls.append(host)
        return self.rng.random() < 0.7, "random"

    async def notify(self, *a, **kw):
        return None

    def log_event(self, *a, **kw):
        return None


def _random_estate(rng: random.Random) -> list:
    n = rng.randint(2, 6)
    own = rng.choice([None, *range(n)])
    hosts = []
    for i in range(n):
        common = dict(id=f"h{i}", name=f"h{i}", order=rng.randint(0, 3), ups_ids=["u"],
                      this_host=(i == own))
        kind = rng.choice(["pve", "pbs", "ssh"])
        if kind == "pve":
            hosts.append(PveHostConfig(api_url=f"https://10.0.0.{i}:8006",
                                       token_id="a@pve!b", token_secret="s", **common))
        elif kind == "pbs":
            hosts.append(PbsHostConfig(api_url=f"https://10.0.1.{i}:8007",
                                       token_id="a@pbs!b", token_secret="s", **common))
        else:
            hosts.append(SshHostConfig(host=f"10.0.2.{i}", username="u", **common))
    return hosts


@pytest.mark.asyncio
async def test_stage_invariants_hold_for_random_mixed_estates(monkeypatch):
    """Random PVE/PBS/SSH estates with random stages and this_host, random readings, and
    targets failing at random. Whatever the mix, the shutdown rules hold."""
    monkeypatch.setattr(engine_mod, "TRACE_FLUSH_S", 0)
    rng = random.Random(20261220)
    for seq in range(80):
        hosts = _random_estate(rng)
        io = _RandIO(rng)
        cfg = AppConfig(dry_run=False, selftest_enabled=False, thresholds=Thresholds(**TH),
                        ups=[ApcupsdConfig(id="u", host="x")], hosts=hosts)
        eng = Engine(cfg, io=io)
        _recorder(eng)
        rt = eng.ups_rt["u"]
        tried = {h.key: 0 for h in hosts}
        demanded = False
        for step in range(20):
            kind, state = _random_reading(rng)
            rt.state = state
            sent_before = {h.key for h in hosts
                           if eng.host_states.get(h.key, {}).get("shutdown_state") == "sent"}
            io.calls = []
            await eng._evaluate()
            calls = io.calls
            where = f"sequence {seq}, step {step}, {kind}, " + ", ".join(
                f"{h.type}:{h.order}{'*' if h.this_host else ''}" for h in hosts)
            demanded = demanded or rt.triggered or eng.shutdown_triggered
            # J1: nothing goes out before a UPS demanded a shutdown.
            if not demanded:
                assert calls == [], where
            # J2: this_host comes last whenever it is asked, and once.
            own = [h for h in calls if h.this_host]
            if own:
                assert len(own) == 1 and calls[-1].this_host, where
            # J3: a host is asked at most twice per sweep — the second time only as the
            # retry right before this_host.
            for h in hosts:
                n = sum(1 for c in calls if c.key == h.key)
                assert n <= (2 if own else 1), where
            # J4: first attempts follow the stage order.
            firsts, seen = [], set()
            for c in calls:
                if c.key not in seen and not c.this_host:
                    seen.add(c.key)
                    firsts.append(c.order)
            assert firsts == sorted(firsts), where
            # J5: a host that accepted is never asked again in the same episode.
            assert not [c for c in calls if c.key in sent_before], where
            # J6: never more than MAX_SHUTDOWN_ATTEMPTS per host and episode.
            for h in hosts:
                tried[h.key] += sum(1 for c in calls if c.key == h.key)
                st = eng.host_states.get(h.key, {})
                if st.get("shutdown_attempts") is None:
                    tried[h.key] = 0  # episode over: state cleared
                assert tried[h.key] <= MAX_SHUTDOWN_ATTEMPTS, where
