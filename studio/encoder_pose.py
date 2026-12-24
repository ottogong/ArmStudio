"""读取 V2 / R2 输出轴编码器日志，在独立的 MuJoCo 模型中显示有依据的姿态。"""
from bisect import bisect_right
from dataclasses import dataclass
import hashlib
import json
from math import ceil, degrees, floor, isfinite, radians
from pathlib import Path
from types import SimpleNamespace

import mujoco as mj

from .board_feedback import AXES, COUNTS, MAX_AGE, merge_duplicate, raw_reading, unique_fields
from .encoder_samples import EncoderSamples
from .project import atomic_write
from .firmware import inside
from .simulation import Engine

def read_capture(path, cancelled=None):
    from .workbench_runs import read_serial_segments

    segments = read_serial_segments(path, cancelled, capture=True)
    if cancelled and cancelled.is_set():
        raise InterruptedError("已取消读取串口记录")
    if not segments:
        raise ValueError("记录里没有来自 r2_mt6701 的完整 RX 数据行")
    return [Capture(segment, cancelled) for segment in segments]


class Capture:
    def __init__(self, segment, cancelled=None):
        self.port, self.source = segment.port, segment.source
        self.reason = segment.result
        if isinstance(segment.samples,EncoderSamples) and segment.samples.merge_same_time:
            self.times, self.rows = segment.samples.times, segment.samples
            return
        self.times, self.rows = [], []
        for i, row in enumerate(segment.samples):
            if cancelled and i % 256 == 0 and cancelled.is_set():
                raise InterruptedError("已取消读取串口记录")
            if self.times and row["time"] == self.times[-1]:
                # Keep the original log untouched for the independent raw analysis.
                encoders = dict(self.rows[-1]["encoders"])
                merge_duplicate(encoders,row["encoders"])
                self.rows[-1] = dict(row,encoders=encoders)
            else:
                self.times.append(row["time"])
                self.rows.append(row)

    def at(self, seconds):
        i = bisect_right(self.times, seconds+1e-10)-1
        if i < 0 or seconds > self.times[-1]+1e-10:
            return None, "段外无样本"
        age = seconds-self.times[i]
        if age > MAX_AGE+1e-10:
            return None, f"断流，距最后样本 {age:.3f} s"
        return self.rows[i], "原始样本" if abs(age)<1e-7 else f"沿用 {age:.3f} s 前的样本"


@dataclass(frozen=True)
class AxisCalibration:
    raw: int
    joint_deg: float
    direction: int

    def validate(self, limits):
        if (type(self.raw) is not int or not 0 <= self.raw < COUNTS or type(self.direction) is not int
                or self.direction not in (-1,1) or type(self.joint_deg) not in (float,int)
                or not isfinite(self.joint_deg) or not limits[0]-1e-8 <= self.joint_deg <= limits[1]+1e-8):
            raise ValueError("锚点原码、模型参考角或独立轴方向无效")

    def decode(self, raw, limits):
        center = self.joint_deg + self.direction*(raw-self.raw)*360/COUNTS
        # 两轴都在不足一整圈的机械范围内，用范围唯一确定分支；不跨缺口累计圈数。
        first = ceil((limits[0]-center-1e-8)/360)
        last = floor((limits[1]-center+1e-8)/360)
        if first != last:
            return None
        return center+first*360


def _signature(engine):
    digest = hashlib.sha256()
    for name, blob in sorted(engine._recording_files.items()):
        encoded = name.encode("utf8")
        digest.update(len(encoded).to_bytes(4,"big")+encoded)
        digest.update(len(blob).to_bytes(8,"big"))
        digest.update(blob)
    return digest.hexdigest()


def calibration_model(engine):
    joint = engine._joints
    bare = set(joint) == set(AXES)
    wrist = (("J3","hinge"),("jaw","slide"),("jaw_follower","slide"))
    if (any(n not in joint or joint[n].kind != "hinge" for n in AXES)
            or (not bare and any(n not in joint or joint[n].kind != kind for n,kind in wrist))):
        raise ValueError("请选择 V2 双轴裸臂或 R2 腕爪工程，编码器对应 J1、J2 两个输出转轴")
    if list(engine.tip_chain[:2]) != list(AXES) or any(n in engine._coupling for n in AXES):
        raise ValueError("当前 J1/J2 不能作为工具链上的两个独立输出轴")
    limits = {n:(degrees(joint[n].minimum),degrees(joint[n].maximum)) for n in AXES}
    if any(hi-lo>=360 for lo,hi in limits.values()):
        raise ValueError("单圈输出轴无法唯一确定当前模型的多圈关节")
    return SimpleNamespace(limits=limits,sha256=_signature(engine))


