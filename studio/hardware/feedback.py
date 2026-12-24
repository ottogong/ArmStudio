"""Observation and analysis only. No Qt, device control, playback writes or implicit alignment."""
from datetime import datetime, timezone
from math import degrees, isfinite, radians
from time import perf_counter

from ..board_feedback import MAX_AGE
from ..encoder_pose import _signature
from .contracts import DeviceState


SOURCES = ("target", "simulation", "commanded", "measured")
ACTIVE = (DeviceState.CONNECTED, DeviceState.HOLDING, DeviceState.RUNNING)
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
    for key in ("received_host_s", "sim_s", "board_ms", "age_s"):
        if frame.get(key) is not None:
            _number(frame[key], positive=True)
    for name in ("device_id", "connection_id", "timestamp", "action", "model_sha256",
                 "measurement_source", "board_id", "state"):
        value = frame.get(name) or ""
        if not isinstance(value, str) or len(value) > 1024:
            raise ValueError(f"样本 {name} 需要文本")
        frame[name] = value
    for field in ("target_si", "simulation_si", "target_deg", "simulation_deg",
                  "commanded_deg", "measured_deg", "pulses"):
        frame[field] = _named(frame.get(field, {}))
    if any(type(count) is not int or count < 0 for count in frame["pulses"].values()):
        raise ValueError("脉冲累计量需要非负整数")
    for key in ("device_axes", "measured_axes"):
        axes = frame.get(key, [])
        if (not isinstance(axes, (list, tuple)) or len(axes) > 256
                or not all(isinstance(n, str) and 0 < len(n) <= 256 for n in axes)):
            raise ValueError(f"{key} 需要轴名列表")
    telemetry = frame.get("telemetry") or {}
    if not isinstance(telemetry, dict):
        raise ValueError("回执需要具名字段")
    frame["telemetry"] = telemetry
    active = (frame["state"] in ACTIVE and bool(frame["connection_id"]) and
              telemetry.get("reason") in (None, "IDLE", "RUN", "DONE"))
    if not active:
        frame["commanded_deg"] = {}
        frame["pulses"] = {}
    # A second, explicitly shared sensor may still be fresh when the motion board is offline.
    board = bool(frame["board_id"])
    if board:
        if (frame.get("board_status") not in ("fresh", "partial") or
                frame.get("board_ms") is None or frame.get("age_s") is None or frame["age_s"] > MAX_AGE):
            frame["measured_deg"] = {}
    elif not active or frame.get("is_mock") is not True:
        frame["measured_deg"] = {}
    if frame.get("is_mock") is True and not board:
        frame["measurement_source"] = "mock"
    # Only the mock driver currently supplies a verified, same-frame coordinate and clock pair.
    frame["aligned"] = bool(active and not board and frame.get("aligned") is True
                            and frame.get("is_mock") is True and frame["device_id"] == "mock")
    frame["error_deg"] = {}
    if frame["aligned"]:
        command, observed = frame["commanded_deg"], frame["measured_deg"]
        frame["error_deg"] = {name: observed[name] - command[name] for name in command.keys() & observed.keys()}
    return frame


class Observer:
    """One host observation of independent clocks. Never requests data from the transport."""

    def __init__(self, service, session):
        self.service, self.session = service, session
        self.engine = session.engine
        self.signature = _signature(self.engine)

    def snapshot(self):
        status = self.service.status()
        state = self.engine.state()
        board = self.session.board_encoders()
        frame = dict(status, event="sample", received_host_s=status.get("host_s"),
                     host_s=perf_counter(), timestamp=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                     model_sha256=self.signature, sim_s=state["time"],
                     reset=self.session.reset_generation, device_axes=self.service.capabilities()["joints"])
        for source, key in (("simulation", "value"), ("target", "target")):
            values = {n: j[key] for n, j in state["joints"].items() if j[key] is not None}
            frame[source+"_si"] = values
            frame[source+"_deg"] = {n: degrees(q) for n, q in values.items()
                                    if state["joints"][n]["kind"] == "hinge"}
        if board.get("connection_id") and not (status["is_mock"] and status["state"] in ACTIVE):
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
            angles = frame[source+"_deg"]
            required = (frame.get("measured_axes") if source == "measured" else None) or (
                frame.get("device_axes") if source in ("commanded", "measured") else None)
            if (not angles or (required and not set(required) <= angles.keys())
                    or any(n not in joints or joints[n].kind != "hinge" for n in angles)):
                return {}
            values = {n: radians(v) for n, v in angles.items()}
        if source in ("commanded", "measured") and any(
                n in self.engine._coupling or not joints[n].minimum-1e-8 <= v <= joints[n].maximum+1e-8
                for n, v in values.items()):
            return {}
        # A recorded simulation pose supplies the wrist / gripper context if available.
        context = {n: v for n, v in frame["simulation_si"].items() if n in self.reference}
        return {**self.reference, **context, **values}

    def xy(self, frame, source):
        values = self.pose(frame, source)
        if values:
            x, y, _ = self.engine.forward(values)["pos"]
            return x * 1000, y * 1000


def _clock(frame, source):
    if source in ("target", "simulation"):
        return frame.get("sim_s")
    if source == "measured" and frame["board_id"]:
        return None if frame.get("board_ms") is None else frame["board_ms"] / 1000
    return frame.get("received_host_s") if frame.get("received_host_s") is not None else frame["host_s"]


def _segment(frame):
    return (frame["device_id"], frame["connection_id"], frame.get("motion_id"), frame["action"],
            frame["telemetry"].get("ticket"),
            frame["board_id"], frame.get("board_segment"), frame.get("board_revision"),
            frame["model_sha256"], frame.get("reset"), frame["measurement_source"])


class Trace:
    """A review cursor visits real samples only. Never interpolate poses or bridge a reset."""

    def __init__(self, records):
        self.frames = []
        self.times = []
        self.breaks = set()
        names = set()
        for row in records:
            if row.get("event") not in ("sample", "fault", "disconnected"):
                continue
            if len(self.frames) >= MAX_SAMPLES:
                raise ValueError(f"对照最多读取 {MAX_SAMPLES} 帧，请分段查看")
            frame = normalize(row)
            if self.frames:
                previous = self.frames[-1]
                elapsed = frame["host_s"] - previous["host_s"]
                if (not 0 <= elapsed <= MAX_GAP or _segment(frame) != _segment(previous)
                        or any(frame.get(k) is not None and previous.get(k) is not None
                               and frame[k] < previous[k] for k in ("sim_s", "board_ms", "received_host_s"))):
                    self.breaks.add(len(self.frames))
                self.times.append(self.times[-1] + max(0., elapsed))
            else:
                self.times.append(0.)
            self.frames.append(frame)
            for key in ("pulses", *(s+"_deg" for s in SOURCES)):
                names.update(frame[key])
        if not self.frames:
            raise ValueError("没有可回放的设备或对照样本")
        self.joints = sorted(names)

    def values(self, source, axis, metric):
        if metric == "pulses":
            return [f["pulses"].get(axis) for f in self.frames]
        if metric == "error":
            return [f["error_deg"].get(axis) for f in self.frames]
        angles = [f[source+"_deg"].get(axis) for f in self.frames]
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
            if q is not None and old_q is not None and t is not None and old_t is not None and 1e-7 < t-old_t <= MAX_GAP:
                v = (q-old_q)/(t-old_t)
                mid = (t+old_t)*.5
                if old_v is not None:
                    a = (v-old_v)/(mid-old_mid)
            output.append(v if metric == "velocity" else a)
            old_t, old_q, old_v, old_mid = t, q, v, mid
        return output
