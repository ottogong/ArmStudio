"""Observation and analysis only. No Qt, device control, playback writes or implicit alignment."""
from datetime import datetime, timezone
from math import degrees, isfinite, radians
from time import perf_counter

from ..board_feedback import MAX_AGE
from ..record_metadata import metadata
from ..encoder_pose import _signature
from .contracts import DeviceState
from . import d2f_model
from .d2f_history import BOARD_CLOCK, expand_d2f7


SOURCES = ("target", "simulation", "commanded", "measured")
ACTIVE = (DeviceState.CONNECTED, DeviceState.HOLDING, DeviceState.RUNNING)
D2F_DEVICES = (d2f_model.ID, d2f_model.ELBOW_ID)
MAX_SAMPLES = 20000
MAX_GAP = .25  # seconds, break a trace instead of estimating across a long gap


def _number(value, *, positive=False):
    if (type(value) not in (float, int) or not isfinite(value)
            or abs(value) > 1e15 or (positive and value < 0)):
        raise ValueError("采样值越界或不是有限数")
    return value


def _named(values):
    if (not isinstance(values, dict) or len(values) > 256
            or not all(isinstance(n, str) and 0 < len(n) <= 256 for n in values)):
        raise ValueError("采样需要具名关节")
    return {name: _number(value) for name, value in values.items()}


def normalize(row):
    """Copy a service or observer record and drop any stale or ambiguous values."""
    frame = dict(row)
    frame["event"] = "sample"
    _number(frame["host_s"], positive=True)
    for key in ("received_host_s", "sim_s", "board_ms", "age_s", "sample_time_s"):
        if frame.get(key) is not None:
            _number(frame[key], positive=True)
    for name in ("device_id", "connection_id", "timestamp", "action", "model_sha256",
                 "measurement_source", "board_id", "state"):
        value = frame.get(name) or ""
        if not isinstance(value, str) or len(value) > 1024:
            raise ValueError(f"样本 {name} 需要文本")
        frame[name] = value
    for field in ("target_si", "simulation_si", "target_deg", "simulation_deg",
                  "commanded_deg", "measured_deg", "target_mm", "simulation_mm",
                  "commanded_mm", "measured_mm", "pulses"):
        frame[field] = _named(frame.get(field, {}))
    if any(type(count) is not int or count < 0 for count in frame["pulses"].values()):
        raise ValueError("脉冲累计量需要非负整数")
    declared = frame.get("axis_units", {})
    if (not isinstance(declared, dict) or len(declared) > 256
            or not all(isinstance(n, str) and 0 < len(n) <= 256 and unit in ("deg", "mm")
                       for n, unit in declared.items())):
        raise ValueError("无效轴单位")
    for unit in ("deg", "mm"):
        for source in ("commanded", "measured"):
            for n in frame[source+"_"+unit]:
                if declared.get(n, unit) != unit and not (source == "measured" and frame["board_id"]):
                    raise ValueError("反馈与声明的轴单位不符")
    if not isinstance(frame.get("planar_axes", []), (list, tuple)) or len(frame.get("planar_axes", [])) not in (0, 2):
        raise ValueError("平面投影需要两个具名轴")
    for key in ("device_axes", "measured_axes", "planar_axes"):
        axes = frame.get(key, [])
        if (not isinstance(axes, (list, tuple)) or len(axes) > 256
                or not all(isinstance(n, str) and 0 < len(n) <= 256 for n in axes)):
            raise ValueError(f"{key} 需要轴名列表")
    telemetry = frame.get("telemetry") or {}
    if not isinstance(telemetry, dict):
        raise ValueError("回执需要具名字段")
    if telemetry.get("firmware") == "D2F7" and "samples" in telemetry:
        # A live observer records one host snapshot. The full batch belongs
        # to the service history and must not be replayed again for each poll.
        telemetry = {k: v for k, v in telemetry.items() if k != "samples"}
    frame["telemetry"] = telemetry
    active = (frame["state"] in ACTIVE and bool(frame["connection_id"]) and
              telemetry.get("reason") in (None, "IDLE", "RUN", "DONE"))
    if not active:
        frame["commanded_deg"] = {}
        frame["commanded_mm"] = {}
        frame["pulses"] = {}
    # A second, explicitly shared sensor may still be fresh when the motion board is offline.
    board = bool(frame["board_id"])
    frame.pop("sensor_deg", None)
    if frame["device_id"] in D2F_DEVICES and not board:
        # Recompute on import as well. An old snapshot or a JSONL-provided
        # measured_deg must never turn into a live joint observation.
        received = frame.get("received_host_s")
        fresh = received is None or 0 <= frame["host_s"] - received <= MAX_AGE
        elbow = frame["device_id"] == d2f_model.ELBOW_ID
        action = d2f_model.ELBOW_ACTION if elbow else d2f_model.ACTION
        verified = (frame["state"] in ACTIVE and bool(frame["connection_id"]) and fresh
                    and frame.get("is_mock") is False
                    and (not elbow or telemetry.get("firmware") in d2f_model.ELBOW_FIRMWARES))
        frame.update(d2f_model.observation(action if frame["action"] == action else "",
                                           frame.get("params"), telemetry if verified else {}))
        frame["commanded_mm"] = frame["measured_mm"] = {}
        frame["measured_axes"] = ["J2" if elbow else "J1"]
    elif board:
        frame["measured_mm"] = {}
        if (frame.get("board_status") not in ("fresh", "partial") or
                frame.get("board_ms") is None or frame.get("age_s") is None or frame["age_s"] > MAX_AGE):
            frame["measured_deg"] = {}
    elif not active or frame.get("is_mock") is not True:
        frame["measured_mm"] = {}
        frame["measured_deg"] = {}
    if frame.get("is_mock") is True and not board:
        frame["measurement_source"] = "mock"
    # Only same-frame simulated pairs are aligned. Never infer alignment from matching names.
    frame["aligned"] = bool(active and not board and frame.get("aligned") is True
                            and frame.get("is_mock") is True)
    for unit in ("deg", "mm"):
        frame["error_"+unit] = {}
        if frame["aligned"]:
            command, observed = frame["commanded_"+unit], frame["measured_"+unit]
            frame["error_"+unit] = {n: observed[n] - command[n] for n in command.keys() & observed.keys()}
    return frame


