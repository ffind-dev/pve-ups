"""apcupsd NIS source (#65).

Everything runs against tests/apcupsdsim.py, a fake NIS on 127.0.0.1, plus one report
captured from a real apcupsd 3.14.14 in the lab. No hardware, no network. The engine tests
at the end are the ones that matter most: a source that parses correctly is worth nothing
if what it produces does not shut the hosts down at the right moment — and the first
version of this module parsed "SHUTTING DOWN" correctly into a state that never fired.
"""

import random
import time
from datetime import datetime, timedelta, timezone

import pytest

from app import apcupsd, main, sources
from app.config import (
    UPS_SOURCE_MODELS,
    ApcupsdConfig,
    AppConfig,
    NutConfig,
    PveHostConfig,
    SnmpConfig,
    Thresholds,
)
from app.engine import Engine
from app.events import EV, code_of
from app.ups import UpsState

from apcupsdsim import FakeNis, build_report  # tests/ is on sys.path under pytest


def _cfg(port: int, **kw) -> ApcupsdConfig:
    return ApcupsdConfig(id="a", host="127.0.0.1", port=port, timeout_s=kw.pop("timeout_s", 1.0), **kw)


async def _poll(scenario="mains", mode="normal", extra=None, lines=None, **kw) -> UpsState:
    async with FakeNis(scenario, mode) as nis:
        nis.extra = extra or {}
        nis.lines = lines
        state = await apcupsd.poll(_cfg(nis.port, **kw))
        if mode not in ("close",):
            assert nis.received == [b"status"]
        return state


def _apply(lines: list[str]) -> UpsState:
    state = UpsState()
    apcupsd._apply_report(state, apcupsd._parse_report("".join(lines).encode()))
    return state


# Captured from apcupsd 3.14.14 (Debian) with the SNMP driver against a simulator, while
# apcupsd's own MINUTES threshold had just fired (#65 lab). Verbatim, one frame per line.
REAL_SHUTTING_DOWN = [
    "APC      : 001,032,0771\n",
    "DATE     : 2026-12-19 21:38:12 +0000  \n",
    "HOSTNAME : pve-usv\n",
    "VERSION  : 3.14.14 (31 May 2016) debian\n",
    "UPSNAME  : lab-ups\n",
    "CABLE    : Ethernet Link\n",
    "DRIVER   : SNMP UPS Driver\n",
    "UPSMODE  : Stand Alone\n",
    "STARTTIME: 2026-12-19 21:37:50 +0000  \n",
    "MODEL    : Lab RFC UPS 1500\n",
    "STATUS   : SHUTTING DOWN\n",
    "LINEV    : 0.0 Volts\n",
    "LOADPCT  : 37.0 Percent\n",
    "BCHARGE  : 8.0 Percent\n",
    "TIMELEFT : 2.0 Minutes\n",
    "MBATTCHG : 5 Percent\n",
    "MINTIMEL : 3 Minutes\n",
    "MAXTIME  : 0 Seconds\n",
    "OUTPUTV  : 230.0 Volts\n",
    "ITEMP    : 25.0 C\n",
    "BATTV    : 13.6 Volts\n",
    "LINEFREQ : 50.0 Hz\n",
    "NUMXFERS : 1\n",
    "XONBATT  : 2026-12-19 21:37:50 +0000  \n",
    "TONBATT  : 23 Seconds\n",
    "CUMONBATT: 23 Seconds\n",
    "XOFFBATT : N/A\n",
    "STATFLAG : 0x05260250\n",
    "NOMOUTV  : 230 Volts\n",
    "NOMINV   : 230 Volts\n",
    "NOMPOWER : 1000 Watts\n",
    "FIRMWARE : 1.0\n",
    "END APC  : 2026-12-19 21:38:13 +0000  \n",
]


# --- mapping ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_mains_report_is_mapped():
    s = await _poll("mains")
    assert s.reachable and s.answered and s.error is None
    assert (s.power_source, s.battery_status) == ("mains", "normal")
    assert (s.battery_charge_pct, s.runtime_remaining_min, s.load_pct) == (100, 42, 37)
    assert (s.input_voltage, s.input_voltage_nominal, s.power_nominal_w) == (231.0, 230.0, 1000)
    assert s.model == "Smart-UPS 1500"
    assert s.test_result is None  # "NO" = no result since apcupsd started, not "failed"
    assert s.seconds_on_battery is None  # apcupsd keeps the last outage's length on mains
    assert s.battery_status_detail == "STATUS=ONLINE"


