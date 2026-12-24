"""Offline D2V15 checks. Both port discovery and the serial constructor are replaced."""
from contextlib import contextmanager
from itertools import product
from pathlib import Path
import sys
from threading import Event
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.hardware import xh09
from studio.hardware.api import Robot, RobotEndpoint
from studio.hardware.contracts import DeviceError
from studio.hardware.service import HardwareService
from studio.hardware.xh09_presets import prepare_preset
from studio.hardware.xh09_protocol import PINS


IDLE = "XH09 D2V15 IDLE 0 0 IDLE 0 0 1 00000000 0 0 0 0 0 0 0 0 0 0 0 0 0"
HELD = "XH09 D2V15 IDLE 0 0 IDLE 0 0 1 10000001 0 0 0 0 0 0 0 0 0 1 30000 3 0"
SETTLE = "XH09 D2V15 SETTLE 0 0 RUN 0 0 1 10000003 0 0 0 0 0 0 0 0 0 0 0 1 0"
DONE = "XH09 D2V15 DONE 32 32 DONE 12000 12100 1 10000003 0 0 0 0 64 0 0 12000 12000 0 0 0 0"
JOG = dict(axis=1, direction="A", count=32, curve="flat", period_ms=12, both=False, confirmed=True)
READY = "READY 10000003 FLAT 1 A 32 12"


class ScriptedPort:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.opened = self.closed = 0
        self.sent = []
        self.port = self.rts = self.dtr = None

    def open(self):
        assert self.port == "virtual" and self.rts is self.dtr is False
        self.opened += 1

    def reset_input_buffer(self):
        assert self.opened == 1 and not self.sent

    def write(self, packet):
        assert packet.endswith(b"\n")
        self.sent.append(packet.decode("ascii").strip())
        return len(packet)

    def read_until(self, term, size):
        assert term == b"\n" and size == 160
        data = next(self.replies)
        if callable(data):
            data = data()
        if isinstance(data, Exception):
            raise data
        return data if isinstance(data, bytes) else (data + "\r\n").encode("ascii")

    def close(self):
        self.closed += 1


@contextmanager
def scripted(*replies):
    port = ScriptedPort(replies)
    driver = xh09.XH09Driver("virtual")
    with (patch.object(xh09, "ports", return_value=["virtual"]),
          patch.object(xh09.serial, "Serial", return_value=port) as constructor,
          patch.object(xh09.time, "sleep")):
        try:
            yield driver, port
        finally:
            driver.disconnect()
            constructor.assert_called_once_with(port=None, baudrate=115200, timeout=.13, write_timeout=.08)
            assert port.opened == port.closed == 1