def units(frame):
    result = {n: "deg" for s in SOURCES for n in frame[s+"_deg"]}
    result.update({n: "deg" for n in frame.get("sensor_deg", {})})
    result.update({n: "mm" for s in SOURCES for n in frame[s+"_mm"]})
    result.update(frame.get("axis_units", {}))
    return result


def positions(frame, source):
    return frame[source+"_deg"] | frame[source+"_mm"]


class Observer:
    """One host observation of independent clocks. Never requests data from the transport."""

    def __init__(self, service, session):
        self.service, self.session = service, session
        self.engine = session.engine
        self.signature = _signature(self.engine)

    def snapshot(self, *, first=False):
        status = self.service.status()
        state = self.engine.state()
        board = self.session.board_encoders()
        caps = self.service.capabilities()
        frame = dict(status, event="sample", received_host_s=status.get("host_s"),
                     host_s=perf_counter(), timestamp=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                     model_sha256=self.signature, sim_s=state["time"],
                     reset=self.session.reset_generation, device_axes=caps["joints"])
        if first:
            frame["metadata"] = metadata(
                "feedback", project=self.session.project, clock="host_monotonic_s",
                device={k: caps[k] for k in ("id", "name", "kind", "is_mock")},
                units=dict(hinge="deg", slide="mm", host_s="s", sim_s="s", board_ms="ms", sample_time_s="s"))
        for source, key in (("simulation", "value"), ("target", "target")):
            values = {n: j[key] for n, j in state["joints"].items() if j[key] is not None}
            frame[source+"_si"] = values
            frame[source+"_deg"] = {n: degrees(q) for n, q in values.items()
                                    if state["joints"][n]["kind"] == "hinge"}
            frame[source+"_mm"] = {n: q * 1000 for n, q in values.items()
                                   if state["joints"][n]["kind"] == "slide"}
        if board.get("connection_id") and not (
                (status["is_mock"] or status["device_id"] in D2F_DEVICES) and status["state"] in ACTIVE):
            info = board.get("calibration_info") or {}
            valid = board["calibration"] == "selected" and info.get("model_sha256") == self.signature
            measured = {n: degrees(item["joint_rad"]) for n, item in board["axes"].items()
                        if valid and item["joint_valid"] and item["valid"]}
            frame.update(board_ms=board["board_ms"], board_id=board["connection_id"],
                         board_segment=board["segment"], board_status=board["status"],
                         board_revision=board["revision"], age_s=board["age_s"], measured_deg=measured,
                         measured_axes=list(board["axes"]), measurement_source=board["source"], aligned=False)
        return normalize(frame)


