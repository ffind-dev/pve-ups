"""apcupsd NIS tests using the real application configuration and state models."""
import asyncio
import struct
import unittest

from app import sources
from app.config import AppConfig, NutConfig, SnmpConfig, UPS_SOURCE_MODELS

from app.apcupsd import poll, probe
from app.config import ApcupsdConfig


def report(status='ONLINE', metrics=True, stale=False, extra=''):
    return ('APC : 001,036,0815\n'
            'DATE : 2026-12-16 22:00:00 +0200\n'
            f'STATUS : {status}\n'
            'MODEL : Smart-UPS 1500\n'
            + ('BCHARGE : 83.5 Percent\nTIMELEFT : 12.9 Minutes\n'
               'TONBATT : 91 Seconds\nLOADPCT : 33.5 Percent\n'
               'LINEV : 229.3 Volts\nNOMPOWER : 1000 Watts\n' if metrics else '')
            + extra + 'END APC : 2026-12-16 22:' + ('10' if stale else '00') + ':02 +0200\n').encode()


class TestNIS(unittest.IsolatedAsyncioTestCase):
    async def run_server(self, payload, fn=poll, terminate=True, stall=False, partial=False):
        received = []
        tasks = set()
        async def handler(reader, writer):
            task = asyncio.current_task(); tasks.add(task)
            try:
                n = struct.unpack('!H', await reader.readexactly(2))[0]
                received.append(await reader.readexactly(n))
                if partial:
                    writer.write(b'\x00'); await writer.drain()
                elif not stall:
                    # Send frames across arbitrary record and TCP boundaries.
                    for i in range(0, len(payload), 19):
                        chunk = payload[i:i+19]
                        frame = struct.pack('!H', len(chunk)) + chunk
                        for part in (frame[:1], frame[1:]):
                            writer.write(part); await writer.drain()
                    if terminate:
                        writer.write(b'\x00\x00'); await writer.drain()
                if stall or partial:
                    await reader.read()
            finally:
                writer.close(); await writer.wait_closed(); tasks.discard(task)
        async with await asyncio.start_server(handler, '127.0.0.1', 0) as server:
            port = server.sockets[0].getsockname()[1]
            cfg = ApcupsdConfig(host='127.0.0.1', port=port, timeout_s=0.5)
            state = await fn(cfg)
            if tasks: await asyncio.gather(*list(tasks))
        self.assertEqual(received, [b'status'])
        return state

    async def test_online(self):
        s = await self.run_server(report())
        self.assertTrue(s.reachable and s.answered)
        self.assertEqual((s.power_source, s.battery_charge_pct, s.runtime_remaining_min,
                          s.load_pct, s.input_voltage, s.power_nominal_w), ('mains',83,12,33,229.3,1000))
        self.assertIsNone(s.seconds_on_battery)
        self.assertIn('ENDAPC', s.raw)

    async def test_compact_end_marker(self):
        s = await self.run_server(report().replace(b'END APC', b'ENDAPC'))
        self.assertTrue(s.reachable)

    async def test_duplicate_end_marker(self):
        s = await self.run_server(report(extra='ENDAPC : duplicate\n'))
        self.assertFalse(s.reachable)
        self.assertTrue(s.answered)
        self.assertIn('Duplicate', s.error)

    async def test_missing_apc_header(self):
        s = await self.run_server(report().split(b'\n', 1)[1])
        self.assertFalse(s.reachable)
        self.assertTrue(s.answered)

    async def test_battery_low(self):
        s = await self.run_server(report('ONBATT LOWBATT'))
        self.assertTrue(s.reachable)
        self.assertEqual((s.power_source, s.battery_status, s.seconds_on_battery), ('battery','low',91))

    async def test_bad_status(self):
        for status in ('COMMLOST', 'ONLINE SLAVEDOWN', 'SHUTTING DOWN', 'CAL', 'ONLINE ONBATT', ''):
            with self.subTest(status=status):
                s = await self.run_server(report(status))
                self.assertFalse(s.reachable); self.assertTrue(s.answered)
                self.assertEqual(s.power_source,'unknown')

    async def test_stale(self):
        s = await self.run_server(report(stale=True))
        self.assertFalse(s.reachable); self.assertTrue(s.answered)

    async def test_truncated(self):
        s = await self.run_server(report(), terminate=False)
        self.assertFalse(s.reachable); self.assertTrue(s.answered)

    async def test_missing_end(self):
        s = await self.run_server(b'APC : header\nSTATUS : ONLINE\n')
        self.assertFalse(s.reachable); self.assertTrue(s.answered)

    async def test_timeout(self):
        s = await self.run_server(b'', stall=True)
        self.assertFalse(s.reachable); self.assertFalse(s.answered)

    async def test_partial_header(self):
        s = await self.run_server(b'', partial=True)
        self.assertFalse(s.reachable); self.assertTrue(s.answered)

    async def test_missing_metrics(self):
        s = await self.run_server(report('ONBATT', metrics=False))
        self.assertTrue(s.reachable); self.assertIsNone(s.runtime_remaining_min)
        p = await self.run_server(report('ONBATT', metrics=False), fn=probe)
        self.assertTrue(p.reachable); self.assertEqual(set(p.missing_triggers), {'runtime','charge'})

    async def test_invalid_metrics(self):
        s = await self.run_server(report('ONBATT', metrics=False, extra='BCHARGE : -1 Percent\nTIMELEFT : NaN Minutes\n'))
        self.assertTrue(s.reachable); self.assertIsNone(s.battery_charge_pct); self.assertIsNone(s.runtime_remaining_min)

    async def test_probe(self):
        p = await self.run_server(report(), fn=probe)
        self.assertTrue(p.reachable); self.assertEqual(p.ok_count, p.total)
        self.assertFalse(p.missing_triggers)

    async def test_unconfigured(self):
        s = await poll(ApcupsdConfig())
        self.assertFalse(s.reachable); self.assertFalse(s.answered)


    async def test_dispatcher_and_power_estimate(self):
        s = await self.run_server(report(), fn=sources.poll)
        self.assertTrue(s.reachable)
        self.assertEqual(s.power_w, 330)
        self.assertTrue(s.power_estimated)
        p = await self.run_server(report(), fn=sources.probe)
        self.assertTrue(p.reachable)

    async def test_power_control_is_unsupported(self):
        # No live server is needed: the dispatcher must reject non-NUT sources.
        cfg = ApcupsdConfig(host='127.0.0.1', port=1)
        for result in (await sources.power_off(cfg, 'shutdown.return'),
                       await sources.power_cycle(cfg),
                       await sources.power_off_check(cfg),
                       await sources.power_off_test(cfg)):
            self.assertFalse(result.ok)


