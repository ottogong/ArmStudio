"""Portable XH09 feedback adapter checks with a synthetic serial transport."""
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.hardware import d2f, service
from studio.hardware.contracts import DeviceError

ACTION = "test_j1_feedback"
CONFIRM = {"confirmed": True}
IDLE = ("XH09 D2F2 IDLE IDLE NONE 00000000 0 1 0 {seq} 0 2048 8192 0 0 0 "
        "0 0 0 32767 32767 3 1 32767 32767 0 0")


class Wire:
    """Fake UART and virtual time. Neither the service thread nor Qt owns a real port."""

    def __init__(self, reply):
        self.reply = reply
        self.sent = []
        self.now = 1.
        self.opened = self.closed = False

    def open(self):
        assert self.port == "virtual" and self.rts is self.dtr is False and not self.opened
        self.opened = True

    def close(self):
        self.closed = True

    def reset_input_buffer(self):
        assert self.opened and not self.sent

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def write(self, packet):
        assert self.opened and not self.closed and packet.endswith(b"\n") and b"\r" not in packet
        self.sent.append(packet[:-1].decode("ascii"))
        return len(packet)

    def read_until(self, terminator, size):
        assert terminator == b"\n"
        self.now += .001
        data = self.reply(self.sent[-1], self.now)
        if isinstance(data, bytes):
            return data
        return (data + "\r\n").encode("ascii")[:size]


@contextmanager
def bench(reply, direct=False, *, elbow=False):
    wire = Wire(reply)

    class Cancel(Event):
        def wait(self, timeout):
            wire.sleep(timeout)
            return self.is_set()

    with (patch.object(d2f, "ports", return_value=["virtual"]),
          patch.object(d2f.serial, "Serial", return_value=wire) as opened,
          patch.object(service, "Event", Cancel), patch.object(d2f, "time", wire)):
        driver = d2f.D2FDriver("virtual", elbow=elbow)
        # Disable unsolicited idle reads between explicit worker requests.
        driver.idle_poll_s = 60
        robot = driver if direct else service.HardwareService(driver)
        try:
            yield robot, wire
        finally:
            if direct:
                robot.disconnect()
            else:
                robot.close()
            assert wire.closed and opened.call_count == 1
            assert opened.call_args.kwargs["baudrate"] == 115200


class Scripted(unittest.TestCase):
    def test_read_only_handshake(self):
        for version in ("D2F2", "D2F3"):
            idle = IDLE.replace("D2F2", version) + (" 4" if version == "D2F3" else "")
            def reply(cmd, t, template=idle):
                return template.format(seq=int(t*100))

            with self.subTest(version=version), bench(reply) as (robot, wire):
                state = robot.connect().result(2)
                self.assertFalse(state["enabled"] or state["active_drives"])
                sample = state["telemetry"]
                self.assertEqual(sample["firmware"], version)
                self.assertEqual(sample["j1"], 2048 * 360 / 16384)
                self.assertEqual(sample["j2"], 8192 * 360 / 16384)
                self.assertEqual(sample["retries"], 4 if version == "D2F3" else None)
                with self.assertRaises(DeviceError):
                    robot.start("hold", CONFIRM)
                robot.enable(True)
                with self.assertRaises((DeviceError, ValueError)):
                    robot.start(ACTION, dict(CONFIRM, angle=15))
            self.assertEqual(set(wire.sent), {"?"})

    def test_bad_firmware_and_frames_never_acquire_control(self):
        good = IDLE.format(seq=100)
        for line in (good.replace("D2F2", "D2V15"), good + " 0", good.replace("D2F2", "D2F3"),
                     good.replace("2048", "16384"), good.replace(" 3 1 32767", " 3 0 32767"),
                     good.replace("IDLE IDLE", "FAULT SENSOR"), b"incomplete"):
            with self.subTest(line=line), bench(lambda *_, value=line: value) as (robot, wire):
                with self.assertRaises(DeviceError):
                    robot.connect().result(2)
                self.assertEqual(robot.status()["state"], "fault")
            self.assertEqual(set(wire.sent), {"?"})

    def test_bad_challenge_or_lost_go_never_retries(self):
        for challenge in ("READY 00000001 S15", "READY 00000000 LOCK", "READY 00000001 LOCK"):
            def reply(cmd, t, ready=challenge):
                if cmd == "?":
                    return IDLE.format(seq=int(t*100))
                if cmd == "PREP LOCK":
                    return ready
                return b""

            with self.subTest(challenge=challenge), bench(reply) as (robot, wire):
                robot.connect().result(2)
                robot.enable(True)
                with self.assertRaises(DeviceError):
                    robot.start("hold", CONFIRM).result(2)
                self.assertFalse(robot.status()["enabled"])
            self.assertEqual(wire.sent.count("PREP LOCK"), 1)
            self.assertEqual([s for s in wire.sent if s.startswith("GO ")],
                             ["GO 00000001"] if challenge == "READY 00000001 LOCK" else [])


if __name__ == "__main__":
    unittest.main()
