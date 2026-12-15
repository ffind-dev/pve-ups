"""UPS power-off (#45): the NUT commands, and when the engine sends them.

NUT side against tests/nutsim.py (a fake upsd), engine side with a recording EngineIO.
"""

import asyncio
from datetime import timedelta

import pytest

from app import db, nut, sources
from app import engine as engine_mod
from app.config import (
    AppConfig, NutConfig, NutPowerOff, PveHostConfig, SnmpConfig, Thresholds,
)
from app.engine import Engine, EngineIO
from app.ups import UpsState

from nutsim import SCENARIOS, FakeUpsd

ALL_CMDS = ["shutdown.return", "shutdown.stop", "shutdown.reboot", "load.off"]
# What a usbhid-ups APC unit lists: no shutdown.return.
APC_CMDS = ["load.off.delay", "shutdown.reboot", "shutdown.stop", "driver.killpower"]


@pytest.fixture(autouse=True)
def _isolated_engine_state(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_mod, "STATE_PATH", tmp_path / "engine-state.json")


def _vars(**extra):
    return {**SCENARIOS["battery"], "ups.delay.shutdown": "120", "ups.timer.shutdown": "-1",
            **extra}


def _srv(**kw):
    kw.setdefault("commands", ALL_CMDS)
    return FakeUpsd(kw.pop("variables", _vars()), username="pveups", password="pw", **kw)


def _cfg(port, **po):
    return NutConfig(id="u", host="127.0.0.1", port=port, ups_name="ups", timeout_s=2.0,
                     username="pveups", password="pw",
                     power_off=NutPowerOff(enabled=True, **po))


def _instcmds(srv):
    return [line for line in srv.sent if line.startswith("INSTCMD")]


# --- NUT protocol --------------------------------------------------------------
async def test_power_off_sets_the_delay_then_sends_and_verifies_by_timer():
    async with _srv() as srv:
        res = await nut.power_off(_cfg(srv.port, delay_s=180), "shutdown.return")
    assert res.ok and res.verified and res.delay_s == 180
    assert srv.sent == ['SET VAR ups ups.delay.shutdown "180"', "INSTCMD ups shutdown.return"]
    assert "counting down" in res.message


async def test_power_off_verifies_by_tracking_where_upsd_supports_it():
    async with _srv(tracking=True) as srv:
        srv.variables.pop("ups.timer.shutdown")
        res = await nut.power_off(_cfg(srv.port, delay_s=120), "shutdown.return")
    assert res.ok and res.verified and "tracking" in res.message
    assert srv.sent == ["INSTCMD ups shutdown.return"]  # delay already right: no SET VAR


async def test_unverifiable_command_is_reported_as_such():
    async with _srv() as srv:
        srv.variables.pop("ups.timer.shutdown")
        res = await nut.power_off(_cfg(srv.port, delay_s=120), "shutdown.return")
    assert res.ok and not res.verified and "could not be verified" in res.message


async def test_command_missing_from_list_cmd_is_never_sent():
    async with _srv(commands=APC_CMDS) as srv:
        res = await nut.power_off(_cfg(srv.port), "shutdown.return")
    assert not res.ok and "does not offer shutdown.return" in res.message
    assert srv.sent == [] and res.commands == APC_CMDS


async def test_capped_delay_means_nothing_is_sent():
    async with _srv() as srv:
        srv.delay_cap = 60
        res = await nut.power_off(_cfg(srv.port, delay_s=180), "shutdown.return")
    assert not res.ok and "60 s instead of 180 s" in res.message
    assert _instcmds(srv) == []


async def test_missing_delay_variable_means_nothing_is_sent():
    async with _srv() as srv:
        srv.variables.pop("ups.delay.shutdown")
        res = await nut.power_off(_cfg(srv.port), "shutdown.return")
    assert not res.ok and "ups.delay.shutdown" in res.message and srv.sent == []


@pytest.mark.parametrize("command", ["load.off", "load.off.delay", "shutdown.stayoff",
                                     "shutdown.stop", "driver.killpower"])
async def test_only_allowlisted_commands_are_ever_sent(command):
    async with _srv(commands=ALL_CMDS + [command]) as srv:
        res = await nut.power_off(_cfg(srv.port), command)
    assert not res.ok and srv.sent == []


