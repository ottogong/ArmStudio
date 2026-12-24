"""Single-owner, synchronous D2V15 adapter. No implicit port, motion or retry.

HardwareService schedules these calls on its worker. Idle status is read-only.
In a hold or a move, only K plus the current ticket refreshes the watchdog.
"""
import re
import time

import serial
from serial.tools import list_ports

from .bench_description import describe
from .xh09_geometry import STEPS_PER_TURN
from .xh09_presets import prepare_preset, presets, validate
from .xh09_protocol import FIRMWARE, PINS, check_motion, decode, trajectory


BAUD = 115200


def ports():
    return sorted(p.device for p in list_ports.comports() if (p.vid, p.pid) == (0x1A86, 0x7523))


def commanded(action, params, telemetry):
    """Open-loop command estimate, only for confirmed, fixed-pose presets."""
    d = telemetry
    if (params.get("confirmed") is not True or
            (d.get("phase") == "DONE" and d.get("reason") != "DONE") or
            (d.get("phase") != "DONE" and d.get("reason") != "RUN")):
        return {}
    if action in ("test_line", "test_circle"):
        if d.get("phase") not in ("SETTLE", "LINE" if action == "test_line" else "CIRCLE", "HOLD", "DONE"):
            return {}
        if not all(type(d.get(k)) is int for k in ("j1", "j2")):
            return {}
        return {"J1": d["j1"] * 360 / STEPS_PER_TURN, "J2": 90 + d["j2"] * 360 / STEPS_PER_TURN}
    if action not in ("test_leg", "test_sweep", "test_elbow"):
        return {}
    if (d.get("phase") not in ("SETTLE", "OUT", "PAUSE", "BACK", "HOLD", "DONE")
            or not all(type(d.get(k)) is int for k in ("out", "back"))
            or not 0 <= d["back"] <= d["out"]):
        return {}
    delta = (d["out"] - d["back"]) * 360 / STEPS_PER_TURN
    if action == "test_elbow":
        return {"J1": 0.0, "J2": 90 - delta}
    if action == "test_leg":
        if params.get("direction") not in ("A", "B") or d["back"]:
            return {}
        if params["direction"] == "B":
            delta = 90 - delta
    return {"J1": delta, "J2": 90.0}


def _check_cancel(cancel):
    if cancel.is_set():
        raise InterruptedError("本次操作已中止，不自动回程。请核对实际位置。")