@pytest.mark.asyncio
@pytest.mark.parametrize("code, shown", [
    ("OK", "Passed"), ("BT", "Failed: battery capacity"), ("NG", "Failed: overload"),
    ("NO", None), ("IP", "IP"),  # unknown codes pass through rather than vanish
])
async def test_self_test_codes_are_readable(code, shown):
    s = await _poll("mains", extra={"SELFTEST": code})
    assert s.test_result == shown


@pytest.mark.asyncio
async def test_fractions_are_rounded_down_never_up():
    # 12.9 minutes left is not 13: rounding up could hold a runtime trigger back a poll.
    s = await _poll("battery", extra={"BCHARGE": "83.9 Percent", "TIMELEFT": "12.9 Minutes"})
    assert (s.battery_charge_pct, s.runtime_remaining_min) == (83, 12)


@pytest.mark.asyncio
@pytest.mark.parametrize("status, source, low", [
    ("ONLINE ", "mains", False),
    ("TRIM ONLINE ", "mains", False),
    ("BOOST ONLINE ", "mains", False),
    ("ONLINE REPLACEBATT ", "mains", False),
    ("ONLINE NOBATT ", "mains", True),
    ("ONLINE SLAVE ", "mains", False),
    ("ONBATT ", "battery", False),
    ("ONBATT LOWBATT ", "battery", True),
    ("ONBATT OVERLOAD LOWBATT ", "battery", True),
    ("ONBATT NOBATT ", "battery", True),
])
async def test_status_flags_are_mapped(status, source, low):
    s = await _poll("mains", extra={"STATUS": status})
    assert s.reachable
    assert s.power_source == source
    assert s.battery_low is low


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["", "CAL ", "ONLINE ONBATT ", "OVERLOAD "])
async def test_status_without_one_power_source_is_unreadable_not_mains(status):
    """'Unknown' left reachable reads as MAINS mid-outage (UpsState.on_battery), which
    clears the running timer — the NUT and SNMP pollers refuse it for the same reason."""
    s = await _poll("mains", extra={"STATUS": status})
    assert not s.reachable and s.answered
    assert s.power_source == "unknown"


@pytest.mark.asyncio
async def test_missing_values_stay_none_and_name_the_triggers():
    lines = [ln for ln in build_report("battery")
             if not ln.startswith(("BCHARGE", "TIMELEFT"))]
    s = await _poll(lines=lines)
    assert s.reachable and s.on_battery
    assert s.battery_charge_pct is None and s.runtime_remaining_min is None
    async with FakeNis() as nis:
        nis.lines = lines
        p = await apcupsd.probe(_cfg(nis.port))
    assert p.reachable
    assert set(p.missing_triggers) == {"charge", "runtime"}


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["-1 Percent", "250 Percent", "NaN Percent", "80", "eighty Percent"])
async def test_insane_values_are_dropped_not_clamped(value):
    s = await _poll("battery", extra={"BCHARGE": value})
    assert s.reachable and s.battery_charge_pct is None


@pytest.mark.asyncio
async def test_a_zero_rating_is_not_a_rating():
    async with FakeNis("mains") as nis:
        nis.extra = {"NOMPOWER": "0 Watts"}
        s = await sources.poll(_cfg(nis.port))
    assert s.power_nominal_w is None and s.power_w is None


@pytest.mark.asyncio
async def test_unit_text_with_a_suffix_is_read():
    """apcupsd before 3.14.11 wrote 'Percent Load Capacity'; a bare-unit match lost it."""
    s = await _poll("legacy")
    assert s.reachable
    assert (s.load_pct, s.battery_charge_pct, s.runtime_remaining_min) == (15, 80, 30)


# --- SHUTTING DOWN: the case this review was about ----------------------------------------
def test_real_shutting_down_report_is_battery_low():
    """apcupsd REPLACES the whole STATUS string (apcstatus.c, strcpy) once it starts its
    own shutdown, so no ONBATT is left in it. Read as 'no power source', the UPS became
    unreadable and nothing fired — while apcupsd took its machine down and, by default,
    cut the UPS output."""
    s = _apply(REAL_SHUTTING_DOWN)
    assert s.reachable and s.answered
    assert (s.power_source, s.battery_status) == ("battery", "low")
    assert s.battery_status_detail == "STATUS=SHUTTING DOWN"
    # The figures that led there are evidence, so they are kept.
    assert (s.battery_charge_pct, s.runtime_remaining_min, s.seconds_on_battery) == (8, 2, 23)