class Projection:
    """Evaluate named poses on the open model. Unobserved joints use a frozen reference."""

    def __init__(self, engine):
        self.engine = engine
        self.signature = _signature(engine)
        self.reference = {n: float(engine.data.qpos[j.q]) for n, j in engine._joints.items()
                          if n not in engine._coupling}

    def pose(self, frame, source):
        if frame["model_sha256"] and frame["model_sha256"] != self.signature:
            return {}
        joints = self.engine._joints
        if source in ("target", "simulation") and frame[source+"_si"]:
            values = frame[source+"_si"]
            if not values.keys() <= joints.keys():
                return {}
        else:
            angles, offsets = frame[source+"_deg"], frame[source+"_mm"]
            required = (frame.get("measured_axes") if source == "measured" else None) or (
                frame.get("device_axes") if source in ("commanded", "measured") else None)
            if (not (angles or offsets) or (required and not set(required) <= angles.keys() | offsets.keys())
                    or any(n not in joints or joints[n].kind != "slide" for n in offsets)
                    or any(n not in joints or joints[n].kind != "hinge" for n in angles)):
                return {}
            values = {n: radians(v) for n, v in angles.items()}
            values.update({n: v / 1000 for n, v in offsets.items()})
        if source in ("commanded", "measured") and any(
                n in self.engine._coupling or not joints[n].minimum-1e-8 <= v <= joints[n].maximum+1e-8
                for n, v in values.items()):
            return {}
        # A recorded simulation pose supplies the wrist / gripper context if available.
        context = {n: v for n, v in frame["simulation_si"].items() if n in self.reference}
        if source == "measured" and frame["device_id"] in D2F_DEVICES and not frame["board_id"]:
            # The inactive axis belongs to the confirmed fixture pose. It is
            # used only for projection, never reported as a measured angle.
            fixed, angle = ("J1", 0.) if frame["device_id"] == d2f_model.ELBOW_ID else ("J2", 90.)
            if (frame["commanded_deg"].get(fixed) != angle or fixed not in joints
                    or joints[fixed].kind != "hinge" or fixed in self.engine._coupling
                    or not joints[fixed].minimum <= radians(angle) <= joints[fixed].maximum):
                return {}
            context[fixed] = radians(angle)
        return {**self.reference, **context, **values}

    def xy(self, frame, source):
        axes = frame.get("planar_axes")
        if axes and source in ("commanded", "measured"):
            readings = frame[source+"_mm"]
            if all(n in readings for n in axes):
                return tuple(readings[n] for n in axes)
            return None
        values = self.pose(frame, source)
        if values:
            x, y, _ = self.engine.forward(values)["pos"]
            return x * 1000, y * 1000