class XH09Driver:
    idle_poll_s = .6
    hold_poll_s = .05
    validate = staticmethod(validate)
    presets = staticmethod(presets)

    def __init__(self, port, log=lambda direction, text: None):
        self.port = port
        self.log = log
        self._link = None
        self._reset()

    def _reset(self):
        self._held = False
        self._ticket = None
        self._remaining_ms = 0
        self._fresh_used = False
        self.invalidate_trial()

    def invalidate_trial(self):
        """Clear evidence for the mounted large-circle precondition."""
        self._mounted_trial = False

    def capabilities(self):
        return describe(dict(id="xh09", name="XH09", kind="ESP32-S3", firmware=FIRMWARE,
                    transport="USB UART", baud=BAUD, joints=["J1", "J2"],
                    actions=["hold", "release", "stop", *presets()], is_mock=False), presets())

    @staticmethod
    def observation(action, params, data):
        return dict(commanded_deg=commanded(action, params, data),
                    pulses={"J1": data["edges1"], "J2": data["edges2"]})

    def connect(self):
        if self._link is not None:
            return self.status()
        if self.port not in ports():
            raise RuntimeError("未找到所选 XH09 的 CH340 串口。")
        self._reset()
        link = self._link = serial.Serial(port=None, baudrate=BAUD, timeout=.13, write_timeout=.08)
        try:
            link.dtr = link.rts = False
            link.port = self.port
            link.open()
            time.sleep(.45)
            link.reset_input_buffer()
            return self.status()
        except Exception:
            self.disconnect()
            raise

    def disconnect(self):
        try:
            if self._held:
                self.release()
        finally:
            link, self._link = self._link, None
            self._reset()
            if link is not None:
                link.close()

    def _request(self, text):
        if self._link is None:
            raise RuntimeError("串口尚未连接。")
        packet = (text + "\n").encode("ascii")
        if self._link.write(packet) != len(packet):
            raise RuntimeError("USB 写入不完整。")
        self.log("tx", text)
        line = self._link.read_until(b"\n", size=160)
        self.log("rx", line.rstrip(b"\r\n").decode("ascii", errors="replace"))
        if not line.endswith(b"\n"):
            raise TimeoutError("USB 未收到完整回执，请确认 12 V 已切断再检查连接。")
        return line.removesuffix(b"\n").removesuffix(b"\r").decode("ascii")

    def _released(self, message):
        data = decode(self._request(message))
        if (data["phase"] not in ("IDLE", "DONE") or data["reason"] == "RUN"
                or data["holding"] or data["remaining_ms"] or data["enabled"]
                or self._request("PINS") != PINS):
            raise RuntimeError("未确认两轴释放或输出电平异常，保持 12 V 断开。")
        return data

    def status(self):
        if not self._held:
            data = self._released("?")
            if self._ticket is not None and self._ticket != data["ticket"]:
                self.invalidate_trial()
                raise RuntimeError("动作编号改变，可能发生复位，请重新核实位置。")
            self._ticket = data["ticket"]
            return data
        try:
            data = decode(self._request("K " + self._ticket))
            if data["ticket"] != self._ticket or data["phase"] not in ("IDLE", "DONE"):
                raise RuntimeError("保持令牌或状态异常。")
            if data["reason"] == "EXPIRED" and not (data["holding"] or data["enabled"] or data["remaining_ms"]):
                self._held = False
                self.invalidate_trial()
            elif (not data["holding"] or data["enabled"] != 3 or data["reason"] != data["phase"]
                  or data["remaining_ms"] > self._remaining_ms):
                raise RuntimeError("双轴保持中断，板端返回 " + data["reason"])
            self._remaining_ms = data["remaining_ms"]
            return data
        except Exception:
            self.stop()
            raise

    def stop(self):
        self._held = False
        self.invalidate_trial()
        try:
            data = self._released("STOP")
            self._ticket = data["ticket"]
            return data
        except Exception as error:
            raise RuntimeError("未确认驱动已释放，请立即切断 12 V 并核对机械位置。") from error

    def release(self):
        return self.stop()

    def _direction(self):
        result = re.fullmatch(r"LEG (A|B|CHECK)", self._request("LEG?"))
        if not result or result[1] == "CHECK":
            raise RuntimeError("板端要求核实实际位置，未启动。")
        return result[1]

    def _prepare(self, command, cancel):
        _check_cancel(cancel)
        reply = self._request("PREP " + command)
        ready = re.fullmatch(r"READY ([a-f0-9]{7}[13579bdf]) " + re.escape(command), reply)
        if not ready:
            raise RuntimeError("单次令牌或预设回读不符，未发出 GO。")
        _check_cancel(cancel)
        return ready[1]

    def hold(self, cancel):
        if self._held:
            raise ValueError("双轴已保持，不能续期。")
        _check_cancel(cancel)
        self.status()
        self._direction()
        self.invalidate_trial()
        try:
            ticket = self._prepare("LOCK", cancel)
            data = decode(self._request("GO " + ticket))
            if (data["ticket"] != ticket or not data["holding"] or data["enabled"] != 3
                    or data["phase"] != "IDLE" or data["reason"] != "IDLE"
                    or not 0 < data["remaining_ms"] <= 30000
                    or any(data[k] for k in ("edges1", "edges2", "out", "back", "index", "total", "j1", "j2"))):
                raise RuntimeError("双轴保持回执异常。")
            _check_cancel(cancel)
            self._ticket, self._held, self._fresh_used = ticket, True, False
            self._remaining_ms = data["remaining_ms"]
            return data
        except Exception:
            self.stop()
            raise

    def check_snapshot(self, action, params, data):
        preset = prepare_preset(action, params, data["holding"])
        if action == "test_circle" and params["radius"] == 100 and params["mounted"] and not self._mounted_trial:
            raise ValueError("请先在本次连接和同一装配下完成 8 mm 五次小圆，并确认稳定回位。")
        if data["holding"] != bool(preset.required_ms) or data["remaining_ms"] < preset.required_ms:
            raise ValueError(f"保持状态变化或剩余不足 {preset.required_ms/1000:g} 秒。")
        if self._fresh_used and data["holding"]:
            raise ValueError("上一程已使用这次保持。请先释放。")
        if preset.fresh_hold and (data["phase"] != "IDLE" or data["remaining_ms"] > 29000
                                  or data["edges1"] or data["edges2"]):
            raise ValueError("每程需重新双轴保持并等待 1 秒。")

    def execute(self, action, params, cancel, progress):
        preset = prepare_preset(action, params, self._held)
        _check_cancel(cancel)
        if action == "test_circle" and params["radius"] == 100 and params["mounted"] and not self._mounted_trial:
            raise ValueError("请先在本次连接和同一装配下完成 8 mm 五次小圆，并确认稳定回位。")
        plan = trajectory(action, params)
        data = self.status()
        self.check_snapshot(action, params, data)
        self.invalidate_trial()
        if self._direction() != preset.leg_direction:
            raise ValueError("J1 板端分程方向与本次预设不符。")
        try:
            ticket = self._prepare(preset.command, cancel)
            start = time.monotonic()
            packet = "GO " + ticket
            previous = dict(index=0, out=0, back=0, remaining_ms=data["remaining_ms"])
            while True:
                _check_cancel(cancel)
                data = decode(self._request(packet))
                _check_cancel(cancel)
                if time.monotonic() - start > preset.timeout_s:
                    raise TimeoutError("本轮超时，请核对实际位置。")
                check_motion(data, previous, action, preset, plan, ticket)
                if data["phase"] == "DONE":
                    self._ticket = ticket
                    self._remaining_ms = data["remaining_ms"]
                    final = self.status()
                    if any(data[k] != final[k] for k in data if k != "remaining_ms"):
                        raise RuntimeError("结束回执不一致。")
                    if preset.fresh_hold:
                        expected = "B" if action == "test_leg" and params["direction"] == "A" else "A"
                        if self._direction() != expected:
                            raise RuntimeError("未确认分程方向，请核对实际位置。")
                    _check_cancel(cancel)
                    self._fresh_used = preset.fresh_hold
                    if (action == "test_circle" and params["mounted"]
                            and params["radius"] == 8 and params["curve"] == "quintic"):
                        self._mounted_trial = True
                    return final
                previous = data
                progress(data.copy())
                cancel.wait(self.hold_poll_s)
                packet = "K " + ticket
        except Exception:
            self.stop()
            raise