class DriverChecks(unittest.TestCase):
    def test_identity_pins_and_timeout(self):
        for line, error in ((IDLE.replace("D2V15", "D2V14"), RuntimeError),
                            ("invalid ack", RuntimeError), (b"partial", TimeoutError),
                            (IDLE.replace(" 1 00000000", " 0 00000000"), RuntimeError),
                            (HELD, RuntimeError), (OSError("USB"), OSError)):
            with scripted(line) as (driver, port):
                with self.assertRaises(error):
                    driver.connect()
                self.assertEqual(port.sent, ["?"])
        with scripted(IDLE, PINS.replace("STEP1=0", "STEP1=1")) as (driver, port):
            with self.assertRaises(RuntimeError):
                driver.connect()
            self.assertEqual(port.sent, ["?", "PINS"])

    def test_challenge_and_no_implicit_motion(self):
        with scripted(IDLE, PINS, IDLE, PINS, IDLE, PINS, "LEG A", READY, SETTLE, DONE,
                      DONE, PINS, IDLE, PINS) as (driver, port):
            driver.connect()
            driver.connect()
            self.assertEqual(port.sent, ["?", "PINS"] * 2)
            with self.assertRaises(ValueError):
                driver.execute("test_joint", dict(JOG, confirmed=False), Event(), lambda _: None)
            with self.assertRaises(ValueError):
                driver.execute("test_joint", dict(JOG, count=33), Event(), lambda _: None)
            self.assertEqual(port.sent, ["?", "PINS"] * 2)
            steps = []
            result = driver.execute("test_joint", JOG, Event(), steps.append)
            self.assertEqual([v["phase"] for v in steps], ["SETTLE"])
            self.assertEqual(driver.observation("test_joint", JOG, result),
                             dict(commanded_deg={}, pulses={"J1": 64, "J2": 0}))
            self.assertEqual(port.sent[4:], ["?", "PINS", "LEG?", "PREP FLAT 1 A 32 12",
                                             "GO 10000003", "K 10000003", "?", "PINS"])
            with self.assertRaises(RuntimeError):
                driver.status()  # board reset to the initial ticket
            self.assertEqual(port.sent.count("GO 10000003"), 1)

    def test_hold_expiry_and_heartbeat(self):
        expired = IDLE.replace("IDLE 0 0 IDLE", "IDLE 0 0 EXPIRED").replace("00000000", "10000001")
        with scripted(IDLE, PINS, IDLE, PINS, "LEG A", "READY 10000001 LOCK", HELD,
                      HELD.replace("30000", "29500"), expired, expired, PINS) as (driver, port):
            driver.connect()
            driver.hold(Event())
            with self.assertRaises(ValueError):
                driver.hold(Event())
            with self.assertRaises(ValueError):
                driver.execute("test_line", dict(distance=10, angle=0, confirmed=True), Event(), None)
            self.assertEqual(driver.status()["reason"], "EXPIRED")
            self.assertFalse(driver.status()["holding"])
            self.assertEqual(port.sent[5:], ["PREP LOCK", "GO 10000001", "K 10000001",
                                             "K 10000001", "?", "PINS"])

    def test_snapshot_windows_without_io(self):
        driver = xh09.XH09Driver("virtual")
        held = xh09.decode(HELD)
        initial = held.copy()
        line = dict(distance=35, angle=359, confirmed=True)
        leg = dict(direction="B", period_ms=2.5, curve="quintic", confirmed=True)
        elbow = dict(count=1400, period_ms=1.25, curve="quintic", confirmed=True)
        with patch.object(driver, "_request", side_effect=AssertionError("preflight touched USB")):
            for action, p, minimum in (("test_line", line, 9000), ("test_leg", leg, 16000),
                                       ("test_elbow", elbow, 10000)):
                for remaining in (minimum, 29000):
                    driver.check_snapshot(action, p, dict(held, remaining_ms=remaining))
                for change in (dict(remaining_ms=minimum-1), dict(remaining_ms=29001),
                               dict(edges1=1), dict(edges2=1), dict(phase="DONE"), dict(holding=False)):
                    with self.assertRaises(ValueError):
                        driver.check_snapshot(action, p, dict(held, remaining_ms=29000) | change)
            large = dict(radius=100, mounted=True, curve="quintic", confirmed=True, large_confirmed=True)
            with self.assertRaises(ValueError):
                driver.check_snapshot("test_circle", large, xh09.decode(IDLE))
            driver.check_snapshot("test_circle", dict(large, mounted=False), xh09.decode(IDLE))
            driver.check_snapshot("test_joint", dict(JOG, both=True), held)
        self.assertEqual(held, initial)

    def test_preflight_rejects_before_prompt_or_request(self):
        with scripted(IDLE, PINS, IDLE, PINS, "LEG A", "READY 10000001 LOCK", HELD,
                      IDLE, PINS) as (driver, port):
            # Freeze the polling interval so only explicit operations can write to this scripted wire.
            driver.idle_poll_s = driver.hold_poll_s = 60
            service = HardwareService(driver)
            prompts = []
            try:
                service.connect().result(2)
                service.enable(True)
                grant = service.claim_script()
                endpoint = RobotEndpoint(service, grant, lambda op, p: prompts.append(op) or True)
                robot = Robot(endpoint.request)
                robot.hold(confirmed=True)
                before = service.status(), service.record_count(), list(port.sent)
                with self.assertRaises(ValueError):
                    robot.test_line(90, 35, confirmed=True)  # no 1 s settling time yet
                with self.assertRaises(ValueError):
                    service.start("test_leg", dict(direction="A", period_ms=4, curve="quintic",
                                                   confirmed=True), grant=grant)
                with self.assertRaises(DeviceError):
                    service.check_start("test_joint", dict(JOG, both=True))  # script owns control
                service.check_start("test_joint", dict(JOG, both=True), grant=grant)
                self.assertEqual(prompts, ["hold"])
                self.assertEqual(before, (service.status(), service.record_count(), port.sent))
            finally:
                service.close()

    def test_preflight_rechecked_against_fresh_heartbeat(self):
        # The confirmation window can outlast the remaining start budget.
        with scripted(IDLE, PINS, IDLE, PINS, "LEG A", "READY 10000001 LOCK",
                      HELD.replace("30000", "9000"), HELD.replace("30000", "8999"),
                      IDLE, PINS) as (driver, port):
            driver.idle_poll_s = driver.hold_poll_s = 60
            service = HardwareService(driver)
            try:
                service.connect().result(2)
                service.enable(True)
                service.start("hold", {"confirmed": True}).result(2)
                line = dict(distance=35, angle=90, confirmed=True)
                service.check_start("test_line", line)
                with self.assertRaises(DeviceError):
                    service.start("test_line", line).result(2)
                self.assertFalse(service.status()["enabled"])
                self.assertEqual(port.sent[5:], ["PREP LOCK", "GO 10000001", "K 10000001", "STOP", "PINS"])
            finally:
                service.close()

    def test_reject_challenge_or_cancel_before_go(self):
        cancel = Event()
        for ack, error in ((READY.replace("32", "64"), RuntimeError),
                           (READY.replace("10000003", "00000000"), RuntimeError),
                           (lambda: cancel.set() or READY, InterruptedError)):
            with scripted(IDLE, PINS, IDLE, PINS, "LEG A", ack, IDLE, PINS) as (driver, port):
                driver.connect()
                with self.assertRaises(error):
                    driver.execute("test_joint", JOG, cancel, lambda _: None)
                self.assertFalse(any(s.startswith("GO ") for s in port.sent))
                self.assertEqual(port.sent[-2:], ["STOP", "PINS"])

    def test_malformed_or_inconsistent_acks_stop_without_retry(self):
        for ack in (SETTLE.replace("10000003", "10000005"), DONE.replace("64 0", "63 0"),
                    DONE.replace("12000 12100", "11999 12100"), DONE.replace("32 32", "32 31"),
                    "garbage", b"", OSError("USB disconnected")):
            with scripted(IDLE, PINS, IDLE, PINS, "LEG A", READY, ack, IDLE, PINS) as (driver, port):
                driver.connect()
                with self.assertRaises((OSError, RuntimeError)):
                    driver.execute("test_joint", JOG, Event(), lambda _: None)
                self.assertEqual(port.sent[-3:], ["GO 10000003", "STOP", "PINS"])
                self.assertEqual(port.sent.count("GO 10000003"), 1)
        with scripted(IDLE, PINS, IDLE, PINS, "LEG A", READY, b"", b"") as (driver, port):
            driver.connect()
            with self.assertRaisesRegex(RuntimeError, "未确认驱动已释放"):
                driver.execute("test_joint", JOG, Event(), lambda _: None)
            self.assertEqual(port.sent[-1], "STOP")

    def test_preset_combinations(self):
        expected = dict(test_joint=110, test_leg=12, test_elbow=22, test_sweep=2,
                        test_circle=10, test_line=720)
        for action, fields in xh09.presets().items():
            accepted = 0
            for values in product(*fields.values()):
                p = dict(zip(fields, values), confirmed=True)
                if action == "test_circle" and p["radius"] == 100:
                    p["large_confirmed"] = True
                held = p.get("both", action in ("test_line", "test_elbow", "test_leg"))
                try:
                    preset = prepare_preset(action, p, held)
                except ValueError:
                    continue
                self.assertTrue(preset.command.isascii())
                self.assertNotIn("\n", preset.command)
                self.assertLess(len("PREP " + preset.command), 48)
                with self.assertRaises(ValueError):
                    xh09.validate(action, p, not held)
                accepted += 1
            self.assertEqual(accepted, expected[action])
        line = dict(distance=10, angle=0, confirmed=True)
        for extra in (dict(angle=True), dict(angle=0.), dict(distance=10.), dict(angle=-1),
                      dict(angle=360), dict(distance=20), dict(confirmed=1), dict(custom=True)):
            with self.assertRaises(ValueError):
                xh09.validate("test_line", dict(line, **extra), True)
        with self.assertRaises(ValueError):
            xh09.validate("move_to", line, True)
        with self.assertRaises(ValueError):
            xh09.validate("test_circle", dict(radius=100, mounted=False, curve="quintic", confirmed=True), False)
        with scripted(IDLE, PINS) as (driver, port):
            driver.connect()
            large = dict(radius=100, mounted=True, curve="quintic", confirmed=True, large_confirmed=True)
            with self.assertRaises(ValueError):
                driver.execute("test_circle", large, Event(), None)
            self.assertEqual(port.sent, ["?", "PINS"])

    def test_commanded_only(self):
        d = dict(out=1400, back=0, phase="OUT", reason="RUN")
        a = dict(confirmed=True, direction="A")
        self.assertEqual(xh09.commanded("test_leg", a, d), {"J1": 45, "J2": 90})
        self.assertEqual(xh09.commanded("test_elbow", a, d), {"J1": 0, "J2": 45})
        self.assertEqual(xh09.commanded("test_leg", dict(a, direction="B"), dict(d, out=2800)),
                         {"J1": 0, "J2": 90})
        for why in ("STOP", "TIMEOUT", "EXPIRED", "PINS"):
            self.assertEqual(xh09.commanded("test_leg", a, dict(d, reason=why)), {})
        d = dict(reason="RUN", phase="LINE", j1=208, j2=-223)
        self.assertEqual(xh09.commanded("test_line", {}, d), {})
        self.assertAlmostEqual(xh09.commanded("test_line", a, d)["J2"], 90 - 223*360/11200)


if __name__ == "__main__":
    unittest.main()