def _clock(frame, source):
    if source in ("target", "simulation"):
        return frame.get("sim_s")
    if source == "measured" and frame["board_id"]:
        return None if frame.get("board_ms") is None else frame["board_ms"] / 1000
    if frame.get("sample_time_s") is not None:
        return frame["sample_time_s"]
    return frame.get("received_host_s") if frame.get("received_host_s") is not None else frame["host_s"]


def _segment(frame):
    return (frame["device_id"], frame["connection_id"], frame.get("motion_id"), frame["action"],
            frame["telemetry"].get("ticket"),
            frame["board_id"], frame.get("board_segment"), frame.get("board_revision"),
            frame["model_sha256"], frame.get("reset"),
            BOARD_CLOCK if frame.get("clock") == BOARD_CLOCK else frame["measurement_source"])


class Trace:
    """A review cursor visits real samples only. Never interpolate poses or bridge a reset."""

    def __init__(self, records):
        self.frames = []
        self.times = []
        self.breaks = set()
        names = set()
        self.axis_units = {}
        self.has_sensors = False
        for row in records:
            if row.get("event") not in ("sample", "fault", "disconnected"):
                continue
            if len(self.frames) >= MAX_SAMPLES:
                raise ValueError(f"对照最多读取 {MAX_SAMPLES} 帧，请分段查看")
            frame = normalize(row)
            if self.frames:
                previous = self.frames[-1]
                elapsed = frame["host_s"] - previous["host_s"]
                if (frame.get("clock") == previous.get("clock") == BOARD_CLOCK and
                        frame["connection_id"] == previous["connection_id"]):
                    elapsed = frame["sample_time_s"] - previous["sample_time_s"]
                if (not 0 <= elapsed <= MAX_GAP or _segment(frame) != _segment(previous)
                        or frame.get("axis_units") != previous.get("axis_units")
                        or any(frame.get(k) is not None and previous.get(k) is not None
                               and frame[k] < previous[k] for k in ("sim_s", "board_ms", "received_host_s"))):
                    self.breaks.add(len(self.frames))
                self.times.append(self.times[-1] + max(0., elapsed))
            else:
                self.times.append(0.)
            self.frames.append(frame)
            self.has_sensors |= bool(frame.get("sensor_deg"))
            self.axis_units.update(units(frame))
            names.update(self.axis_units)
            names.update(frame["pulses"])
        if not self.frames:
            raise ValueError("没有可回放的设备或对照样本")
        self.joints = sorted(names)

    def values(self, source, axis, metric, unit=None):
        unit = unit or self.axis_units.get(axis, "deg")
        if metric == "sensor":
            return [f.get("sensor_deg", {}).get(axis) for f in self.frames]
        if metric == "pulses":
            return [f["pulses"].get(axis) for f in self.frames]
        if metric == "error":
            return [f["error_"+unit].get(axis) for f in self.frames]
        angles = [f[source+"_"+unit].get(axis) for f in self.frames]
        if metric == "angle":
            return angles
        if metric not in ("velocity", "acceleration"):
            raise ValueError("未知曲线")
        output = []
        old_t = old_q = old_v = old_mid = None
        for i, (frame, q) in enumerate(zip(self.frames, angles)):
            t = _clock(frame, source)
            if i in self.breaks or q is None or t is None:
                old_t = old_q = old_v = old_mid = None
            if t is not None and t == old_t and q == old_q:
                output.append(None)  # a stale/repeated sensor instant is not a new derivative sample
                continue
            v = a = mid = None
            if (q is not None and old_q is not None and t is not None and old_t is not None and 1e-7 < t-old_t
                    and (t-old_t <= MAX_GAP or frame.get("sample_time_s") is not None)):
                v = (q-old_q)/(t-old_t)
                mid = (t+old_t)*.5
                if old_v is not None:
                    a = (v-old_v)/(mid-old_mid)
            output.append(v if metric == "velocity" else a)
            old_t, old_q, old_v, old_mid = t, q, v, mid
        return output
