"""Portable U3V1 driver checks. A synthetic UART replaces all serial I/O."""
import sys
import unittest
from contextlib import contextmanager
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
            for phase, pwm in (("CLOSE", 1352), ("CLOSE", 1060), ("OPEN", 860), ("OPEN", 1250)):
                yield phase, path[-1], acc[-1], pwm, steps, 15
        for i in (steps//2, 0):
            counts = tuple(a - b for a, b in zip(final, acc[i]))
            yield "BACK", path[i], counts, 0, i, 7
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


def frame(phase, code, ticket, pos=ZERO, counts=ZERO, pwm=0, index=0, ms=0, enabled=0, reason="RUN"):
    return " ".join(map(str, ("XH09", "U3V1", phase, code, ticket, *pos, *counts, pwm, index, ms, enabled, reason)))


class Wire:
    def __init__(self, intercept=None):
        self.intercept = intercept
        self.sent = []
        self.last = IDLE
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
            return frame("ARM", self.code, self.ticket, reason="READY")
        if cmd == "STOP":
            parts = self.last.split()
            return " ".join(parts[:2] + ["FAULT"] + parts[3:11] + ["0"] + parts[12:14] + ["0", "STOP"])
        verb = "GO" if self.last.split()[2] == "ARM" else "K"
        assert cmd == f"{verb} {self.ticket}"
        phase, pos, counts, pwm, index, enabled = next(self.frames)
        self.elapsed += 60
        reason = "DONE" if phase == "DONE" else "RUN"
        return frame(phase, self.code, self.ticket, pos, counts, pwm, index, self.elapsed, enabled, reason)

    def read_until(self, sep, size):
        assert sep == b"\n"
        self.now += .001
        cmd = self.sent[-1]
        self.last = self.dispatch(cmd)
        reply = self.intercept(cmd, self.last) if self.intercept else self.last
        return reply if isinstance(reply, bytes) else (reply + "\n").encode("ascii")[:size]


@contextmanager
def bench(intercept=None):
    wire = Wire(intercept)

    class Cancel(Event):
        def wait(self, timeout):
            wire.sleep(timeout)
            return self.is_set()

    with (patch.object(u3, "ports", return_value=["virtual"]),
          patch.object(u3.serial, "Serial", return_value=wire) as opened,
          patch.object(u3, "time", wire), patch.object(service, "Event", Cancel)):
        driver = u3.U3Driver("virtual")
        driver.idle_poll_s = 60
        robot = service.HardwareService(driver)
        try:
            yield robot, wire
        finally:
            robot.close()
            assert wire.closed and opened.call_count == 1
            assert opened.call_args.kwargs["baudrate"] == 115200


class BenchTests(unittest.TestCase):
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
