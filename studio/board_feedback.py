"""Read-only MT6701 serial observations. The producer owns the connection and its clock."""
import json
from math import degrees, isfinite, radians
from threading import Lock
from time import monotonic
from uuid import uuid4


AXES = ("J1", "J2")
COUNTS = 16384
MAX_AGE = .15  # Three periods of the example firmware, measured on the host clock.


def unique_fields(fields):
    data = {}
    for key, value in fields:
        if key in data:
            raise ValueError(f"字段重复：{key[:64]}")
        data[key] = value
    return data


def parse_mt6701(line):
    try:
        data = json.loads(line, object_pairs_hook=unique_fields)
    except (UnicodeError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("source") != "r2_mt6701":
        return None
    ms = data.get("ms")
    if type(ms) is not int or not 0 <= ms <= 0xffffffff:
        return None
    encoders = {}
    for axis in AXES:
        item = data.get(axis)
        item = item if isinstance(item, dict) else {}
        raw, angle = item.get("raw"), item.get("deg")
        saturated = item.get("saturated")
        fault = ""
        if not item:
            fault = f"本帧缺少 {axis} 读数"
        elif "saturated" in item and type(saturated) is not bool:
            fault = "饱和标记须为布尔值"
        elif "ms" in item and (type(item["ms"]) is not int or item["ms"] != ms):
            fault = "该轴 ms 与帧时刻不一致"
        saturated = saturated if type(saturated) is bool else None
        ok = (not fault and item.get("ok") is True and not saturated and type(angle) in (float, int)
              and 0 <= angle < 360 and type(raw) is int and 0 <= raw < COUNTS)
        status = item.get("i2c_status")
        # The supplied firmware uses -1 when requestFrom returns a short read.
        # Keep this diagnostic distinct from a missing or unrecognized status.
        encoders[axis+"_mt6701"] = dict(joint=axis, unit="rad", time=ms/1000,
                value=radians(angle) if ok else None, raw=raw if ok else None,
                i2c_status=status if type(status) is int and -1 <= status <= 255 else None,
                saturated=saturated)
        if fault:
            encoders[axis+"_mt6701"]["fault"] = fault
    return ms, encoders


def raw_reading(row, axis):
    if row is None:
        return None, "无观测"
    item = row["encoders"][axis+"_mt6701"]
    if item.get("conflict"):
        return None, "同一板时刻的该轴数据冲突"
    if item.get("fault"):
        return None, item["fault"]
    if item.get("saturated"):
        return None, "记录标记编码器饱和"
    raw, angle, status = item["raw"], item["value"], item["i2c_status"]
    if type(status) is not int:
        return None, "I²C 状态缺失或不合法"
    if status != 0 or type(raw) is not int or not 0 <= raw < COUNTS:
        return None, f"无效读数 · I²C {status}"
    if angle is None or not isfinite(angle) or abs(degrees(angle)-raw*360/COUNTS) > .00006:
        return None, "原码与固件角度字段不一致"
    return raw, ""


def merge_duplicate(previous, incoming):
    """Repeated board clocks cannot validate a changed value on either path."""
    for axis,item in incoming.items():
        if previous[axis] != item:
            previous[axis] = dict(item,conflict=True)


def empty_axis(reason):
    return dict(valid=False, raw=None, shaft_rad=None, joint_rad=None, joint_valid=False,
                i2c_status=None, saturated=None, reason=reason, joint_reason=reason)


def unbound():
    reason = "未共享串口。请在本工程的串口监视器连接并勾选共享；无头运行没有绑定的接收器。"
    return dict(status="unbound", reason=reason, connected=False, source=None, port=None, device_source=None,
                connection_id=None, segment=None, seq=None, board_ms=None, arrived_monotonic_s=None,
                age_s=None, max_age_s=MAX_AGE, previous_segment_end_ms=None, angle_unit="rad", raw_unit="count",
                calibration="unselected", calibration_reason="未选择角度标定", calibration_info=None,
                revision=0, axes={n:empty_axis(reason) for n in AXES})


class BoardFeed:
    """One explicitly opened stream; observing it never reads, writes or opens a serial port."""

    def __init__(self, port):
        self.port = port
        self.source = "software_loopback" if port == "loop://" else "serial_device"
        self.connection_id = uuid4().hex
        self.lock = Lock()
        self.connected = False
        self.reason = "等待串口连接"
        self.segment = 1
        self.seq = 0
        self.board_ms = self.arrived = self.row = self.previous_end = None
        self.pending = bytearray()
        self.dropping = False
        self.rx_count = self.bad_lines = self.duplicates = 0
        self.at_boundary = True
        self.recorder = None
        self.revision = 0
        self.set_calibration()

    def set_calibration(self, axes=None, limits=None, error="", *, model_sha256=None, assembly=None):
        with self.lock:
            self.calibrations = dict(axes or {})
            self.limits = dict(limits or {})
            self.cal_status = "rejected" if error else ("selected" if axes else "unselected")
            self.cal_reason = error or ("" if axes else "未选择角度标定")
            self.model_sha256 = model_sha256
            self.assembly = assembly
            self.revision += 1

    def open(self):
        with self.lock:
            self.connected, self.reason = True, ""

    def close(self, reason="串口已断开"):
        with self.lock:
            self.connected = False
            self.reason = reason

    def quality(self):
        with self.lock:
            return self.rx_count, self.seq, self.bad_lines, self.duplicates

    def attach(self, recorder):
        with self.lock:
            if not self.connected or self.recorder is not None:
                raise ValueError("连接已结束或正在录制")
            self.recorder = recorder
            recorder.at_boundary = self.at_boundary

    def detach(self, recorder):
        with self.lock:
            if self.recorder is recorder:
                self.recorder = None

    def receive(self, chunk, arrived):
        # Single producer. Only publish complete LF-delimited records; discard oversized lines.
        if not chunk:
            return
        with self.lock:
            if not self.connected:
                return
            if self.recorder:
                self.recorder.enqueue(chunk, arrived)
            self.at_boundary = chunk.endswith(b"\n")
            self.rx_count += len(chunk)
        parts = chunk.split(b"\n")
        for i, part in enumerate(parts):
            if not self.dropping:
                if len(self.pending)+len(part) <= 16384:
                    self.pending.extend(part)
                else:
                    self.pending.clear()
                    self.dropping = True
            if i == len(parts)-1:
                break
            decoded = None if self.dropping else parse_mt6701(self.pending)
            self.pending.clear()
            self.dropping = False
            if decoded is not None:
                self._publish(*decoded, arrived)
            else:
                with self.lock:
                    self.bad_lines += 1

    def _publish(self, ms, encoders, arrived):
        with self.lock:
            if not self.connected:
                return
            if ms == self.board_ms:
                self.duplicates += 1
                merge_duplicate(self.row["encoders"],encoders)
                return
            if self.board_ms is not None and ms < self.board_ms:
                self.previous_end = self.board_ms
                self.segment += 1
            self.board_ms, self.arrived = ms, arrived
            self.row = {"encoders": encoders}
            self.seq += 1

    def snapshot(self):
        with self.lock:
            age = None if self.arrived is None else max(0., monotonic()-self.arrived)
            if not self.connected:
                status, reason = "disconnected", self.reason
            elif self.row is None:
                status, reason = "waiting", "已连接，等待完整的 r2_mt6701 RX 帧"
            elif age > MAX_AGE:
                status, reason = "stale", "板帧陈旧，板时钟未更新或串口已断流"
            else:
                status, reason = "fresh", ""
            axes = {}
            for name in AXES:
                axis = empty_axis(reason)
                if self.row is not None:
                    item = self.row["encoders"][name+"_mt6701"]
                    axis["i2c_status"] = item["i2c_status"]
                    axis["saturated"] = item["saturated"]
                if status == "fresh":
                    raw, why = raw_reading(self.row, name)
                    axis.update(raw=raw, valid=raw is not None, reason=why, joint_reason=why)
                    if raw is not None:
                        axis["shaft_rad"] = radians(raw*360/COUNTS)
                        cal = self.calibrations.get(name)
                        q = cal.decode(raw,self.limits[name]) if cal else None
                        axis["joint_valid"] = q is not None
                        axis["joint_rad"] = radians(q) if q is not None else None
                        axis["joint_reason"] = ("" if q is not None else
                            ("单圈原码在模型限位内没有唯一解" if cal else self.cal_reason or "此轴缺少标定"))
                axes[name] = axis
            if status == "fresh" and not all(a["valid"] for a in axes.values()):
                status = "partial" if any(a["valid"] for a in axes.values()) else "invalid"
                reason = "请检查每个轴的有效性与 I²C 状态"
            calibration_info = (dict(model_sha256=self.model_sha256,assembly=self.assembly,
                                axes={n:dict(raw_ref=c.raw, joint_ref_deg=c.joint_deg, direction=c.direction)
                                      for n,c in self.calibrations.items()}) if self.calibrations else None)
            return dict(status=status, reason=reason, connected=self.connected, source=self.source, port=self.port,
                        device_source="r2_mt6701" if self.row else None, connection_id=self.connection_id,
                        segment=self.segment, seq=self.seq, board_ms=self.board_ms, arrived_monotonic_s=self.arrived,
                        age_s=age, max_age_s=MAX_AGE, previous_segment_end_ms=self.previous_end, angle_unit="rad",
                        raw_unit="count", calibration=self.cal_status, calibration_reason=self.cal_reason,
                        calibration_info=calibration_info, revision=self.revision, axes=axes)
