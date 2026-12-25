"""Single-ticket open-loop motions on the HardwareService worker."""
import time

import serial

from . import u3_model as model
from .u3_protocol import check_motion, decode
from .xh09 import BAUD, ports


def _cancelled(cancel):
    if cancel.is_set():
        raise InterruptedError("已中止，未自动回位。")


class U3Driver:
    firmware = "U3V1"
    idle_poll_s = .25
    hold_poll_s = .04

    @classmethod
    def capabilities(cls):
        return model.capabilities(cls.firmware)

    @classmethod
    def presets(cls):
        return model.presets(cls.firmware)

    @classmethod
    def validate(cls, action, params, holding):
        return model.validate(action, params, holding, cls.firmware)

    @classmethod
    def observation(cls, action, params, data):
        return model.observation(action, params, data, cls.firmware)

    def __init__(self, port, log=lambda direction, text: None):
        self.port, self.log = port, log
        self._link = self._last = self._owned = None
        self._tickets = set()

    def connect(self):
        if self._link is not None:
            return self.status()
        if self.port not in ports():
            raise RuntimeError("未找到所选 XH09 的 CH340 串口。")
        self._tickets.clear()
        self._last = None
        link = self._link = serial.Serial(port=None, baudrate=BAUD, timeout=.125, write_timeout=.08)
        try:
            link.dtr = link.rts = False
            link.port = self.port
            link.open()
            time.sleep(1.4)
            link.reset_input_buffer()
            data = self.status()
            self._tickets.add(data["ticket"])
            return data
        except Exception:
            self.disconnect()
            raise

    def disconnect(self):
        try:
            if self._owned:
                self._abort(RuntimeError("动作中断开连接。"))
        finally:
            link, self._link = self._link, None
            if link is not None:
                link.close()

    def _request(self, command):
        if self._link is None:
            raise RuntimeError("串口尚未连接。")
        packet = (command + "\n").encode("ascii")
        if self._link.write(packet) != len(packet):
            raise OSError(f"{self.firmware} 串口写入不完整。")
        self.log("tx", command)
        raw = self._link.read_until(b"\n", size=150)
        line = raw.removesuffix(b"\n").removesuffix(b"\r").decode("ascii", errors="replace")
        self.log("rx", line)
        if not raw.endswith(b"\n"):
            raise TimeoutError(f"{self.firmware} 未收到完整回执。")
        if line.startswith("XH09 ") and not line.startswith(f"XH09 {self.firmware} "):
            self._owned = None
            raise RuntimeError(f"串口固件不匹配，请核对 {self.firmware} 设备。")
        return decode(line, self.firmware)

    def _sample(self, command):
        data = self._request(command)
        if data["phase"] == "FAULT":
            self._owned = None
            raise RuntimeError(f"{self.firmware} 故障 {data['reason']}，请断开 12 V 后核对机械臂与夹爪。")
        return data

    def status(self):
        data = self._sample("?")
        if data["phase"] not in ("IDLE", "DONE"):
            raise RuntimeError(f"{self.firmware} 已有动作或准备票号，不能接管。")
        if self._last is not None and self._last != data:
            raise RuntimeError(f"{self.firmware} 空闲状态发生变化，可能已复位，请断电核对位置。")
        self._last = data.copy()
        return data

    def hold(self, cancel):
        raise ValueError(f"{self.firmware} 不支持独立保持。")

    def release(self):
        # STOP latches a board fault. Idle release only verifies zero output.
        if self._owned:
            self._abort(InterruptedError("操作员请求停止。"))
        return self.status()

    def stop(self):
        return self.release()

    def _abort(self, error):
        # Only a single attempt, only for an action we may have started.
        owned, self._owned = self._owned, None
        try:
            reply = self._request("STOP")
            if reply["phase"] != "FAULT" or (reply["code"], reply["ticket"]) != owned:
                raise RuntimeError(f"{self.firmware} 中止回执不匹配。")
        except Exception as exc:
            raise RuntimeError(f"{error} 未确认停发，请立即切断 12 V。") from exc
        raise RuntimeError(f"{error} {self.firmware} 已锁定 {reply['reason']}，断开 12 V 后核对位置。") from error

    def execute(self, action, params, cancel, progress):
        self.validate(action, params, False)
        code = model.code_for(action, params, self.firmware)
        _cancelled(cancel)
        # Populate the feed cache before the handshake and heartbeat deadlines.
        model.expected_counts(code)
        self.status()
        _cancelled(cancel)
        prepared = time.monotonic()
        previous = self._sample("PREP " + code)
        ticket = previous["ticket"]
        if (previous["phase"] != "ARM" or previous["code"] != code
                or ticket in self._tickets or time.monotonic() - prepared >= .4):
            raise RuntimeError(f"{self.firmware} 准备票号异常、重复或过期，未发送 GO。")
        self._tickets.add(ticket)
        _cancelled(cancel)
        self._owned = (code, ticket)  # GO might succeed even if the reply is lost.
        try:
            deadline = time.monotonic() + 40
            command = "GO " + ticket
            while True:
                issued = time.monotonic()
                data = self._sample(command)
                # A matching DONE already confirms outputs are off, even if
                # an earlier observation is missing. STOP would latch a fault.
                if data["phase"] == "DONE" and (data["code"], data["ticket"]) == self._owned:
                    self._owned = None
                check_motion(previous, data)
                if data["phase"] == "DONE":
                    self._last = data.copy()
                    return data
                _cancelled(cancel)
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"{self.firmware} 动作超时。")
                progress(data.copy())
                previous = data
                cancel.wait(self.hold_poll_s)
                _cancelled(cancel)
                if time.monotonic() - issued >= .2:
                    raise TimeoutError(f"{self.firmware} 心跳超时，不重启运动。")
                command = "K " + ticket
        except Exception as error:
            if self._owned:
                self._abort(error)
            raise


class U3V2Driver(U3Driver):
    firmware = "U3V2"