async def test_anonymous_user_is_refused_with_a_hint_and_no_password_leaks():
    async with _srv() as srv:
        cfg = _cfg(srv.port)
        cfg.username = "wrong"
        res = await nut.power_off(cfg, "shutdown.return")
    assert not res.ok and "instcmds" in res.message and "pw" not in res.message.split()


async def test_sources_dispatch_is_bounded_and_snmp_is_unsupported(monkeypatch):
    res = await sources.power_off(SnmpConfig(id="s", host="192.0.2.1"), "shutdown.return")
    assert not res.ok and "not supported" in res.message

    async def silent(reader, writer):
        await asyncio.sleep(30)

    server = await asyncio.start_server(silent, "127.0.0.1", 0)
    monkeypatch.setattr(sources, "POWER_OFF_BUDGET_S", 0.5)
    try:
        cfg = _cfg(server.sockets[0].getsockname()[1])
        cfg.timeout_s = 10
        res = await asyncio.wait_for(sources.power_off(cfg, "shutdown.return"), 3)
    finally:
        server.close()
    assert not res.ok and "may or may not" in res.message


async def test_check_lists_commands_and_offers_the_test_only_when_it_can_run():
    async with _srv() as srv:
        res = await nut.power_off_check(_cfg(srv.port))
    assert res.test_available and res.commands == ALL_CMDS and srv.sent == []

    async with _srv(commands=APC_CMDS) as srv:
        res = await nut.power_off_check(_cfg(srv.port))
    assert not res.ok and not res.test_available
    assert "does not offer shutdown.return" in res.message

    async with _srv() as srv:
        srv.variables.pop("ups.timer.shutdown")
        res = await nut.power_off_check(_cfg(srv.port))
    assert not res.test_available and "ups.timer.shutdown" in res.message


async def test_the_test_starts_a_long_countdown_and_stops_it_again():
    async with _srv() as srv:
        res = await nut.power_off_test(_cfg(srv.port))
        assert srv.variables["ups.timer.shutdown"] == "-1"
        assert srv.variables["ups.delay.shutdown"] == "120"  # put back
    assert res.ok and res.stopped
    assert f'SET VAR ups ups.delay.shutdown "{nut.TEST_DELAY_S}"' in srv.sent
    assert "INSTCMD ups shutdown.stop" in srv.sent


async def test_a_failing_stop_is_retried_and_reported():
    async with _srv() as srv:
        srv.stop_works = False
        res = await nut.power_off_test(_cfg(srv.port))
    assert not res.ok and res.stopped is False and "could NOT be stopped" in res.message
    assert srv.sent.count("INSTCMD ups shutdown.stop") == nut._STOP_TRIES


async def test_the_test_refuses_a_countdown_too_short_to_be_safe():
    async with _srv() as srv:
        srv.delay_cap = 30
        res = await nut.power_off_test(_cfg(srv.port))
    assert not res.ok and _instcmds(srv) == []


def test_existing_configs_load_unchanged_and_power_off_is_off():
    cfg = NutConfig.model_validate({"type": "nut", "host": "192.0.2.5", "ups_name": "ups"})
    assert cfg.power_off.enabled is False and cfg.power_off.command == "shutdown.return"
    bad = NutConfig.model_validate({"type": "nut", "power_off": {"delay_s": 5}})
    assert bad.power_off.delay_s == 180 and "power_off.delay_s" in bad._corrections[0]
    assert NutPowerOff(delay_s=30).delay_s == 180  # below the 60 s minimum
    assert NutPowerOff(delay_s=60).delay_s == 60
    with pytest.raises(ValueError):
        NutPowerOff(command="driver.killpower")


# --- engine --------------------------------------------------------------------
class RecIO(EngineIO):
    def __init__(self, ok=True, host_ok=True):
        self.calls: list[tuple[str, str]] = []
        self.order: list[str] = []
        self.ok, self.host_ok = ok, host_ok

    async def shutdown(self, host, **kw):
        self.order.append(host.name)
        return (self.host_ok(host) if callable(self.host_ok) else self.host_ok), "ok"

    async def power_off(self, ups, command):
        self.calls.append((ups.id, command))
        self.order.append(f"power_off:{ups.id}")
        return nut.PowerOffResult(self.ok, "sent", verified=True, delay_s=ups.power_off.delay_s)

    async def notify(self, *a, **kw):
        return None

    def log_event(self, *a, **kw):
        return None