class PoseModel:
    def __init__(self, project, live=None):
        self.engine = Engine(project)
        try:
            model = calibration_model(self.engine)
            self.limits, self.sha256 = model.limits, model.sha256
            self.reference = self.engine.data.qpos.copy()
            self.reference_name = "工程复位姿态"
            if isinstance(live, Engine) and _signature(live) == self.sha256:
                self.reference = live.data.qpos.copy()
                self.reference_name = f"打开查看器时的仿真快照 · {live.data.time:.3f} s"
            self._pose(self.reference)
            self.center, extent = self.engine.framing()
            self.distance = max(.12,max(extent)*1.65)
        except BaseException:
            self.engine.close()
            raise

    def _pose(self, q):
        self.engine.data.qpos[:] = q
        mj.mj_forward(self.engine.model,self.engine.data)

    def resolve(self, section, seconds, axes):
        row, status = section.at(seconds)
        q = self.reference.copy()
        observations = {}
        for axis in AXES:
            addr = self.engine._joints[axis].q
            reference = degrees(self.reference[addr])
            raw, reason = raw_reading(row,axis)
            value = None
            if raw is not None:
                if axis not in axes:
                    reason = "缺少该轴标定"
                else:
                    value = axes[axis].decode(raw,self.limits[axis])
                    if value is None:
                        reason = "超出模型限位，无法唯一确定角度"
            if value is not None:
                q[addr] = radians(value)
            observations[axis] = dict(raw=raw,angle=value,reference=reference,reason=reason,
                                      delta=None if value is None else value-reference)
        return q, observations, status

    def render(self,q,width,height,azimuth=135,elevation=-43):
        self._pose(q)
        return self.engine.render(width,height,azimuth,elevation,self.distance,self.center,
                                  collision=False,axes=False,trail=False)

    def close(self):
        self.engine.close()


def profile_path(root, model, section, assembly):
    identifier = json.dumps([model.sha256,section.source,section.port,assembly.strip()],ensure_ascii=False)
    name = hashlib.sha256(identifier.encode("utf8")).hexdigest()[:20]+".json"
    return inside(Path(root)/"firmware"/"calibration"/name,Path(root))


def profile_data(model, section, assembly, axes):
    if (not assembly.strip() or not section.port or section.source not in ("serial_device","software_loopback")
            or not axes or not set(axes) <= set(AXES)):
        raise ValueError("须填写装配标识，选择来源明确的会话并标定至少一轴")
    for name, calibration in axes.items():
        calibration.validate(model.limits[name])
    return dict(schema="armstudio.r2-output-encoder/v1",model_sha256=model.sha256,
                source=section.source,port=section.port,assembly=assembly.strip(),
                counts=COUNTS,sensor_turns_per_joint_turn=1,
                axes={n:vars(v) for n,v in axes.items()})


def save_profile(path, model, section, assembly, axes):
    content = profile_data(model,section,assembly,axes)
    atomic_write(path,(json.dumps(content,ensure_ascii=False,indent=2,allow_nan=False)+"\n").encode("utf8"))


def load_profile(path, model, section, assembly):
    try:
        if not assembly.strip():
            raise ValueError("请先填写与文件相同的装配标识")
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"),object_pairs_hook=unique_fields)
        axes = {name:AxisCalibration(**v) for name,v in data["axes"].items()}
        expected = profile_data(model,section,assembly,axes)
        if (type(data.get("counts")) is not int or type(data.get("sensor_turns_per_joint_turn")) is not int
                or data != expected):
            raise ValueError("标定文件的模型、来源、端口、装配标识或输出轴比例与当前选择不同")
        return axes
    except (ValueError,TypeError,AttributeError,KeyError,OverflowError,RecursionError) as exc:
        raise ValueError(f"无法使用此标定 · {exc}") from exc