@pytest.mark.asyncio
async def test_shutting_down_is_honoured_even_with_stale_time_stamps():
    """A daemon on its way down may have stopped polling; its decision still stands."""
    lines = build_report("shutting", now=datetime.now().astimezone())
    lines[1] = "DATE     : 2026-01-01 00:00:00 +0000  \n"
    s = await _poll(lines=lines)
    assert s.reachable and s.battery_low and s.on_battery


# --- unusable answers: answered, but never a reading --------------------------------------
@pytest.mark.asyncio
async def test_commlost_is_an_answer_without_a_reading():
    s = await _poll("commlost")
    assert not s.reachable and s.answered
    assert "lost contact" in s.error


@pytest.mark.asyncio
async def test_slavedown_is_an_answer_without_a_reading():
    s = await _poll("mains", extra={"STATUS": "ONLINE SLAVE SLAVEDOWN"})
    assert not s.reachable and s.answered


@pytest.mark.asyncio
async def test_stale_data_is_an_answer_without_a_reading():
    s = await _poll("stale")
    assert not s.reachable and s.answered
    assert "old" in s.error


@pytest.mark.asyncio
@pytest.mark.parametrize("age, fresh", [(0, True), (180, True), (181, False), (-5, True), (-6, False)])
async def test_data_age_boundaries(age, fresh):
    end = datetime(2026, 12, 19, 21, 38, 12, tzinfo=timezone(timedelta(hours=2)))
    lines = build_report("mains", now=end)
    lines[1] = f"DATE     : {(end - timedelta(seconds=age)).strftime('%Y-%m-%d %H:%M:%S %z')}  \n"
    assert _apply_or_none(lines) is fresh


def _apply_or_none(lines):
    try:
        return _apply(lines).reachable
    except apcupsd._StaleReport:
        return False


@pytest.mark.asyncio
async def test_old_style_time_stamps_are_compared_too():
    s = await _poll("legacy")
    assert s.reachable
    lines = build_report("legacy", now=datetime(2026, 12, 19, 21, 38, 12))
    lines[1] = "DATE     : Sat Dec 19 21:20:00 CET 2026  \n"
    assert _apply_or_none(lines) is False


@pytest.mark.asyncio
async def test_unreadable_time_stamps_skip_the_age_check_but_say_so():
    async with FakeNis("mains") as nis:
        nis.lines = [ln.replace("DATE     : 20", "DATE     : x20") for ln in build_report()]
        s = await apcupsd.poll(_cfg(nis.port))
        p = await apcupsd.probe(_cfg(nis.port))
    assert s.reachable
    assert "time stamps are in no format" in p.summary


def test_mixed_aware_and_naive_stamps_skip_the_age_check():
    lines = build_report("mains")
    lines[1] = "DATE     : 2026-12-19 21:38:12  \n"
    assert _apply(lines).reachable


# --- report structure -------------------------------------------------------------------
@pytest.mark.asyncio
async def test_frames_cut_at_any_byte_boundary_are_reassembled():
    s = await _poll("battery", mode="split")
    assert s.reachable and s.on_battery


@pytest.mark.asyncio
async def test_the_compact_end_marker_is_accepted():
    s = await _poll(lines=[ln.replace("END APC  :", "ENDAPC   :") for ln in build_report()])
    assert s.reachable


@pytest.mark.asyncio
@pytest.mark.parametrize("drop", ["APC ", "END APC"])
async def test_a_report_missing_either_end_is_refused(drop):
    s = await _poll(lines=[ln for ln in build_report() if not ln.startswith(drop)])
    assert not s.reachable and s.answered
    assert "Incomplete" in s.error


@pytest.mark.asyncio
async def test_a_repeated_field_that_is_read_is_refused():
    s = await _poll(lines=build_report("mains") + ["STATUS   : ONBATT \n"])
    assert not s.reachable and s.answered
    assert "repeats the STATUS field" in s.error