def test_config_roundtrip():
    cfg = AppConfig.model_validate({'ups': [
        {'type': 'snmp', 'id': 's', 'host': '127.0.0.1'},
        {'type': 'nut', 'id': 'n', 'host': '127.0.0.1', 'ups_name': 'ups',
         'power_off': {'enabled': True, 'delay_s': 300}},
        {'type': 'apcupsd', 'id': 'a', 'host': '127.0.0.1'},
    ]})
    cfg = AppConfig.model_validate_json(cfg.model_dump_json())
    assert [type(u) for u in cfg.ups] == [SnmpConfig, NutConfig, ApcupsdConfig]
    assert cfg.ups[1].power_off.enabled
    assert cfg.ups[1].power_off.delay_s == 300
    assert cfg.ups[2].port == 3551
    assert not hasattr(cfg.ups[2], 'power_off')
    assert UPS_SOURCE_MODELS['apcupsd'] is ApcupsdConfig
    assert sources.poll_budget_s(cfg.ups[2]) >= cfg.ups[2].timeout_s


def test_config_invalid_ranges():
    cfg = ApcupsdConfig(host='127.0.0.1', port=0, timeout_s=-1)
    assert cfg.port == 3551
    assert cfg.timeout_s == 3.0
    assert len(cfg._corrections) == 2