def _engine(hosts, ups=("a",), dry_run=False, io=None, enabled=True):
    cfg = AppConfig(
        dry_run=dry_run,
        ups=[NutConfig(id=u, name=u.upper(), host="192.0.2.1", ups_name="ups",
                       power_off=NutPowerOff(enabled=enabled)) for u in ups],
        hosts=hosts,
        thresholds=Thresholds(on_battery_seconds=None, runtime_below_minutes=5,
                              charge_below_percent=None, on_battery_low=False),
    )
    eng = Engine(cfg, io=io or RecIO())
    events = []

    async def rec(subject, body, severity):
        events.append((getattr(subject, "code", None), severity, body))

    eng._emit = rec
    return eng, events


def _low(eng, uid):
    eng.ups_rt[uid].state = UpsState(reachable=True, power_source="battery",
                                     runtime_remaining_min=3)


def _mains(eng, uid):
    eng.ups_rt[uid].state = UpsState(reachable=True, power_source="mains",
                                     runtime_remaining_min=60)


def _h(name, **kw):
    return PveHostConfig(name=name, api_url=f"https://192.0.2.{len(name)}:8006", **kw)


async def test_sent_right_after_this_host_accepted_and_only_once():
    io = RecIO()
    eng, events = _engine([_h("pve01", order=1), _h("self", this_host=True)], io=io)
    _low(eng, "a")
    await eng._evaluate()
    assert io.order == ["pve01", "self", "power_off:a"]
    assert io.calls == [("a", "shutdown.return")]
    assert any(code == 1020 for code, _, _ in events)
    await eng._evaluate()
    assert io.calls == [("a", "shutdown.return")]  # at most once per outage


async def test_not_sent_when_this_host_fails():
    io = RecIO(host_ok=lambda h: not h.this_host)
    eng, _ = _engine([_h("pve01"), _h("self", this_host=True)], io=io)
    _low(eng, "a")
    await eng._evaluate()
    assert io.calls == []


async def test_a_ups_not_feeding_this_host_still_waits_for_it():
    # B's only host is down, but this_host (fed by A) has not been told yet: B waits.
    io = RecIO()
    eng, events = _engine(
        [_h("pve01", ups_ids=["b"]), _h("self", ups_ids=["a"], this_host=True)],
        ups=("a", "b"), io=io,
    )
    _mains(eng, "a")
    _low(eng, "b")
    await eng._evaluate()
    assert io.order == ["pve01"] and io.calls == []
    assert not [c for c, _, _ in events if c == 1022]
    _low(eng, "a")
    await eng._evaluate()
    assert io.order[:2] == ["pve01", "self"]
    assert sorted(io.calls) == [("a", "shutdown.return"), ("b", "shutdown.return")]


async def test_without_this_host_sent_after_the_last_stage():
    io = RecIO()
    eng, _ = _engine([_h("pve01", order=1), _h("pve02", order=2)], io=io)
    _low(eng, "a")
    await eng._evaluate()
    assert io.order == ["pve01", "pve02", "power_off:a"]


async def test_withheld_with_a_critical_event_when_a_fed_host_keeps_running():
    # pve02 needs both feeds ("all"); only A is down, so A still powers a running host.
    io = RecIO()
    eng, events = _engine(
        [_h("pve01", ups_ids=["a"]), _h("pve02", ups_ids=["a", "b"], ups_policy="all")],
        ups=("a", "b"), io=io,
    )
    _low(eng, "a")
    _mains(eng, "b")
    await eng._evaluate()
    assert io.order == ["pve01"] and io.calls == []
    assert [(c, s) for c, s, _ in events if c == 1022] == [(1022, db.CRITICAL)]
    await eng._evaluate()
    assert len([c for c, _, _ in events if c == 1022]) == 1