@pytest.mark.asyncio
async def test_a_repeated_field_nobody_reads_is_ignored():
    """Refusing the report over it would leave the UPS unmonitored for nothing."""
    lines = build_report("battery")
    s = await _poll(lines=lines[:5] + ["FIRMWARE : 2.0\n"] + lines[5:])
    assert s.reachable and s.on_battery


@pytest.mark.asyncio
async def test_raw_keeps_only_the_fields_that_are_read():
    """raw reaches the event log and the unauthenticated /api/status — the host name, the
    serial number and the daemon's settings do not belong there."""
    s = await _poll("mains")
    assert set(s.raw) <= set(apcupsd._FIELDS)
    for private in ("HOSTNAME", "SERIALNO", "UPSNAME", "STATFLAG", "VERSION"):
        assert private not in s.raw
    assert s.readable_raw().startswith("STATUS=ONLINE, BCHARGE=100.0 Percent, TIMELEFT=")


# --- transport: silence vs. an answer, and one hard deadline -----------------------------
@pytest.mark.asyncio
async def test_a_refused_connection_is_silence():
    """The most common real failure (apcupsd stopped, NISIP 127.0.0.1). Only silence may
    arm the comms-loss opt-in, so this must not count as an answer."""
    async with FakeNis() as nis:
        port = nis.port
    # Generous timeout: Windows retries a refused SYN for about a second before saying so.
    s = await apcupsd.poll(_cfg(port, timeout_s=3.0))
    assert not s.reachable and not s.answered
    assert s.error


@pytest.mark.asyncio
async def test_a_connection_closed_without_a_byte_is_silence():
    s = await _poll(mode="close")
    assert not s.reachable and not s.answered


@pytest.mark.asyncio
async def test_a_server_that_says_nothing_is_silence():
    s = await _poll(mode="stall", timeout_s=0.5)
    assert not s.reachable and not s.answered
    assert "within 0.5 s" in s.error


@pytest.mark.asyncio
async def test_half_a_frame_header_is_an_answer():
    s = await _poll(mode="partial", timeout_s=0.5)
    assert not s.reachable and s.answered


@pytest.mark.asyncio
async def test_a_report_without_its_end_frame_is_an_answer():
    s = await _poll(mode="no_end", timeout_s=0.5)
    assert not s.reachable and s.answered


@pytest.mark.asyncio
async def test_a_foreign_service_on_the_port_is_an_answer_and_never_raises():
    s = await _poll(mode="garbage", timeout_s=0.5)
    assert not s.reachable and s.answered


@pytest.mark.asyncio
async def test_a_dripping_server_cannot_hold_the_poll_past_its_deadline():
    """Per-read timeouts would let one byte every 50 ms run for ever; the deadline is one."""
    started = time.monotonic()
    s = await _poll("mains", mode="drip", timeout_s=0.5)
    assert time.monotonic() - started < 0.5 + 0.6
    assert not s.reachable and s.answered


@pytest.mark.asyncio
async def test_oversized_and_overlong_reports_are_refused():
    s = await _poll(lines=build_report()[:-1] + [("X" * 60000) + "\n"] * 3 + build_report()[-1:])
    assert not s.reachable and "too large" in s.error
    s = await _poll(lines=["APC      : 1\n"] + ["A        : b\n"] * 1100 + ["END APC  : x\n"])
    assert not s.reachable and "too many lines" in s.error


@pytest.mark.asyncio
async def test_random_bytes_never_raise():
    rng = random.Random(65)
    for _ in range(20):
        junk = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 200)))
        lines = [junk.decode("latin-1")]
        s = await _poll(lines=lines, timeout_s=0.3)
        assert not s.reachable


@pytest.mark.asyncio
async def test_an_unconfigured_entry_never_touches_the_network():
    s = await apcupsd.poll(ApcupsdConfig(id="a"))
    assert not s.reachable and not s.answered
    p = await apcupsd.probe(ApcupsdConfig(id="a"))
    assert {e.status for e in p.entries} == {"skipped"}


# --- probe ---------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_probe_of_a_healthy_report():
    async with FakeNis("mains") as nis:
        p = await apcupsd.probe(_cfg(nis.port))
    assert p.reachable and p.ok_count == p.total == 7
    assert not p.missing_triggers
    assert p.summary.startswith("All 7 fields answered")
    assert next(e for e in p.entries if e.name == "STATUS").value == "mains, battery normal"


