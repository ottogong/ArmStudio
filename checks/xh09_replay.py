"""Optional offline audit against D2V15's C++ pipe simulator and existing line.jsonl.

No serial port lookup or open. Supply the specific desktop simulator executable
compiled from firmware_tests/usb.cpp. A firmware image is not an executable.
"""
from argparse import ArgumentParser
from collections import Counter
from itertools import product
import json
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.hardware import xh09
from studio.hardware.xh09_presets import prepare_preset
from studio.hardware.xh09_protocol import check_motion, trajectory


class Simulation:
    """Replace both serial.Serial and cancel.wait with virtual-time pipes."""

    def __init__(self, simulator):
        self.process = subprocess.Popen([str(simulator.resolve())], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.cancelled = False

    def write(self, packet):
        n = self.process.stdin.write(packet)
        self.process.stdin.flush()
        return n

    def read_until(self, _terminator, size):
        return self.process.stdout.readline(size)

    def wait(self, seconds):
        assert seconds == .05
        self.write(b"FAST\n")

    def is_set(self):
        return self.cancelled

    def close(self):
        self.process.stdin.close()
        assert self.process.wait(timeout=4) == 0
        self.process.stdout.close()


def simulate(simulator, full):
    totals = Counter()
    dev = xh09.XH09Driver("virtual")
    clock = dev._link = Simulation(simulator)

    def run(action, **fields):
        p = dict(fields, confirmed=True)
        phases = set()
        result = dev.execute(action, p, clock, lambda d: phases.add(d["phase"]))
        assert result["phase"] == result["reason"] == "DONE"
        assert {"SETTLE", "HOLD"} <= phases
        assert result["enabled"] == (3 if result["holding"] else 0)
        totals[action] += 1

    def hold():
        assert dev.hold(clock)["remaining_ms"] == 30000
        for _ in range(20):
            clock.wait(.05)
            assert dev.status()["holding"]
        assert dev.status()["remaining_ms"] == 29000

    try:
        assert dev.status()["phase"] == "IDLE"
        for action, fields in dev.presets().items():
            for values in product(*fields.values()):
                p = dict(zip(fields, values))
                held = p.get("both", action in ("test_line", "test_leg", "test_elbow"))
                if action == "test_leg" and p["direction"] == "B":
                    continue  # Exercise both directions around one A -> B sequence below.
                if action == "test_line" and not full and p["angle"] not in (0, 37, 90, 135, 180, 225, 270, 359):
                    continue
                if action == "test_circle" and p["radius"] == 100:
                    p["large_confirmed"] = True
                try:
                    dev.validate(action, dict(p, confirmed=True), held)
                except ValueError:
                    continue
                if held:
                    hold()
                if action == "test_circle" and p["radius"] == 100 and p["mounted"]:
                    run(action, radius=8, mounted=True, curve="quintic")
                run(action, **p)
                if held:
                    assert dev.release()["enabled"] == 0
                if action == "test_leg":
                    hold()
                    run(action, **dict(p, direction="B"))
                    dev.release()
        assert totals == dict(test_joint=110, test_leg=12, test_sweep=2, test_elbow=22,
                              test_line=720 if full else 16, test_circle=11), totals

        hold()
        for _ in range(580):
            clock.wait(.05)
            data = dev.status()
        assert data["reason"] == "EXPIRED" and data["enabled"] == 0
        assert not data["holding"]
        print("PASS C++ virtual UART / GPIO", dict(totals), "30 s lease")
    finally:
        dev.disconnect()

    for cancel in (True, False):
        clock = dev._link = Simulation(simulator)
        try:
            hold()

            def interrupt(d):
                if d["index"] >= 500:
                    if cancel:
                        clock.cancelled = True
                    else:
                        clock.write(b"STALL\n")

            try:
                dev.execute("test_line", dict(confirmed=True, angle=135, distance=35), clock, interrupt)
            except (InterruptedError, RuntimeError) as exc:
                assert isinstance(exc, InterruptedError) == cancel
            else:
                raise AssertionError("Interrupted motion reported success")
            status = dev.status()
            assert status["reason"] == ("STOP" if cancel else "TIMEOUT")
            assert 500 <= status["index"] < 620 and not status["holding"] and not status["enabled"]
            clock.cancelled = False
            try:
                dev.hold(clock)
            except RuntimeError:
                pass
            else:
                raise AssertionError("LEG CHECK ignored")
        finally:
            dev.disconnect()
    print("PASS C++ STOP / watchdog timeout / no return / LEG CHECK")


def replay(recording):
    n = samples = 0
    with recording.open(encoding="utf8") as file:
        for row in map(json.loads, file):
            assert row["firmware"] == xh09.FIRMWARE and row["mode"] == "line" and "error" not in row
            params = dict(confirmed=row["confirmed"], distance=row["distance_mm"], angle=row["angle_deg"])
            preset = prepare_preset("test_line", params, True)
            plan = trajectory("test_line", params)
            assert row["frames"] == plan["frames"] and row["frame_us"] == plan["frame_us"]
            check_motion(row["initial"], dict(index=0, remaining_ms=29000),
                         "test_line", preset, plan, row["ticket"])
            last_index = 0
            for d in row["samples"]:
                i = d["index"]
                assert last_index <= i <= plan["frames"]
                assert plan["positions"][i] == (d["j1"], d["j2"])
                assert plan["counts"][i] == (d["edges1"], d["edges2"])
                last_index = i
                samples += 1
            check_motion(row["last"], dict(index=last_index, remaining_ms=row["initial"]["remaining_ms"]),
                         "test_line", preset, plan, row["ticket"])
            assert row["last"]["phase"] == "DONE"
            n += 1
    assert n > 0 and samples > 0
    print("PASS historical D2V15 lines", n, "intermediate reports", samples)


def through_service(simulator):
    """Run a Python API command with the real worker, no Qt and no serial handle."""
    from studio.hardware.service import HardwareService
    from studio.hardware.api import Robot, RobotEndpoint
    from studio.hardware.contracts import DeviceError

    class SerialPipe(Simulation):
        def open(self):
            assert self.port == "virtual" and not (self.dtr or self.rts)

        def reset_input_buffer(self):
            pass

        def write(self, packet):
            if packet.startswith(b"K "):
                super().write(b"FAST\n")
            return super().write(packet)

    driver = xh09.XH09Driver("virtual")
    driver.hold_poll_s = .005  # each simulated K poll still represents 50 ms
    service = HardwareService(driver)
    with (patch.object(xh09, "ports", return_value=["virtual"]),
          patch.object(xh09.serial, "Serial", side_effect=lambda **kw: SerialPipe(simulator)) as opened):
        try:
            assert service.connect().result(4)["state"] == "connected"
            service.enable(True)
            ordinary = Robot(RobotEndpoint(service).request)
            try:
                ordinary.hold(confirmed=True)
            except DeviceError as exc:
                assert exc.code == "permission"
            else:
                raise AssertionError("ordinary F5 acquired control")
            grant = service.claim_script()
            confirmations = []

            def confirm(action, params):
                confirmations.append(action)
                return True

            robot = Robot(RobotEndpoint(service, grant, confirm).request)
            assert robot.hold(confirmed=True)["state"] == "holding"
            deadline = monotonic() + 4
            while service.status()["telemetry"]["remaining_ms"] > 28900:
                assert monotonic() < deadline
                sleep(.02)
            robot.test_line(90, 35, confirmed=True)
            result = robot.wait()
            assert result["telemetry"]["phase"] == "DONE"
            assert result["commanded_deg"] == {"J1": 0., "J2": 90.}
            assert result["pulses"] == {"J1": 416, "J2": 446} and not result["measured_deg"]
            assert not result["aligned"]
            assert confirmations == ["hold", "test_line"]
            assert robot.release()["telemetry"]["enabled"] == 0
            service.end_script(grant)
            assert not service.owns(grant)
            assert opened.call_count == 1
        finally:
            service.close()
    assert service.status()["state"] == "disconnected"
    print("PASS Robot -> HardwareService -> D2V15 pipe, permission, heartbeat, pulse estimates")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--simulator", type=Path)
    parser.add_argument("--full", action="store_true", help="all 720 line presets instead of 16")
    parser.add_argument("--recording", type=Path)
    options = parser.parse_args()
    if not (options.simulator or options.recording):
        print("SKIP optional bench cross-check. Run checks/xh09.py for the self-contained tests.")
    with patch.object(xh09.serial, "Serial", side_effect=AssertionError("No serial access")):
        if options.recording:
            replay(options.recording)
        if options.simulator:
            simulate(options.simulator, options.full)
            through_service(options.simulator)
