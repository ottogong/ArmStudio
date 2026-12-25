"""Portable WG2 driver checks. A synthetic UART replaces all serial I/O."""
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.hardware import service, wg2
from studio.hardware.contracts import DeviceError

IDLE = "XH09 WG2 IDLE NONE 00000000 0 0 0 0 IDLE"
CONFIRM = {"confirmed": True}
WRIST = dict(CONFIRM, direction="A", angle=45)
ANGLES = {14.0625: 160, 45: 512, 90: 1024}
ENDPOINTS = {"CLOSE16": (1352, 860), "RELEASE16": (860, 1352)}


def trace(code):
    """Independent sample frames, not a model of the actual motor response."""
    if code in ENDPOINTS:
        start, end = ENDPOINTS[code]
        for pwm, ms in ((start, 12), (start, 160), (1106, 660), (end, 1140), (end, 1830)):
            yield "SERVO", 0, 0, pwm, ms
        yield "DONE", 0, 0, 0, 2000
        return
    assert code.startswith(("A", "B")) and code.endswith("T2000")
    n = int(code[1:-5])
    assert n in ANGLES.values()
    sign = 1 if code[0] == "A" else -1
    leg = 2*n + 200
    yield "OUT", 0, 0, 0, 0
    yield "OUT", sign*n//2, n//2, 0, 60+leg//2
    yield "TURN", sign*n, n, 0, 60+leg
    yield "TURN", sign*n, n, 0, 200+leg
    yield "BACK", sign*n//2, 3*n//2, 0, 710+leg+leg//2
    yield "BACK", 0, 2*n, 0, 710+2*leg
    yield "DONE", 0, 2*n, 0, 810+2*leg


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
            return f"XH09 WG2 ARM {self.code} {self.ticket} 0 0 0 0 READY"
        if cmd == "STOP":
            _, _, _, code, ticket, pos, steps, _, ms, _ = self.last.split()
            return f"XH09 WG2 FAULT {code} {ticket} {pos} {steps} 0 {ms} STOP"
        verb = "GO" if self.last.split()[2] == "ARM" else "K"
        assert cmd == f"{verb} {self.ticket}"
        phase, pos, steps, pwm, ms = next(self.frames)
        reason = "DONE" if phase == "DONE" else "RUN"
        return f"XH09 WG2 {phase} {self.code} {self.ticket} {pos} {steps} {pwm} {ms} {reason}"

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

    with (patch.object(wg2, "ports", return_value=["virtual"]),
          patch.object(wg2.serial, "Serial", return_value=wire) as opened,
          patch.object(wg2, "time", wire), patch.object(service, "Event", Cancel)):
        driver = wg2.WG2Driver("virtual")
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
            self.assertEqual(status["device_id"], "xh09_wg2")
            self.assertEqual(status["telemetry"]["firmware"], "WG2")
            self.assertEqual(status["active_drives"], [])
            self.assertFalse(status["enabled"])
            with self.assertRaises(DeviceError):
                robot.start("wg_wrist", WRIST)
            robot.enable(True)
            with self.assertRaises(DeviceError):
                robot.claim_script()
            for kind, params in (("hold", CONFIRM), ("wg_close", {}), ("wg_open", {"confirmed": 1}),
                                 ("wg_close", dict(CONFIRM, speed=16)), ("wg_wrist", dict(WRIST, angle=91)),
                                 ("wg_wrist", dict(WRIST, direction="C")), ("wg_wrist", dict(WRIST, period=1)),
                                 ("wg_wrist", dict(WRIST, angle=True)), ("wg_wrist", dict(WRIST, confirmed=False))):
                with self.subTest(params=params), self.assertRaises((DeviceError, ValueError)):
                    robot.start(kind, params)
            robot.release().result(2)
        self.assertEqual(set(wire.sent), {"?"})

    def test_prior_read_only_result_never_replayed(self):
        with bench() as (robot, wire):
            wire.last = "XH09 WG2 DONE B1024Q2500 abba0201 0 2048 0 10413 DONE"
            result = robot.connect().result(2)
            self.assertEqual(result["telemetry"]["code"], "B1024Q2500")
            self.assertFalse(result["commanded_deg"] or result["motion_id"] or result["pulses"])
            robot.enable(True)
            with self.assertRaises((DeviceError, ValueError)):
                robot.start("wg_wrist", dict(WRIST, profile="Q", period=2500))
        self.assertEqual(set(wire.sent), {"?"})

    def test_single_shot_commands(self):
        expected = []
        with bench() as (robot, wire):
            robot.connect().result(2)
            robot.enable(True)
            for sign, side in ((1, "A"), (-1, "B")):
                for angle, count in ANGLES.items():
                    params = dict(CONFIRM, direction=side, angle=angle)
                    result = robot.start("wg_wrist", params).result(2)
                    expected.append(f"PREP {side}{count}T2000")
                    self.assertEqual(result["state"], "connected")
                    self.assertEqual(result["active_drives"], [])
                    self.assertEqual(result["telemetry"]["steps"], 2*count)
                    self.assertEqual(result["telemetry"]["pos"], 0)
                    samples = self.samples(robot, result)
                    self.assertTrue(all(not s["telemetry"]["pwm"] for s in samples))
                    turn = next(s for s in samples if s["telemetry"]["phase"] == "TURN")
                    self.assertEqual(turn["active_drives"], ["J3"])
                    self.assertEqual(turn["telemetry"]["pos"], sign*count)
                    self.assertEqual(turn["commanded_deg"].get("J3"), sign*angle)
            for action, code in (("wg_close", "CLOSE16"), ("wg_open", "RELEASE16")):
                result = robot.start(action, CONFIRM).result(2)
                expected.append(f"PREP {code}")
                frames = self.samples(robot, result)
                self.assertEqual(frames[0]["active_drives"], ["MG90S"])
                self.assertEqual(result["active_drives"], [])
                pwm = [r["telemetry"]["pwm"] for r in frames]
                self.assertEqual((pwm[0], pwm[-2]), ENDPOINTS[code])
                self.assertEqual(pwm[-1], 0)
                self.assertTrue(all(not r["telemetry"]["steps"] for r in frames))
        self.assertEqual([s for s in wire.sent if s.startswith("PREP ")], expected)
        go = [s for s in wire.sent if s.startswith("GO ")]
        self.assertEqual(len(set(go)), len(expected))
        self.assertEqual(len(go), len(expected))
        self.assertNotIn("STOP", wire.sent)

    def samples(self, robot, result):
        rows = [s for s in robot.records() if s["event"] == "sample" and s["motion_id"] == result["motion_id"]]
        self.assertEqual(rows[-1]["telemetry"]["phase"], "DONE")
        self.assertTrue(all(not s["measured_deg"] and not s["measured_mm"] for s in rows))
        return rows

    def test_unknown_or_busy_firmware(self):
        for reply in (b"incomplete", IDLE + " 0", IDLE.replace("WG2", "WG1"), IDLE.replace("WG2", "D2F7"),
                      IDLE.replace(" 0 0 0 0 ", " 0 0 860 0 "),
                      "XH09 WG2 OUT A512T2000 00000001 10 10 0 162 RUN",
                      "XH09 WG2 FAULT A512T2000 00000001 10 10 0 162 TIMEOUT"):
            with self.subTest(reply=reply), bench(lambda *_, value=reply: value) as (robot, wire):
                with self.assertRaises(DeviceError):
                    robot.connect().result(2)
                self.assertEqual(robot.status()["state"], "fault")
                self.assertEqual(set(wire.sent), {"?"})

    def test_wrong_challenge_does_not_start(self):
        for change in ("zero", "even", "wrong_code"):
            def corrupt(cmd, line, change=change):
                if cmd.startswith("PREP "):
                    pieces = line.split()
                    if change == "wrong_code":
                        pieces[3] = "B512T2000"
                    else:
                        pieces[4] = "00000000" if change == "zero" else "00000002"
                    return " ".join(pieces)
                return line

            with self.subTest(change=change), bench(corrupt) as (robot, wire):
                robot.connect().result(2)
                robot.enable(True)
                with self.assertRaises(DeviceError):
                    robot.start("wg_wrist", WRIST).result(2)
                self.assertFalse(any(cmd.startswith("GO ") for cmd in wire.sent))

    def test_no_replay_after_fault_or_stop(self):
        for error in ("lost_go", "ticket", "steps", "time", "wrong_sign", "no_turn", "fault", "cancel",
                      "wrong_start", "wrong_pwm", "no_target"):
            grip = error in ("wrong_start", "wrong_pwm", "no_target")

            def corrupt(cmd, line, error=error):
                phase = line.split()[2]
                if cmd.startswith("GO "):
                    if error == "lost_go":
                        return b""
                    if error == "wrong_start":
                        return line.replace(" 1352 ", " 1300 ")
                if cmd.startswith("K ") and phase == "OUT":
                    if error == "cancel":
                        robot.stop()
                    if error == "fault":
                        return f"XH09 WG2 FAULT A512T2000 {cmd[2:]} 256 256 0 672 PINS"
                    if error == "ticket":
                        return line.replace(cmd[2:], "ffffffab")
                    if error == "time":
                        return line.replace(" 672 RUN", " 0 RUN")
                    if error == "steps":
                        return line.replace(" 256 256 ", " 256 257 ")
                    if error == "wrong_sign":
                        return line.replace(" 256 256 ", " -256 256 ")
                if error == "no_turn" and phase == "TURN":
                    return line.replace(" TURN ", " OUT ").replace(" 512 512 ", " 511 511 ")
                if phase == "SERVO":
                    if error == "wrong_pwm":
                        return line.replace(" 1106 ", " 1353 ")
                    if error == "no_target":
                        return line.replace(" 860 ", " 861 ")
                return line

            with self.subTest(error=error), bench(corrupt) as (robot, wire):
                robot.connect().result(2)
                robot.enable(True)
                with self.assertRaises(DeviceError):
                    robot.start("wg_close" if grip else "wg_wrist", CONFIRM if grip else WRIST).result(2)
                self.assertFalse(robot.status()["enabled"])
                self.assertEqual(robot.status()["state"], "fault")
                self.assertEqual(sum(s.startswith("PREP ") for s in wire.sent), 1)
                self.assertEqual(sum(s.startswith("GO ") for s in wire.sent), 1)
                self.assertEqual(wire.sent.count("STOP"), 0 if error in ("fault", "no_target") else 1)


if __name__ == "__main__":
    unittest.main()
