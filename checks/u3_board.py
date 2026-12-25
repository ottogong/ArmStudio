"""Portable U3 driver checks. A synthetic UART replaces all serial I/O."""
import sys
import unittest
from contextlib import contextmanager
from math import cos, hypot, radians, remainder, sin
from pathlib import Path
from threading import Event
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.hardware import service, u3
from studio.hardware.contracts import DeviceError
from studio.hardware.u3_protocol import check_motion, decode

ZERO = (0, 0, 0)
IDLE = "XH09 U3V1 IDLE NONE 00000000 0 0 0 0 0 0 0 0 0 0 IDLE"
CONFIRM = {"confirmed": True}
WRIST = dict(CONFIRM, direction="A", angle=45)
LINE = dict(CONFIRM, distance=35, bearing=90)
ANGLES = {14.0625: 160, 45: 512, 90: 1024}
ENDPOINTS = {"CLOSE16": (1352, 860), "RELEASE16": (860, 1352)}
# Reference round-trip counts include pre-alignment and recentering.
GRASP_COUNTS = {
    0: (30, 530, 184), 45: (310, 680, 1160), 90: (416, 446, 2058),
    135: (308, 30, 1148), 180: (30, 472, 184), 225: (280, 622, 1148),
    270: (416, 388, 2058), 315: (278, 88, 1158), 17: (148, 632, 564),
    359: (22, 522, 204),
    # J3, J2 and J1 respectively reverse direction within these feeds.
    92: (416, 428, 2010), 131: (326, 20, 1228), 183: (16, 492, 250),
}


