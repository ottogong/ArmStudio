"""XH09 J1 feedback experiment. Synchronous calls for HardwareService's sole worker."""
import re
import time

import serial

from .d2f_model import BUDGET_MS, MODES, capabilities, observation, presets, validate
from .d2f_protocol import check_motion, decode
from .xh09 import BAUD, ports


def _cancelled(cancel):
    if cancel.is_set():
        raise InterruptedError("已中止，不自动回程。请核对关节位置。")


class D2FDriver:
    idle_poll_s = .1
    hold_poll_s = .04
    capabilities = staticmethod(capabilities)
    presets = staticmethod(presets)
    validate = staticmethod(validate)
    observation = staticmethod(observation)

    def __init__(self, port, log=lambda direction, text: None):
        self.port, self.log = port, log
        self._link = self._last = None
        self._owned = False
        self._tickets = set()

    def connect(self):
        if self._link is not None:
            return self.status()
        if self.port not in ports():
            raise RuntimeError("未找到所选 XH09 的 CH340 串口。")
        self._tickets.clear()
        self._last = None
        link = self._link = serial.Serial(port=None, baudrate=BAUD, timeout=.13, write_timeout=.08)
        try:
            link.dtr = link.rts = False
            link.port = self.port
            link.open()
            time.sleep(.45)
            link.reset_input_buffer()
            s = self.status()
            self._tickets.add(s["ticket"])
            return s
        except Exception:
            self.disconnect()
            raise

    def disconnect(self):
        try:
            if self._owned:
                self.release()
        finally:
            link, self._link = self._link, None
            if link is not None:
                link.close()

    def _request(self, command):
        if self._link is None:
            raise RuntimeError("串口尚未连接。")
        packet = (command + "\n").encode("ascii")
        if self._link.write(packet) != len(packet):
            raise OSError("USB 写入不完整。")
        self.log("tx", command)
        line = self._link.read_until(b"\n", size=256)
        self.log("rx", line.rstrip(b"\r\n").decode("ascii", errors="replace"))
        if not line.endswith(b"\n"):
            raise TimeoutError("USB 未收到完整回执。")
        return line[:-1].removesuffix(b"\r").decode("ascii")

    def _abort(self, error):
        # STOP latches FAULT on this firmware. Never send it on discovery,
        # ordinary release, idle disconnect, or an already confirmed fault.
        if not self._owned:
            return
        self._owned = False
        try:
            s = decode(self._request("STOP"))
            if s["phase"] != "FAULT" or s["enabled"] or not s["pins_ok"]:
                raise RuntimeError("中止回执异常。")
        except Exception as exc:
            raise RuntimeError(f"{error} 未确认释放，请立即切断 12 V。") from exc
        raise RuntimeError(f"{error} 板端已释放并锁定 {s['reason']}，断开 12 V 后核对位置。") from error

    def _sample(self, command, ticket=None, *, observing_release=False):
        prev = self._last
        s = decode(self._request(command))
        if prev and s["firmware"] != prev["firmware"]:
            raise RuntimeError("串口固件在连接期间改变。")
        if s["phase"] == "FAULT":
            if s["pins_ok"] and not s["enabled"]:
                self._owned = False
            raise RuntimeError(f"板端故障 {s['reason']}，请断开 12 V 并核对机构与传感器。")
        if not s["pins_ok"]:
            raise RuntimeError("板端引脚状态异常，请断开 12 V。")
        if not self._owned and (s["enabled"] or s["phase"] not in ("IDLE", "DONE")):
            raise RuntimeError("板端已有其他运动或保持，禁止接管。")
        stale = not s["seq"] or s["age_ms"] >= 35
        if prev:
            if s["ticket"] != (ticket or prev["ticket"]):
                raise RuntimeError("回执令牌不匹配，可能发生复位。")
            if s["seq"] < prev["seq"] or (s["retries"] or 0) < (prev["retries"] or 0):
                raise RuntimeError("传感器序号或重读计数回退。")
            if s["group"] and prev["group"] and s["remaining_ms"] > prev["remaining_ms"]:
                raise RuntimeError("保持倒计时异常回升。")
            stale |= s["seq"] == prev["seq"] or s["errors"] != prev["errors"]
        if stale:
            if self._owned or observing_release:
                raise RuntimeError("角度采样错误、已过期或序号未递增。")
            s["ready"] = 0
        self._last, self._seen = s, time.monotonic()
        return s

    def _gap(self):
        # A manual action can follow a worker heartbeat on the same sample.
        if self._last:
            gap = self._seen + .025 - time.monotonic()
            if gap > 0:
                time.sleep(gap)

    def _poll_hold(self, release):
        prev = self._last
        command = "RELEASE " if release else "K "
        s = self._sample(command + prev["ticket"])
        if s["group"]:
            if release or s["phase"] != prev["phase"] or s["mode"] != prev["mode"] or s["steps"]:
                raise RuntimeError("保持期间出现意外动作或未能释放。")
            return s
        # The 120 s deadline may release the drives before an explicit
        # RELEASE. After a completed move the board observes another 700 ms.
        # Do not latch STOP if the post-release measurement then fails.
        if not s["enabled"]:
            self._owned = False
        until = time.monotonic() + 2
        mode = "NONE" if prev["mode"] == "LOCK" else prev["mode"]
        while True:
            if s["enabled"] or s["mode"] != mode or s["steps"]:
                raise RuntimeError("未确认双轴释放。")
            if mode == "NONE":
                return s
            if s["ready"]:
                if s["released"] is None or s["peak"] is None or s["final"] is None or s["sign"] != 1:
                    raise RuntimeError("缺少释放后回位读数或去回测量。")
                return s
            if time.monotonic() >= until:
                raise TimeoutError("释放后读数超时。")
            time.sleep(self.hold_poll_s)
            s = self._sample("?", observing_release=True)

    def _poll(self, release=False):
        self._gap()
        if not self._owned:
            return self._sample("?")
        try:
            s = self._poll_hold(release)
            self._owned = s["holding"]
            return s
        except Exception as error:
            self._abort(error)
            raise

    def status(self):
        return self._poll()

    def release(self):
        return self._poll(release=True)

    def stop(self):
        # In-flight cancellation is handled inside _run. Stopping a resting
        # group can end it normally, without latching a firmware fault.
        return self.release()

    @staticmethod
    def check_snapshot(action, params, data):
        if not data.get("holding") or data.get("phase") not in ("HELD", "DONE") or not data.get("ready"):
            raise ValueError("请先双轴保持并等待吸合稳定。")
        budget = BUDGET_MS[MODES[params["angle"]]]
        if data["remaining_ms"] < budget:
            raise ValueError(f"本档至少需剩余 {budget / 1000:g} 秒，请先结束保持。")

    def hold(self, cancel):
        _cancelled(cancel)
        if self._owned or not self.status()["ready"]:
            raise ValueError("双轴已保持或传感器尚未就绪。")
        return self._run("LOCK", cancel, None)

    def execute(self, action, params, cancel, progress):
        _cancelled(cancel)
        self.validate(action, params, self._owned)
        self.check_snapshot(action, params, self.status())
        return self._run(MODES[params["angle"]], cancel, progress)

    def _run(self, mode, cancel, progress):
        self._gap()
        _cancelled(cancel)
        try:
            prepared = time.monotonic()
            reply = self._request("PREP " + mode)
            ready = re.fullmatch(r"READY ([0-9a-f]{7}[13579bdf]) " + mode, reply)
            now = time.monotonic()
            if not ready or ready[1] in self._tickets or now - prepared >= .4 or now - self._seen >= .2:
                raise RuntimeError("准备令牌无效、重复或过期，未发送 GO。")
            if mode != "LOCK" and self._last["remaining_ms"] - (now - self._seen) * 1000 < BUDGET_MS[mode]:
                raise RuntimeError("保持剩余时间不足，未发送 GO。")
            ticket = ready[1]
            self._tickets.add(ticket)
            _cancelled(cancel)
            self._owned = True  # GO might succeed even if its reply is lost.
            limit = now + BUDGET_MS.get(mode, 12000) / 1000
            previous = None
            while True:
                s = self._sample(("GO " if previous is None else "K ") + ticket, ticket)
                _cancelled(cancel)
                if time.monotonic() >= limit:
                    raise TimeoutError("板端动作超过预设时限。")
                if s["mode"] != mode or not s["holding"]:
                    raise RuntimeError("动作回执或整组保持状态不匹配。")
                if mode == "LOCK":
                    if s["phase"] not in ("SETTLE", "HELD") or previous is None and s["phase"] != "SETTLE":
                        raise RuntimeError("双轴吸合阶段异常。")
                    if s["phase"] == "HELD" and s["ready"]:
                        return s
                else:
                    check_motion(s, previous)
                    if s["phase"] == "DONE" and s["ready"]:
                        return s
                    progress(s.copy())
                previous = s
                cancel.wait(self.hold_poll_s)
                _cancelled(cancel)
        except Exception as error:
            self._abort(error)
            raise