@pytest.mark.asyncio
async def test_probe_explains_shutting_down():
    async with FakeNis("shutting") as nis:
        p = await apcupsd.probe(_cfg(nis.port))
    assert p.reachable
    assert "shutting its own machine down" in p.summary
    assert "battery low" in next(e for e in p.entries if e.name == "STATUS").value


@pytest.mark.asyncio
async def test_probe_tells_silence_from_an_unusable_answer():
    async with FakeNis() as nis:
        port = nis.port
    p = await apcupsd.probe(_cfg(port))
    assert not p.reachable and {e.status for e in p.entries} == {"error"}
    assert "NISIP" in p.summary

    async with FakeNis("commlost") as nis:
        p = await apcupsd.probe(_cfg(nis.port))
    assert not p.reachable and {e.status for e in p.entries} == {"stale"}
    assert "answers, but the reading cannot be used" in p.summary
    assert "NISIP" not in p.summary  # the network is fine; do not send them there


# --- dispatcher, config, API --------------------------------------------------------------
@pytest.mark.asyncio
async def test_dispatcher_polls_probes_and_estimates_power():
    async with FakeNis("mains") as nis:
        s = await sources.poll(_cfg(nis.port))
        p = await sources.probe(_cfg(nis.port))
    assert s.reachable and p.reachable
    assert (s.power_w, s.power_estimated) == (370, True)  # 37 % of 1000 W


@pytest.mark.asyncio
async def test_power_control_is_refused_for_apcupsd():
    cfg = ApcupsdConfig(id="a", host="127.0.0.1", port=1)
    for result in (await sources.power_off(cfg, "shutdown.return"),
                   await sources.power_cycle(cfg),
                   await sources.power_off_check(cfg),
                   await sources.power_off_test(cfg)):
        assert not result.ok


def test_config_roundtrip_next_to_the_other_sources():
    cfg = AppConfig.model_validate({"ups": [
        {"type": "snmp", "id": "s", "host": "127.0.0.1"},
        {"type": "nut", "id": "n", "host": "127.0.0.1", "ups_name": "ups",
         "power_off": {"enabled": True, "delay_s": 300}},
        {"type": "apcupsd", "id": "a", "host": "127.0.0.1"},
    ]})
    cfg = AppConfig.model_validate_json(cfg.model_dump_json())
    assert [type(u) for u in cfg.ups] == [SnmpConfig, NutConfig, ApcupsdConfig]
    assert cfg.ups[1].power_off.enabled and cfg.ups[1].power_off.delay_s == 300
    assert cfg.ups[2].port == 3551 and not hasattr(cfg.ups[2], "power_off")
    assert UPS_SOURCE_MODELS["apcupsd"] is ApcupsdConfig
    assert sources.poll_budget_s(cfg.ups[2]) >= cfg.ups[2].timeout_s + 0.5


def test_out_of_range_settings_are_repaired_and_reported():
    cfg = ApcupsdConfig(host="127.0.0.1", port=0, timeout_s=-1)
    assert (cfg.port, cfg.timeout_s) == (3551, 3.0)
    assert len(cfg._corrections) == 2


def test_an_entry_without_a_host_is_incomplete():
    assert AppConfig.incomplete_ups(ApcupsdConfig(id="a")) == "no address to poll"
    assert AppConfig.incomplete_ups(ApcupsdConfig(id="a", host="nas")) == ""


def test_the_card_payload_saves_and_a_type_switch_inherits_no_secret():
    """Exactly what upsFromCard() in app.js sends for an apcupsd card."""
    existing = AppConfig(ups=[NutConfig(id="u1", host="10.0.0.2", ups_name="ups",
                                        password="keepme")])
    incoming = {"ups": [{
        "id": "u1", "name": "Rack", "type": "apcupsd", "host": "10.0.0.5", "port": 3551,
        "timeout_s": 3, "nominal_power_w": None,
        "overrides": {"on_battery_seconds": None, "runtime_below_minutes": None,
                      "charge_below_percent": None, "on_battery_low": None,
                      "comm_loss_shutdown_after_min": None, "keep_shutdown_on_comm_loss": None},
    }], "hosts": []}
    merged = main._merge_config(incoming, existing)
    assert isinstance(merged.ups[0], ApcupsdConfig)
    assert merged.ups[0].host == "10.0.0.5"
    assert "keepme" not in merged.model_dump_json()