def trace(code):
    """Sparse synthetic samples. Deliberately miss some short phases."""
    if code in ENDPOINTS:
        start, end = ENDPOINTS[code]
        for pwm in (start, 1106, end):
            yield "CLOSE" if code == "CLOSE16" else "OPEN", ZERO, ZERO, pwm, 0, 8
        final = ZERO
    elif code.startswith(("G", "L")):
        steps = 480 if code.startswith("L10") else 1000
        path = [u3.model.line_pose(code, i) for i in range(steps + 1)]
        acc = [tuple(map(abs, path[0]))]
        for a, b in zip(path, path[1:]):
            acc.append(tuple(n + abs(x - y) for n, x, y in zip(acc[-1], a, b)))
        final = tuple(n * 2 for n in acc[-1])
        yield "SETTLE", ZERO, ZERO, 0, 0, 7
        if path[0][2]:
            yield "ALIGN", path[0], acc[0], 0, 0, 7
        for i in (1, steps//2):
            yield "FEED", path[i], acc[i], 0, i, 7
        yield "WAIT", path[-1], acc[-1], 0, steps, 7
        if code.startswith("G"):
            for phase, pwm in (("CLOSE", 1352), ("CLOSE", 860), ("OPEN", 860), ("OPEN", 1352)):
                yield phase, path[-1], acc[-1], pwm, steps, 15
        for i in (steps//2, 0):
            counts = tuple(a - b for a, b in zip(final, acc[i]))
            yield "BACK", path[i], counts, 0, i, 7
        if path[0][2]:
            yield "HOME", path[0], tuple(a-b for a, b in zip(final, acc[0])), 0, 0, 7
        yield "HOLD", ZERO, final, 0, 0, 7
    else:
        axis = 0 if code.startswith("S") else 1 if code.startswith("E") else 2
        mask = 4 if axis == 2 else 3
        yield "SETTLE", ZERO, ZERO, 0, 0, mask
        if code == "E90":
            points = [("OUT", -700), ("WAIT", -1400), ("BACK", 0), ("WAIT", 1400), ("HOME", 700)]
        else:
            d = (int(code[1:-5]) if axis == 2 else
                 {"S15": 467, "S45": 1400, "S90": 2800, "E5": 160, "E15": 467, "E45": 1400}[code])
            d *= -1 if code.startswith(("E", "B")) else 1
            points = [("OUT", d//2), ("WAIT", d), ("BACK", d//2)]
        old = n = 0
        for phase, x in points + [("HOLD", 0)]:
            n += abs(x - old)
            old = x
            pos = tuple(x if k == axis else 0 for k in range(3))
            final = tuple(n if k == axis else 0 for k in range(3))
            yield phase, pos, final, 0, 0, mask
    yield "DONE", ZERO, final, 0, 0, 0


def frame(phase, code, ticket, pos=ZERO, counts=ZERO, pwm=0, index=0, ms=0, enabled=0,
          reason="RUN", firmware="U3V1"):
    fields = ("XH09", firmware, phase, code, ticket, *pos, *counts, pwm, index, ms, enabled, reason)
    return " ".join(map(str, fields))


class Wire:
    def __init__(self, intercept=None, firmware="U3V1"):
        self.intercept = intercept
        self.firmware = firmware
        self.sent = []
        self.last = frame("IDLE", "NONE", "00000000", reason="IDLE", firmware=firmware)
        self.now = 1.
        self.opened = self.closed = False

    def open(self):
        assert self.port == "virtual" and self.rts is self.dtr is False
        assert not self.opened
        self.opened = True

    def reset_input_buffer(self):
        assert self.opened and not self.sent

    def close(self):
        self.closed = True

    def sleep(self, seconds):
        self.now += seconds

    def monotonic(self):
        return self.now

    def write(self, packet):
        assert self.opened and not self.closed
        assert packet.endswith(b"\n") and packet.count(b"\n") == 1
        self.sent.append(packet[:-1].decode("ascii"))
        return len(packet)

    def dispatch(self, cmd):
        if cmd == "?":
            return self.last
        if cmd.startswith("PREP "):
            assert self.last.split()[2] in ("IDLE", "DONE")
            self.code = cmd[5:]
            self.ticket = f"{2*len(self.sent)+1:08x}"
            self.frames = trace(self.code)
            self.elapsed = 0
            return frame("ARM", self.code, self.ticket, reason="READY", firmware=self.firmware)
        if cmd == "STOP":
            parts = self.last.split()
            return " ".join(parts[:2] + ["FAULT"] + parts[3:11] + ["0"] + parts[12:14] + ["0", "STOP"])
        verb = "GO" if self.last.split()[2] == "ARM" else "K"
        assert cmd == f"{verb} {self.ticket}"
        phase, pos, counts, pwm, index, enabled = next(self.frames)
        self.elapsed += 60
        reason = "DONE" if phase == "DONE" else "RUN"
        return frame(phase, self.code, self.ticket, pos, counts, pwm, index, self.elapsed, enabled,
                     reason, self.firmware)

    def read_until(self, sep, size):
        assert sep == b"\n"
        self.now += .001
        cmd = self.sent[-1]
        self.last = self.dispatch(cmd)
        reply = self.intercept(cmd, self.last) if self.intercept else self.last
        return reply if isinstance(reply, bytes) else (reply + "\n").encode("ascii")[:size]


@contextmanager
def bench(intercept=None, *, driver_type=u3.U3Driver, firmware="U3V1"):
    wire = Wire(intercept, firmware)

    class Cancel(Event):
        def wait(self, timeout):
            wire.sleep(timeout)
            return self.is_set()

    with (patch.object(u3, "ports", return_value=["virtual"]),
          patch.object(u3.serial, "Serial", return_value=wire) as opened,
          patch.object(u3, "time", wire), patch.object(service, "Event", Cancel)):
        driver = driver_type("virtual")
        driver.idle_poll_s = 60
        robot = service.HardwareService(driver)
        try:
            yield robot, wire
        finally:
            robot.close()
            assert wire.closed and opened.call_count == 1
            assert opened.call_args.kwargs["baudrate"] == 115200


class BenchTests(unittest.TestCase):
    def test_firmware_mismatch_and_version_isolation(self):
        for driver, wrong in ((u3.U3Driver, "U3V2"), (u3.U3V2Driver, "U3V1")):
            with self.subTest(driver=driver), bench(driver_type=driver, firmware=wrong) as (robot, wire):
                with self.assertRaises(DeviceError):
                    robot.connect().result(2)
                self.assertEqual(set(wire.sent), {"?"})
                self.assertFalse(robot.status()["enabled"])
        with bench() as (robot, wire):
            robot.connect().result(2)
            robot.enable(True)
            for op, params in (("u3_line", dict(LINE, bearing=17)),
                               ("u3_grasp", dict(CONFIRM, bearing=17)),
                               ("u3_grasp", dict(CONFIRM, bearing=90))):
                with self.assertRaises((DeviceError, ValueError)):
                    robot.start(op, params)
            self.assertEqual(set(wire.sent), {"?"})

    def test_v2_all_integer_bearings_and_whitelist(self):
        other = {c for c in u3.model.CODES if not c.startswith(("L", "G"))}
        codes = {f"{prefix}{a}" for prefix in ("L10A", "L35A", "G35A") for a in range(360)}
        self.assertEqual(u3.model.V2_CODES, codes | other)
        for firmware, code in (("U3V1", "G35A90"), ("U3V1", "L10A17"), ("U3V2", "G35A00"),
                               ("U3V2", "G35A360"), ("U3V2", "G10A17"), ("U3V2", "L35A017")):
            with self.subTest(firmware=firmware, code=code), self.assertRaises(ValueError):
                decode(frame("ARM", code, "12345679", reason="READY", firmware=firmware), firmware)
        with bench(driver_type=u3.U3V2Driver, firmware="U3V2") as (robot, wire):
            status = robot.connect().result(2)
            self.assertEqual(status["device_id"], u3.model.V2_ID)
            self.assertEqual(status["telemetry"]["firmware"], "U3V2")
            self.assertFalse(status["enabled"])
            robot.enable(True)
            for action, base in (("u3_line", LINE), ("u3_grasp", CONFIRM)):
                for a in range(360):
                    robot.check_start(action, dict(base, bearing=a))
                for a in (-1, 360, False, 23.0, 23.5, "037", None):
                    with self.subTest(action=action, angle=a), self.assertRaises((DeviceError, ValueError)):
                        robot.start(action, dict(base, bearing=a))
                with self.assertRaises((DeviceError, ValueError)):
                    robot.start(action, dict(base, bearing=45, distance=85))
            self.assertEqual(set(wire.sent), {"?"})

    def test_v2_grasp_dispatch_and_reversals(self):
        with bench(driver_type=u3.U3V2Driver, firmware="U3V2") as (robot, wire):
            robot.connect().result(2)
            robot.enable(True)
            for bearing, expected in GRASP_COUNTS.items():
                with self.subTest(bearing=bearing):
                    result = robot.start("u3_grasp", dict(CONFIRM, bearing=bearing)).result(3)
                    data = result["telemetry"]
                    self.assertEqual((data["code"], data["phase"]), (f"G35A{bearing}", "DONE"))
                    self.assertEqual(tuple(data[f"n{i}"] for i in range(1, 4)), expected)
                    self.assertEqual(result["active_drives"], [])
                    self.assertEqual(result["commanded_deg"], {"J1": 0, "J2": 90, "J3": 0})
                    self.assertFalse(result["measured_deg"])
            for mm, bearing in ((10, 17), (35, 131)):
                result = robot.start("u3_line", dict(CONFIRM, distance=mm, bearing=bearing)).result(3)
                self.assertEqual(result["telemetry"]["code"], f"L{mm}A{bearing}")
            self.assertEqual([s for s in wire.sent if s.startswith("PREP ")],
                             [f"PREP G35A{a}" for a in GRASP_COUNTS] + ["PREP L10A17", "PREP L35A131"])
            self.assertEqual(sum(s.startswith("GO ") for s in wire.sent), len(GRASP_COUNTS) + 2)
            self.assertNotIn("STOP", wire.sent)

    def test_v2_feed_geometry(self):
        # Independently reconstruct the wrist center and jaw axis from the
        # quantized commands. Cover both sides of each alignment wrap.
        for a in range(360):
            for mm, n in ((10, 480), (35, 1000)):
                params = dict(CONFIRM, bearing=a, distance=mm)
                code = u3.model.code_for("u3_line", params, "U3V2")
                self.assertEqual(code, f"L{mm}A{a}")
                if mm == 35:
                    grasp = u3.model.code_for("u3_grasp", dict(CONFIRM, bearing=a), "U3V2")
                    self.assertEqual(grasp, f"G35A{a}")
                    self.assertEqual(u3.model.expected_counts(code), u3.model.expected_counts(grasp))
                for i in (0, n//2, n):
                    p, q, w = u3.model.line_pose(code, i)
                    self.assertLessEqual(abs(w), 1024, code)
                    j1, arm = p*360/11200, 90 + (p+q)*360/11200
                    d = mm*i/n  # At 0, 1/2 and 1, quintic progress equals normalized time.
                    dx = 300*cos(radians(j1)) + 250*cos(radians(arm)) - 300 - d*cos(radians(a))
                    dy = 300*sin(radians(j1)) + 250*sin(radians(arm)) - 250 - d*sin(radians(a))
                    self.assertLess(hypot(dx, dy), .23, (code, i))
                    self.assertLess(abs(remainder(arm + w*360/4096 - a - 90, 180)), .077, (code, i))

    def test_read_only_and_fields(self):
        with bench() as (robot, wire):
            status = robot.connect().result(2)
            self.assertEqual(status["device_id"], "xh09_u3")
            self.assertEqual(status["telemetry"]["firmware"], "U3V1")
            self.assertEqual(status["active_drives"], [])
            self.assertFalse(status["enabled"])
            with self.assertRaises(DeviceError):
                robot.start("u3_line", LINE)
            robot.enable(True)
            with self.assertRaises(DeviceError):
                robot.claim_script()
            for action, params in (
                ("hold", CONFIRM), ("wg_close", {}), ("wg_open", {"confirmed": 1}),
                ("wg_close", dict(CONFIRM, speed=16)), ("wg_wrist", dict(WRIST, angle=91)),
                ("u3_line", dict(LINE, bearing=15)), ("u3_line", dict(LINE, distance=20)),
                ("u3_line", dict(LINE, confirmed=False)), ("u3_line", dict(LINE, bearing=False)),
                ("u3_grasp", dict(CONFIRM, bearing=45)), ("u3_grasp", dict(CONFIRM, bearing=0, distance=10)),
                ("u3_j1", dict(CONFIRM, angle=5)), ("u3_j2", dict(CONFIRM, angle=180)),
            ):
                with self.subTest(params=params), self.assertRaises((DeviceError, ValueError)):
                    robot.start(action, params)
            robot.release().result(2)
        self.assertEqual(set(wire.sent), {"?"})

    def test_prior_done_never_replayed(self):
        with bench() as (robot, wire):
            wire.last = frame("DONE", "E90", "abba0201", counts=(0, 5600, 0), ms=13000, reason="DONE")
            status = robot.connect().result(2)
            self.assertEqual(status["telemetry"]["code"], "E90")
            self.assertFalse(status["motion_id"])
            self.assertFalse(status["active_drives"])
        self.assertEqual(set(wire.sent), {"?"})

    def test_single_shot_presets(self):
        actions = []
        for distance in (10, 35):
            for bearing in range(0, 360, 45):
                actions.append(("u3_line", dict(distance=distance, bearing=bearing), f"L{distance}A{bearing}"))
        actions.extend(("u3_grasp", dict(bearing=b), f"G35A{b}") for b in (0, 180))
        actions.extend(("u3_j1", dict(angle=a), f"S{a}") for a in (15, 45, 90))
        actions.extend(("u3_j2", dict(angle=a), f"E{a}") for a in (5, 15, 45, 90))
        for side in ("A", "B"):
            actions.extend(("wg_wrist", dict(direction=side, angle=a), f"{side}{n}T2000") for a, n in ANGLES.items())
        actions.extend((("wg_close", {}, "CLOSE16"), ("wg_open", {}, "RELEASE16")))
        self.assertEqual({code for _, _, code in actions}, u3.model.CODES)
        with bench() as (robot, wire):
            robot.connect().result(2)
            robot.enable(True)
            for action, fields, code in actions:
                with self.subTest(code=code):
                    result = robot.start(action, dict(CONFIRM, **fields)).result(3)
                    self.assertEqual(result["state"], "connected")
                    self.assertEqual(result["active_drives"], [])
                    data = result["telemetry"]
                    self.assertEqual((data["phase"], data["code"]), ("DONE", code))
                    self.assertFalse(any(data[f"p{i}"] for i in range(1, 4)))
                    self.assertEqual(tuple(data[f"n{i}"] for i in range(1, 4)), u3.model.expected_counts(code))
                    rows = [s for s in robot.records() if s["event"] == "sample" and s["motion_id"] == result["motion_id"]]
                    self.assertTrue(rows)
                    self.assertTrue(all(not s["measured_deg"] and not s["measured_mm"] for s in rows))
                    self.assertTrue(any(s["active_drives"] for s in rows))
        self.assertEqual([s[5:] for s in wire.sent if s.startswith("PREP ")], [c for _, _, c in actions])
        go = [s for s in wire.sent if s.startswith("GO ")]
        self.assertEqual(len(go), len(actions))
        self.assertEqual(len(set(go)), len(actions))
        self.assertNotIn("STOP", wire.sent)

    def test_frame_shapes(self):
        arm = frame("ARM", "S45", "12345679", reason="READY")
        self.assertFalse(decode(arm)["holding"])
        for reply in (
            arm.replace("12345679", "12345678"), arm.replace("S45", "S360"), arm.replace("READY", "RUN"),
            arm.replace("12345679", "1234567B"), arm + " ", IDLE.replace(" 0 ", " -0 ", 1),
            frame("DONE", "E90", "12345679", counts=(0, 2800, 0), ms=5000, reason="DONE"),
            frame("OUT", "E45", "12345679", pos=(0, 10, 0), counts=(0, 10, 0), enabled=3),
            frame("WAIT", "L35A0", "12345679", pos=(15, -265, 92), counts=(15, 265, 92), index=500, enabled=7),
            frame("CLOSE", "L35A0", "12345679", pos=(15, -265, 92), counts=(15, 265, 92), index=1000, enabled=15),
            frame("CLOSE", "G35A0", "12345679", pos=(15, -265, 92), counts=(15, 265, 92), index=1000, enabled=7),
            frame("FEED", "L35A90", "12345679", pos=(208, -223, -1019), counts=(208, 223, 1019), index=1000, enabled=7),
            frame("CLOSE", "CLOSE16", "12345679", pwm=1353, enabled=8),
        ):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                decode(reply)

    def test_unknown_or_busy_firmware(self):
        for reply in (b"incomplete", IDLE + " 0", IDLE.replace("U3V1", "WG2"), IDLE.replace("U3V1", "D2F7"),
                      frame("SETTLE", "S45", "00000001", enabled=3),
                      frame("FAULT", "S45", "00000001", reason="TIMEOUT")):
            with self.subTest(reply=reply), bench(lambda *_, value=reply: value) as (robot, wire):
                with self.assertRaises(DeviceError):
                    robot.connect().result(2)
                self.assertEqual(robot.status()["state"], "fault")
                self.assertEqual(set(wire.sent), {"?"})

    def test_terminal_tick_before_clock_rolls_to_next_ms(self):
        kwargs = dict(code="S45", ticket="00000001", counts=(2800, 0, 0), ms=13050)
        hold = decode(frame("HOLD", enabled=3, **kwargs))
        done = decode(frame("DONE", reason="DONE", **kwargs))
        check_motion(hold, done)
        with self.assertRaises(ValueError):
            check_motion(hold, hold)
        with self.assertRaises(ValueError):
            check_motion(hold, dict(done, ms=13049))

    def test_wrong_challenge_does_not_start(self):
        for error in ("zero", "even", "wrong_code", "expired", "duplicate"):
            def corrupt(cmd, line):
                if cmd.startswith("PREP "):
                    pieces = line.split()
                    if error == "wrong_code":
                        pieces[3] = "E90"
                    elif error == "expired":
                        wire.sleep(.401)
                    else:
                        pieces[4] = {"zero": "00000000", "even": "00000002", "duplicate": "0000000f"}[error]
                    return " ".join(pieces)
                return line

            with self.subTest(error=error), bench(corrupt) as (robot, wire):
                if error == "duplicate":
                    wire.last = frame("DONE", "E90", "0000000f", counts=(0, 5600, 0), ms=13000, reason="DONE")
                robot.connect().result(2)
                robot.enable(True)
                with self.assertRaises(DeviceError):
                    robot.start("u3_line", LINE).result(2)
                self.assertFalse(any(cmd.startswith("GO ") or cmd == "STOP" for cmd in wire.sent))

    def test_no_replay_after_fault_or_stop(self):
        for error in ("lost_go", "ticket", "steps", "time", "mask", "pose", "fault", "cancel", "heartbeat",
                      "frame", "phase", "servo", "incomplete"):
            def corrupt(cmd, line):
                parts = line.split()
                phase = parts[2]
                if cmd.startswith("GO ") and error == "lost_go":
                    return b""
                if phase == "FEED":
                    if error == "cancel":
                        robot.stop()
                    if error == "fault":
                        return frame("FAULT", "L35A90", cmd[2:], reason="TIMEOUT")
                    if error == "heartbeat":
                        wire.sleep(.201)
                    if error == "phase":
                        return frame("SETTLE", "L35A90", cmd[2:], ms=int(parts[13]), enabled=7)
                    for name, idx, val in (("ticket", 4, "ffffffab"), ("steps", 8, "1"),
                                           ("pose", 7, "0"), ("time", 13, "1"),
                                           ("mask", 14, "3"), ("frame", 12, "1001")):
                        if error == name:
                            parts[idx] = val
                if phase == "CLOSE" and error == "servo":
                    parts[11] = "1540"
                if phase == "DONE" and error == "incomplete":
                    parts[9] = "0"
                return " ".join(parts)

            with self.subTest(error=error), bench(corrupt) as (robot, wire):
                robot.connect().result(2)
                robot.enable(True)
                with self.assertRaises(DeviceError):
                    if error == "servo":
                        robot.start("u3_grasp", dict(CONFIRM, bearing=0)).result(2)
                    else:
                        robot.start("u3_line", LINE).result(2)
                self.assertFalse(robot.status()["enabled"])
                self.assertEqual(robot.status()["state"], "fault")
                self.assertEqual(sum(s.startswith("PREP ") for s in wire.sent), 1)
                self.assertEqual(sum(s.startswith("GO ") for s in wire.sent), 1)
                self.assertEqual(wire.sent.count("STOP"), 0 if error == "fault" else 1)


if __name__ == "__main__":
    unittest.main()
