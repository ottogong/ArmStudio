"""Qt-free arbitration, lifecycle, stress and role checks. Never opens a serial device."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter, sleep
from unittest import TestCase, main

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.hardware.api import RobotEndpoint, Robot, mock_robot
from studio.hardware.contracts import DeviceError
from studio.hardware.mock import MockRobotDriver
from studio.hardware.ports import PortLease
from studio.hardware.service import HardwareService


YES = dict(confirmed=True)
LINE = dict(angle=90, distance=35, **YES)
SWEEP = dict(degrees=15, **YES)


def until(check, timeout=5):
    start = perf_counter()
    while not check():
        if perf_counter()-start > timeout:
            raise AssertionError("Timed out waiting for service")
        sleep(.005)


class HardwareTests(TestCase):
    def bench(self, driver=None):
        driver = driver or MockRobotDriver(duration=.12, settle_s=0)
        s = HardwareService(driver)
        self.addCleanup(s.close)
        s.connect().result(2)
        return s, driver

    def test_port_lease(self):
        a, b = MockRobotDriver(), MockRobotDriver()
        a.port, b.port = "com123", r"\\.\COM123"
        s, _ = self.bench(a)
        other = HardwareService(b)
        self.addCleanup(other.close)
        with self.assertRaisesRegex(DeviceError, "port_busy"):
            other.connect().result(2)
        self.assertEqual(b.opens, 0)
        with self.assertRaises(DeviceError):
            PortLease("COM123:").acquire()
        s.close()
        other.connect().result(2)
        self.assertEqual(b.opens, 1)

    def test_hold_and_reconnect(self):
        s, d = self.bench()
        first = s.status()["connection_id"]
        self.assertFalse(s.status()["enabled"])
        with self.assertRaises(DeviceError):
            s.connect()
        with self.assertRaises(DeviceError):
            s.start("hold", YES)
        s.enable(True)
        s.start("hold", YES).result(2)
        sleep(.35)  # No event loop.
        self.assertGreaterEqual(d.beats, 4)
        with self.assertRaises(DeviceError):
            s.start("hold", YES)
        for change in (dict(distance=11), dict(angle=360), dict(angle=True), dict(extra=0),
                       dict(angle=-1), dict(confirmed=1)):
            with self.assertRaises((DeviceError, ValueError)):
                s.start("test_line", LINE | change)
        motion = s.start("test_line", LINE)
        self.assertFalse(motion.cancel())
        with self.assertRaises(DeviceError):
            s.start("test_line", LINE)
        final = motion.result(5)
        self.assertEqual(final["pulses"], {"J1":416,"J2":446})
        self.assertTrue(final["aligned"])
        self.assertEqual(d.starts, 1)
        s.close()
        self.assertFalse(s.status()["commanded_deg"])
        s.connect().result(2)
        self.assertNotEqual(s.status()["connection_id"], first)
        self.assertFalse(s.status()["enabled"] or s.status()["telemetry"]["holding"])
        self.assertEqual(d.starts, 1)

    def test_script_ownership(self):
        s,d = self.bench()
        s.enable(True)
        reader = Robot(RobotEndpoint(s).request)
        self.assertFalse(reader.status()["script_allowed"])
        with self.assertRaises(DeviceError):
            reader.hold(confirmed=True)
        grant = s.claim_script()
        with self.assertRaises(DeviceError):
            s.claim_script()
        with self.assertRaises(DeviceError):
            s.start("hold", YES)
        robot = Robot(RobotEndpoint(s, grant).request)
        with self.assertRaises(DeviceError):
            robot.hold()
        robot.hold(confirmed=True)
        robot.test_line(90, 35, confirmed=True)
        until(lambda: d.starts == 1)
        s.end_script(grant)
        with self.assertRaisesRegex(DeviceError, "cancelled"):
            robot.wait()
        self.assertEqual(s.status()["state"], "connected")
        self.assertFalse(s.status()["enabled"])
        self.assertFalse(s.status()["commanded_deg"])
        s.enable(True)
        with self.assertRaises(DeviceError):
            robot.hold(confirmed=True)

    def test_failures(self):
        for failure in ("firmware","malformed","timeout","disconnect"):
            d = MockRobotDriver()
            d.inject(failure)
            s = HardwareService(d)
            with self.assertRaises(DeviceError):
                s.connect().result(2)
            self.assertEqual(s.status()["state"], "fault")
            self.assertFalse(d.connected)
        s,d = self.bench(MockRobotDriver(duration=.55))
        for failure in ("timeout","disconnect","malformed"):
            s.enable(True)
            job = s.start("test_sweep", SWEEP)
            until(lambda: s.status()["commanded_deg"])
            d.inject(failure)
            with self.assertRaises(DeviceError):
                job.result(3)
            self.assertEqual(s.status()["state"], "fault")
            self.assertFalse(s.status()["commanded_deg"] or s.status()["enabled"])
            if failure == "timeout":
                self.assertEqual(s.status()["error_code"], "timeout")
            s.connect().result(2)
        self.assertEqual(d.starts,3)

    def test_expiry(self):
        s,d = self.bench(MockRobotDriver(hold_s=.25))
        s.enable(True)
        s.start("hold", YES).result(1)
        until(lambda: s.status()["error_code"] == "expired")
        self.assertFalse(s.status()["enabled"])
        self.assertEqual(d.starts,0)

    def test_state_independent_of_views(self):
        s,d = self.bench()
        s.enable(True)
        job = s.start("test_sweep", SWEEP)
        def read(_):
            for i in range(250):
                snapshot = s.status()
                snapshot["telemetry"]["reason"] = "BAD"
                s.records(tail=2)
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(read, range(4)))
        self.assertEqual(job.result(5)["telemetry"]["reason"], "DONE")
        self.assertEqual(d.opens,1)
        with TemporaryDirectory() as folder:
            for wire in (True,False):
                path = Path(folder)/"records.jsonl"
                s.export_records(path,wire=wire)
                rows = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
                self.assertTrue(rows)
                self.assertTrue(all((r["event"] in ("tx","rx")) == wire for r in rows))
                self.assertTrue(all(a["host_s"] <= b["host_s"] for a,b in zip(rows, rows[1:])))

    def test_custom_driver(self):
        s,d = self.bench(MockRobotDriver(("base","lift","end"),duration=.08))
        self.assertEqual(set(s.joints()),set(d.names))
        self.assertEqual(set(s.motion_profile()["joints"]), set(d.names))
        s.enable(True)
        with self.assertRaisesRegex(DeviceError, "unsupported"):
            s.start("test_line", LINE)
        s.start("test_jog",dict(joint="lift",degrees=5,**YES)).result(2)
        self.assertEqual(s.joints()["lift"]["pulses"],10)

    def test_future_reentrant_reconnect(self):
        class Failed(MockRobotDriver):
            def connect(self):
                barrier.wait(1)
                return super().connect()
        barrier, started = Event(), Event()
        d = Failed()
        d.inject("timeout")
        s = HardwareService(d)
        self.addCleanup(s.close)
        def again(_):
            s.connect()
            started.set()
        result = s.connect()
        result.add_done_callback(again)
        barrier.set()
        self.assertTrue(started.wait(2))
        self.assertEqual(s.disconnect().result(2)["state"], "disconnected")
        self.assertFalse(d.connected)

    def test_api(self):
        with mock_robot() as robot:
            self.assertTrue(robot.status()["is_mock"])
            robot.test_joint(1,"A",32,12,"ramp",both=False,confirmed=True)
            self.assertEqual(robot.wait()["pulses"]["J1"],64)
            self.assertFalse(robot.stop()["enabled"])


if __name__ == "__main__":
    assert "PySide6" not in sys.modules and "serial" not in sys.modules
    main(verbosity=2)