@pytest.mark.asyncio
async def test_the_ups_test_button_works_for_apcupsd(monkeypatch):
    monkeypatch.setattr(main, "engine", Engine(AppConfig()))
    async with FakeNis("battery") as nis:
        out = await main.api_test_ups({"id": "a", "type": "apcupsd", "host": "127.0.0.1",
                                       "port": nis.port, "timeout_s": 1})
    assert out["reachable"] and out["power_source"] == "battery"
    assert out["probe"]["ok_count"] == 7


# --- through the engine: does it shut down when it must, and only then? ------------------
def _engine(th: Thresholds) -> tuple[Engine, list]:
    cfg = AppConfig(dry_run=True, thresholds=th,
                    ups=[ApcupsdConfig(id="a", name="Rack", host="127.0.0.1")],
                    hosts=[PveHostConfig(name="pve01", api_url="x", ups_ids=["a"])])
    eng = Engine(cfg)
    events: list = []

    async def rec(subject, body, severity):
        events.append((code_of(subject), subject, body))

    eng._emit = rec  # type: ignore[assignment]
    return eng, events


async def _feed(eng: Engine, nis: FakeNis, scenario: str, mode: str = "normal") -> UpsState:
    nis.scenario, nis.mode = scenario, mode
    st = await sources.poll(_cfg(nis.port, timeout_s=0.5))
    eng.ups_rt["a"].state = st
    await eng._evaluate()
    return st