async def test_empty_ups_ids_means_every_ups_feeds_the_host():
    io = RecIO()
    eng, _ = _engine([_h("pve01", ups_policy="any")], ups=("a", "b"), io=io)
    _low(eng, "a")
    _mains(eng, "b")
    await eng._evaluate()
    # pve01 is down via A; B feeds it too but has not triggered, so B is left alone.
    assert io.calls == [("a", "shutdown.return")]


async def test_waits_while_a_fed_host_is_still_being_retried():
    attempts = {"n": 0}

    def host_ok(h):
        attempts["n"] += 1
        return attempts["n"] > 1

    io = RecIO(host_ok=host_ok)
    eng, events = _engine([_h("pve01")], io=io)
    _low(eng, "a")
    await eng._evaluate()
    assert io.calls == [] and all(c != 1022 for c, _, _ in events)
    await eng._evaluate()  # the retry succeeds
    assert io.calls == [("a", "shutdown.return")]


async def test_dry_run_and_disabled_never_send():
    io = RecIO()
    eng, events = _engine([_h("pve01")], dry_run=True, io=io)
    _low(eng, "a")
    await eng._evaluate()
    assert io.calls == [] and [c for c, _, _ in events if c == 1023] == [1023]
    assert "Would send shutdown.return" in next(b for c, _, b in events if c == 1023)

    io = RecIO()
    eng, events = _engine([_h("pve01")], io=io, enabled=False)
    _low(eng, "a")
    await eng._evaluate()
    assert io.calls == [] and not [c for c, _, _ in events if c in (1022, 1023)]


async def test_simulate_shutdown_says_what_it_would_send():
    eng, events = _engine([_h("pve01")])
    msg = await eng.simulate_shutdown()
    assert "Would then send the UPS power-off (A: shutdown.return" in msg
    assert eng.ups_rt["a"].triggered is False and eng.power_off_state == {}


async def test_the_simulation_never_sends(monkeypatch):
    from app import simulate

    async def boom(*a, **kw):  # the real path must never be reached
        raise AssertionError("power-off sent from a simulation")

    monkeypatch.setattr(sources, "power_off", boom)
    eng, _ = _engine([_h("pve01")])
    eng.cfg.thresholds.on_battery_low = True
    session = simulate.SimSession(eng)
    session.set_ups({"a": "low"})
    await session.run_to_end()
    codes = [op[4] for op in session.engine._trace_buf if op[0] == "record"]
    assert 1023 in codes and 1020 not in codes


async def test_failure_is_critical():
    io = RecIO(ok=False)
    eng, events = _engine([_h("pve01")], io=io)
    _low(eng, "a")
    await eng._evaluate()
    assert [(c, s) for c, s, _ in events if c == 1021] == [(1021, db.CRITICAL)]


async def test_mains_back_before_the_cut_forces_a_power_cycle_without_this_host():
    io = RecIO()
    eng, events = _engine([_h("pve01")], io=io)
    _low(eng, "a")
    await eng._evaluate()
    _mains(eng, "a")
    await eng._evaluate()
    assert io.calls == [("a", "shutdown.return"), ("a", "shutdown.reboot")]
    assert "shutdown.stop" not in [c for _, c in io.calls]
    assert any(c == 1024 for c, _, _ in events)
    await eng._evaluate()
    assert len(io.calls) == 2  # once


async def test_no_power_cycle_after_the_cut_or_with_this_host():
    io = RecIO()
    eng, _ = _engine([_h("pve01")], io=io)
    _low(eng, "a")
    await eng._evaluate()
    eng.power_off_state["a"]["at"] -= timedelta(seconds=10_000)  # the cut is long past
    _mains(eng, "a")
    await eng._evaluate()
    assert io.calls == [("a", "shutdown.return")]

    io = RecIO()
    eng, _ = _engine([_h("self", this_host=True)], io=io)
    _low(eng, "a")
    await eng._evaluate()
    _mains(eng, "a")
    await eng._evaluate()
    assert io.calls == [("a", "shutdown.return")]  # the UPS's own behaviour decides


async def test_rearm_clears_the_once_per_outage_latch():
    eng, _ = _engine([_h("pve01")])
    _low(eng, "a")
    await eng._evaluate()
    assert "a" in eng.power_off_state
    eng.reset()
    assert eng.power_off_state == {}
