"""XH09 J1/J2 feedback experiments. Synchronous calls for HardwareService's sole worker."""
import re
import time

import serial

from . import d2f_model as model
from .d2f_protocol import check_motion, decode
from .xh09 import BAUD, ports


def _cancelled(cancel):
    if cancel.is_set():
        raise InterruptedError("已中止，不自动回程。请核对关节位置。")


class D2FDriver:
    idle_poll_s = .1
    hold_poll_s = .04
    observation = staticmethod(model.observation)

    def __init__(self, port, log=lambda direction, text: None, *, elbow=False):
        self.port, self.log = port, log
        self._elbow, self._elbow_sign = elbow, 0
        self._modes = model.ELBOW_MODES if elbow else model.MODES
        self.capabilities = model.elbow_capabilities if elbow else model.capabilities
        self.presets = model.elbow_presets if elbow else model.presets
        self.validate = model.elbow_validate if elbow else model.validate
        self._link = self._last = None
        self._owned = False
        self._tickets = set()
        self._pending_samples = []
        self._sample_gap = False

    def connect(self):
        if self._link is not None:
            return self.status()
        if self.port not in ports():
            raise RuntimeError("未找到所选 XH09 的 CH340 串口。")
        self._tickets.clear()
        self._elbow_sign = 0
        self._last = None
        self._default_polls = self.idle_poll_s, self.hold_poll_s
        link = self._link = serial.Serial(port=None, baudrate=BAUD, timeout=.16, write_timeout=.08)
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
            self._elbow_sign = 0
            self._pending_samples = []
            self._sample_gap = False
            link, self._link = self._link, None
            if link is not None:
                self.idle_poll_s, self.hold_poll_s = self._default_polls
                link.close()

    def _request(self, command):
        if self._link is None:
            raise RuntimeError("串口尚未连接。")
        packet = (command + "\n").encode("ascii")
        if self._link.write(packet) != len(packet):
            raise OSError("USB 写入不完整。")
        self.log("tx", command)
        line = self._link.read_until(b"\n", size=1152)
        self.log("rx", line.rstrip(b"\r\n").decode("ascii", errors="replace"))
        if not line.endswith(b"\n"):
            raise TimeoutError("USB 未收到完整回执。")
        return line[:-1].removesuffix(b"\r").decode("ascii", errors="replace")

    def _abort(self, error):
        # STOP latches FAULT on this firmware. Never send it on discovery,
        # ordinary release, idle disconnect, or an already confirmed fault.
        if not self._owned:
            return
        self._owned = False
        try:
            s = decode(self._request("STOP"))
            if (s["firmware"] != self._last["firmware"]
                    or s["phase"] != "FAULT" or s["enabled"] or not s["pins_ok"]):
                raise RuntimeError("中止回执异常。")
        except Exception as exc:
            raise RuntimeError(f"{error} 未确认释放，请立即切断 12 V。") from exc
        raise RuntimeError(f"{error} 板端已释放并锁定 {s['reason']}，断开 12 V 后核对位置。") from error

    def _sample(self, command, ticket=None, *, observing_release=False):
        prev = self._last
        s = decode(self._request(command))
        if self._elbow and s["firmware"] not in model.ELBOW_FIRMWARES:
            raise RuntimeError("J2 往返仅支持 D2F4 至 D2F7 固件，当前为 " + s["firmware"] + "。")
        if prev and s["firmware"] != prev["firmware"]:
            raise RuntimeError("串口固件在连接期间改变。")
        if s["phase"] == "FAULT":
            if s["pins_ok"] and not s["enabled"]:
                self._owned = False
            detail = ""
            if s["mode"] in self._modes.values():
                axis = "J2" if self._elbow else "J1"
                detail = f"{axis} 净脉冲 {s['steps']}，不能据此认定已回位。"
            raise RuntimeError(f"板端故障 {s['reason']}，请断开 12 V 并核对机构与传感器。{detail}")
        if not s["pins_ok"]:
            raise RuntimeError("板端引脚状态异常，请断开 12 V。")
        if not self._owned and (s["enabled"] or s["phase"] not in ("IDLE", "DONE")):
            raise RuntimeError("板端已有其他运动或保持，禁止接管。")
        if prev:
            if s["ticket"] != (ticket or prev["ticket"]):
                raise RuntimeError("回执令牌不匹配，可能发生复位。")
            if s["group"] and prev["group"] and s["remaining_ms"] > prev["remaining_ms"]:
                raise RuntimeError("保持倒计时异常回升。")
        if s["firmware"] == "D2F7":
            if prev is None:
                self.idle_poll_s, self.hold_poll_s = .04, .025
            self._pending_samples.extend(s["samples"])
            self._sample_gap |= s["sample_gap"]
        else:
            stale = not s["seq"] or s["age_ms"] >= 35
            if prev:
                if s["seq"] < prev["seq"] or (s["retries"] or 0) < (prev["retries"] or 0):
                    raise RuntimeError("传感器序号或重读计数回退。")
                stale |= s["seq"] == prev["seq"] or s["errors"] != prev["errors"]
            if stale:
                if self._owned or observing_release:
                    raise RuntimeError("角度采样错误、已过期或序号未递增。")
                s["ready"] = 0
        self._last, self._seen = s, time.monotonic()
        return s

    def _publish(self, s):
        """Drain hidden preflight, engagement and release polls once per visible frame."""
        if s["firmware"] != "D2F7":
            return s
        result = dict(s, samples=self._pending_samples, sample_gap=self._sample_gap)
        self._pending_samples = []
        self._sample_gap = False
        return result

    def defer_capture(self, data):
        """Requeue only the batch from a poll superseded before publication."""
        if data.get("firmware") == "D2F7":
            self._pending_samples[:0] = data["samples"]
            self._sample_gap |= data["sample_gap"]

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
            if (release or s["phase"] != prev["phase"] or s["mode"] != prev["mode"]
                    or s["steps"] or s["sign"] != prev["sign"]):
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
            if s["enabled"] or s["mode"] != mode or s["steps"] or s["sign"] != prev["sign"]:
                raise RuntimeError("未确认双轴释放。")
            if mode == "NONE":
                return s
            if s["ready"]:
                if s["firmware"] != "D2F7" and (
                        s["released"] is None or s["peak"] is None or s["final"] is None or not s["sign"]):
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
        return self._publish(self._poll())

    def release(self):
        return self._publish(self._poll(release=True))

    def stop(self):
        # In-flight cancellation is handled inside _run. Stopping a resting
        # group can end it normally, without latching a firmware fault.
        return self.release()

    def check_snapshot(self, action, params, data):
        if not data.get("holding") or data.get("phase") not in ("HELD", "DONE") or not data.get("ready"):
            raise ValueError("请先双轴保持并等待吸合稳定。")
        mode = self._modes[params["angle"]]
        if mode == "E90" and data.get("firmware") not in model.SPAN_FIRMWARES:
            raise ValueError("J2 90° 跨度往返需要 D2F6 或 D2F7 固件，未发出指令。")
        if self._elbow and data["firmware"] != "D2F7" and mode != "E5" and not self._elbow_sign:
            raise ValueError("请在本次连接先完成一次 J2 5° 往返，确定传感器方向。")
        budget = model.budget_ms(mode, data["firmware"])
        if data["remaining_ms"] < budget:
            raise ValueError(f"本档至少需剩余 {budget / 1000:g} 秒，请先结束保持。")

    def hold(self, cancel):
        _cancelled(cancel)
        if self._owned or not self._poll()["ready"]:
            raise ValueError("双轴已保持或板端尚未就绪。")
        return self._run("LOCK", cancel, None)

    def execute(self, action, params, cancel, progress):
        _cancelled(cancel)
        self.validate(action, params, self._owned)
        self.check_snapshot(action, params, self._poll())
        return self._run(self._modes[params["angle"]], cancel, progress)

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
            budget = model.budget_ms(mode, self._last["firmware"])
            if mode != "LOCK" and self._last["remaining_ms"] - (now - self._seen) * 1000 < budget:
                raise RuntimeError("保持剩余时间不足，未发送 GO。")
            ticket = ready[1]
            self._tickets.add(ticket)
            _cancelled(cancel)
            self._owned = True  # GO might succeed even if its reply is lost.
            limit = now + budget / 1000
            previous = None
            while True:
                s = self._sample(("GO " if previous is None else "K ") + ticket, ticket)
                _cancelled(cancel)
                if time.monotonic() >= limit:
                    raise TimeoutError("板端动作超过预设时限。")
                if s["mode"] != mode or not s["holding"]:
                    raise RuntimeError("动作回执或整组保持状态不匹配。")
                if mode == "LOCK":
                    if (s["phase"] not in ("SETTLE", "HELD") or s["sign"]
                            or previous is None and s["phase"] != "SETTLE"):
                        raise RuntimeError("双轴吸合阶段异常。")
                    if s["phase"] == "HELD" and s["ready"]:
                        return self._publish(s)
                else:
                    check_motion(s, previous, self._elbow_sign)
                    if s["phase"] == "DONE" and s["ready"]:
                        if mode == "E5" and s["firmware"] != "D2F7":
                            self._elbow_sign = s["sign"]
                        return self._publish(s)
                    progress(self._publish(s.copy()))
                previous = s
                cancel.wait(self.hold_poll_s)
                _cancelled(cancel)
        except Exception as error:
            self._abort(error)
            raise