ONLY_RUNTIME = Thresholds(on_battery_seconds=None, runtime_below_minutes=5,
                          charge_below_percent=None, on_battery_low=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("th, fires_on", [
    (Thresholds(on_battery_seconds=None, runtime_below_minutes=5,
                charge_below_percent=None, on_battery_low=False), "low"),     # runtime 2 min
    (Thresholds(on_battery_seconds=None, runtime_below_minutes=None,
                charge_below_percent=20, on_battery_low=False), "low"),      # charge 12 %
    (Thresholds(on_battery_seconds=None, runtime_below_minutes=None,
                charge_below_percent=None, on_battery_low=True), "low"),     # LOWBATT
])
async def test_an_outage_fires_through_each_threshold(th, fires_on):
    eng, events = _engine(th)
    async with FakeNis() as nis:
        await _feed(eng, nis, "mains")
        await _feed(eng, nis, "battery")
        assert not eng.shutdown_triggered
        assert any(c == EV.UPS_ON_BATTERY.code for c, _, _ in events)
        await _feed(eng, nis, fires_on)
    assert eng.shutdown_triggered


@pytest.mark.asyncio
async def test_the_time_trigger_runs_on_our_own_clock():
    eng, _ = _engine(Thresholds(on_battery_seconds=120, runtime_below_minutes=None,
                                charge_below_percent=None, on_battery_low=False))
    async with FakeNis() as nis:
        await _feed(eng, nis, "battery")
        assert not eng.shutdown_triggered  # TONBATT 60 s is the device's claim, not ours
        eng.ups_rt["a"].on_battery_since = datetime.now(timezone.utc) - timedelta(seconds=121)
        await _feed(eng, nis, "battery")
    assert eng.shutdown_triggered


@pytest.mark.asyncio
async def test_mains_return_clears_the_outage():
    eng, events = _engine(Thresholds())
    async with FakeNis() as nis:
        await _feed(eng, nis, "battery")
        await _feed(eng, nis, "mains")
    assert eng.ups_rt["a"].on_battery_since is None
    assert any(c == EV.UPS_MAINS_RESTORED.code for c, _, _ in events)
    assert not eng.shutdown_triggered


@pytest.mark.asyncio
async def test_shutting_down_fires_at_once_after_an_outage_began():
    """Only a runtime threshold, 30 min left: nothing of ours would fire for a long time.
    apcupsd decides its battery will not last — that has to be enough."""
    eng, _ = _engine(ONLY_RUNTIME)
    async with FakeNis() as nis:
        await _feed(eng, nis, "battery")
        assert not eng.shutdown_triggered
        await _feed(eng, nis, "shutting", )
    assert eng.shutdown_triggered


@pytest.mark.asyncio
async def test_shutting_down_fires_on_a_cold_start():
    eng, _ = _engine(ONLY_RUNTIME)
    async with FakeNis() as nis:
        await _feed(eng, nis, "shutting")
    assert eng.shutdown_triggered


@pytest.mark.asyncio
async def test_the_trigger_stays_latched_when_apcupsd_then_goes_away():
    """apcupsd is on a machine that is shutting down: silence is what comes next."""
    eng, _ = _engine(ONLY_RUNTIME)
    async with FakeNis() as nis:
        await _feed(eng, nis, "shutting")
        port = nis.port
    eng.ups_rt["a"].state = await sources.poll(_cfg(port, timeout_s=0.3))
    assert not eng.ups_rt["a"].state.answered
    await eng._evaluate()
    assert eng.ups_rt["a"].triggered and eng.shutdown_triggered


@pytest.mark.asyncio
async def test_commlost_never_arms_the_comms_loss_opt_in():
    """apcupsd answering 'I lost the UPS' is not a silent network; the opt-in shuts the
    whole estate down on silence only."""
    eng, events = _engine(Thresholds(comm_loss_shutdown_after_min=1,
                                     unreachable_alarm_after_polls=1))
    async with FakeNis() as nis:
        await _feed(eng, nis, "commlost")
        eng.ups_rt["a"].unreachable_since = datetime.now(timezone.utc) - timedelta(minutes=30)
        await _feed(eng, nis, "commlost")
    assert not eng.shutdown_triggered
    codes = [c for c, _, _ in events]
    assert EV.UPS_UNREADABLE.code in codes
    assert EV.UPS_UNREACHABLE_PROLONGED.code not in codes


@pytest.mark.asyncio
async def test_a_silent_apcupsd_does_arm_the_comms_loss_opt_in():
    eng, events = _engine(Thresholds(comm_loss_shutdown_after_min=1,
                                     unreachable_alarm_after_polls=1))
    async with FakeNis() as nis:
        port = nis.port
    for _ in range(2):
        eng.ups_rt["a"].state = await sources.poll(_cfg(port, timeout_s=0.3))
        await eng._evaluate()
        eng.ups_rt["a"].unreachable_since = datetime.now(timezone.utc) - timedelta(minutes=2)
    assert eng.shutdown_triggered
    assert EV.UPS_UNREACHABLE_PROLONGED.code in [c for c, _, _ in events]


@pytest.mark.asyncio
async def test_unusable_data_mid_outage_is_not_mains():
    """ONBATT, then COMMLOST: no 'mains restored', the outage timer keeps running."""
    eng, events = _engine(Thresholds())
    async with FakeNis() as nis:
        await _feed(eng, nis, "battery")
        since = eng.ups_rt["a"].on_battery_since
        await _feed(eng, nis, "commlost")
        await _feed(eng, nis, "stale")
    assert eng.ups_rt["a"].on_battery_since == since
    assert EV.UPS_MAINS_RESTORED.code not in [c for c, _, _ in events]


@pytest.mark.asyncio
async def test_unusable_data_mid_outage_keeps_the_blind_countdown():
    eng, _ = _engine(Thresholds(on_battery_seconds=120, runtime_below_minutes=None,
                                charge_below_percent=None, on_battery_low=False,
                                keep_shutdown_on_comm_loss=True))
    async with FakeNis() as nis:
        await _feed(eng, nis, "battery")
        eng.ups_rt["a"].on_battery_since = datetime.now(timezone.utc) - timedelta(seconds=121)
        await _feed(eng, nis, "commlost")
    assert eng.shutdown_triggered


@pytest.mark.asyncio
async def test_the_evidence_line_of_a_shutdown_leads_with_the_status():
    eng, _ = _engine(ONLY_RUNTIME)
    async with FakeNis() as nis:
        await _feed(eng, nis, "shutting")
    line = eng.ups_rt["a"].state.readable_raw()
    assert line.startswith("STATUS=SHUTTING DOWN, BCHARGE=8.0 Percent, TIMELEFT=2.0 Minutes")
    assert "HOSTNAME" not in line and "SERIALNO" not in line


def test_simulator_scenarios_all_parse():
    for scenario in ("mains", "battery", "low", "shutting", "legacy"):
        assert _apply(build_report(scenario)).reachable, scenario
