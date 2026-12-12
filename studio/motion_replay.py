"""记录每次编译实际使用的模型，按仿真时钟在独立的显示实例上回放。"""
from bisect import bisect_right
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
from io import BytesIO
import json
from math import acos, isfinite, sin
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

import mujoco as mj
import numpy as np

from .project import atomic_write
from .simulation import Engine


def _pack(sources):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name in sorted(sources):
            entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 0
            archive.writestr(entry, sources[name], compress_type=ZIP_DEFLATED, compresslevel=3)
    payload = output.getvalue()
    return hashlib.sha256(payload).hexdigest(), payload, {}


def start_metadata(engine, log_path):
    """返回可直接传给 start 事件的字段；相对于日志存放、同内容共用 ZIP。"""
    if not isinstance(engine, Engine):
        return {}
    if engine._motion_archive is None:
        engine._motion_archive = _pack(engine._recording_files)
    digest, payload, checked = engine._motion_archive
    relative = f"models/{digest}.zip"
    path = Path(log_path).resolve().parent / relative
    stat = path.stat() if path.exists() else None
    stamp = (stat.st_size, stat.st_mtime_ns) if stat else None
    if stamp is None or checked.get(path) != stamp:
        if stat is None or stat.st_size != len(payload) or path.read_bytes() != payload:
            atomic_write(path, payload)
        stat = path.stat()
        checked[path] = (stat.st_size, stat.st_mtime_ns)
    return {"motion": dict(version=1, archive=relative, sha256=digest, nq=engine.model.nq,
                           mujoco=mj.__version__, project_name=engine.project.data.get("name", ""))}


def motion_sample(engine):
    """包含所有铰链、滑轨和自由体的 xyz、wxyz，保留双精度。"""
    if not isinstance(engine, Engine):
        return {}
    return {"qpos": engine.data.qpos.tolist()}


def _check_cancel(cancelled):
    if cancelled is not None and (cancelled() if callable(cancelled) else cancelled.is_set()):
        raise InterruptedError("已取消三维记录加载")


def _finite_number(value):
    return type(value) in (int, float) and isfinite(value)


class _DisplayEngine(Engine):
    def __init__(self, manifest, xml, assets):
        # 重新编译运行时归档的完整 MJCF。完全独立的 MjModel/MjData，只做前向求值。
        model = mj.MjModel.from_xml_string(xml, assets=assets)
        self._initialize(SimpleNamespace(data=manifest), (model, manifest["cameras"], manifest["sensors"], {}))
        self.quaternion_starts = []
        for kind, addr in zip(model.jnt_type, model.jnt_qposadr):
            if kind == mj.mjtJoint.mjJNT_FREE:
                self.quaternion_starts.append(int(addr + 3))
            elif kind == mj.mjtJoint.mjJNT_BALL:
                self.quaternion_starts.append(int(addr))

    def display_pose(self, qpos, time, trail):
        self.data.qpos[:] = qpos
        self.data.time = time
        mj.mj_forward(self.model, self.data)
        self._sync_pinions(self.data)
        self._trail.clear()
        self._trail.extend(trail)
        self._trail.append(self.data.site_xpos[self._tip].copy())


@contextmanager
def verified_model_archive(path, meta, cancelled=None):
    digest = meta.get("sha256", "")
    relative = meta.get("archive")
    if (not isinstance(digest, str) or len(digest) != 64 or
            any(ch not in "0123456789abcdef" for ch in digest) or
            relative != f"models/{digest}.zip"):
        raise ValueError("记录里的模型指纹或归档相对路径无效")
    file = (path.parent / relative).resolve()
    if not file.is_relative_to(path.parent) or not file.is_file():
        raise ValueError(f"缺少记录的模型归档，请连同 runs/models 一起复制：{relative}")
    sha = hashlib.sha256()
    with file.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            _check_cancel(cancelled)
            sha.update(chunk)
        if sha.hexdigest() != digest:
            raise ValueError("模型归档 SHA-256 与记录不符，请从原运行目录恢复")
        stream.seek(0)
        try:
            with ZipFile(stream) as package:
                names = package.namelist()
                if len(set(names)) != len(names):
                    raise ValueError("模型归档中出现重复文件名")
                yield package
        except (BadZipFile, KeyError, UnicodeError) as exc:
            raise ValueError(f"无法读取模型归档：{exc}") from exc
    _check_cancel(cancelled)


def _read_display(path, meta, cancelled):
    with verified_model_archive(path,meta,cancelled) as package:
        manifest = json.loads(package.read("source/project.json"))
        xml = package.read("generated/scene.xml").decode()
        mapping = json.loads(package.read("generated/assets.json"))
        assets = {}
        for key, source in mapping.items():
            _check_cancel(cancelled)
            source = PurePosixPath(source)
            if source.parts[:1] != ("source",) or ".." in source.parts:
                raise ValueError("归档模型资源引用无效")
            assets[key] = package.read(source.as_posix())
    engine = _DisplayEngine(manifest, xml, assets)
    if engine.model.nq != meta.get("nq"):
        raise ValueError("记录与归档模型的广义坐标数量不同")
    return engine


def _slerp(a, b, ratio):
    # MuJoCo 采用 wxyz，q 和 -q 表示同一姿态。先选短弧，再沿单位球面插值。
    a, b = a / np.linalg.norm(a), b / np.linalg.norm(b)
    dot = float(a @ b)
    if dot < 0:
        b, dot = -b, -dot
    if dot > .9995:
        q = a + ratio * (b - a)
        return q / np.linalg.norm(q)
    theta = acos(dot)
    return (sin((1 - ratio) * theta) * a + sin(ratio * theta) * b) / sin(theta)


@dataclass
class _Segment:
    transmission: dict | None = None
    times: list = field(default_factory=list)
    poses: list = field(default_factory=list)
    tips: list = field(default_factory=list)
    offsets: list = field(default_factory=list)
    channels: set = field(default_factory=set)
    contact_geometries: set = field(default_factory=set)
    recordings: list = field(default_factory=list)
    output_offsets: list = field(default_factory=list)

    def add(self, time, pose, tip, offset):
        if self.times and self.times[-1] == time:
            self.poses[-1], self.tips[-1], self.offsets[-1] = pose, tip, offset
        else:
            self.times.append(time)
            self.poses.append(pose)
            self.tips.append(tip)
            self.offsets.append(offset)


class MotionReplay:
    """唯一输入是运行日志路径。构造时不创建 OpenGL 上下文，首次 render 在显示线程完成。"""
    def __init__(self, log_path, cancelled=None):
        path = Path(log_path).resolve()
        self._log = path.open("rb")
        self._engine = None
        self._segments = []
        self._sample = {}
        self._position = None
        self._force_overlay = None
        self._force_painter = None
        try:
            _check_cancel(cancelled)
            start = json.loads(self._log.readline())
            meta = start.get("motion") if start.get("event") == "start" else None
            if not isinstance(meta, dict):
                raise ValueError("此记录缺少三维模型归档，仍可在“运行分析”查看已有采样")
            if meta.get("version") != 1:
                raise ValueError(f"不支持三维记录版本 {meta.get('version')}")
            self.info = dict(meta, script=start.get("script", ""), playback_mujoco=mj.__version__)
            self._engine = _read_display(path, meta, cancelled)
            self._index(cancelled)
            self.segments = [dict(start=s.times[0], end=s.times[-1], count=len(s.times),
                                  **({"transmission":deepcopy(s.transmission)} if s.transmission else {}))
                             for s in self._segments]
            self.seek(0, self.segments[0]["start"])
        except BaseException:
            self.close()
            raise

    def _index(self, cancelled):
        engine = self._engine
        profile = engine.drive_config
        current = None
        pending_output = []
        while True:
            _check_cancel(cancelled)
            offset = self._log.tell()
            raw = self._log.readline()
            if not raw:
                break
            if not raw.strip():
                continue
            try:
                row = json.loads(raw)
            except json.JSONDecodeError:
                # 正在写入的日志只读取已完成的行。
                if not raw.endswith(b"\n"):
                    break
                raise ValueError(f"运行记录在字节 {offset} 处无法解码") from None
            if row.get("event") == "reset":
                current = None
                pending_output = []
                if profile is not None and "transmission" in row:
                    from .transmission import settings
                    profile = settings(row["transmission"])
            elif row.get("event") == "camera_recording" and current is not None:
                current.recordings.append(row)
            elif row.get("event") == "output":
                (pending_output if current is None else current.output_offsets).append(offset)
            if row.get("event") != "sample":
                continue
            if "qpos" not in row:
                raise ValueError("记录缺少完整 qpos，仍可在“运行分析”查看已有采样")
            time = float(row["t"])
            pose = np.asarray(row["qpos"], dtype=float)
            tip = np.asarray(row.get("tip", {}).get("pos", []), dtype=float)
            if (not isfinite(time) or pose.shape != (engine.model.nq,) or not np.isfinite(pose).all()
                    or tip.shape != (3,) or not np.isfinite(tip).all()):
                raise ValueError(f"字节 {offset} 处的时间、位姿或末端坐标与归档不符")
            for addr in engine.quaternion_starts:
                if abs(np.linalg.norm(pose[addr:addr + 4]) - 1) > 1e-4:
                    raise ValueError(f"字节 {offset} 处的姿态四元数未归一化")
            if current is None or time < current.times[-1]:
                current = _Segment(output_offsets=pending_output, transmission=profile)
                pending_output = []
                self._segments.append(current)
            current.add(time, pose, tip, offset)
            for name, joint in (row.get("joints") or {}).items():
                if (isinstance(joint, dict) and joint.get("kind") in ("hinge", "slide")
                        and all(_finite_number(joint.get(k)) for k in ("target", "value"))):
                    current.channels.add(("joint", name, joint["kind"]))
                    drive = joint.get("drive") or {}
                    if isinstance(drive,dict) and _finite_number(drive.get("joint_effort")):
                        current.channels.add(("effort",name,joint["kind"]))
                    if isinstance(drive,dict) and _finite_number(drive.get("power_w")):
                        current.channels.add(("power",name,joint["kind"]))
            for contact in row.get("contacts") or ():
                if isinstance(contact,dict):
                    current.contact_geometries.update(name for name in (contact.get("a"),contact.get("b"))
                                                      if isinstance(name,str) and name)
                if (isinstance(contact, dict) and contact.get("constraint_active") is True
                        and all(isinstance(contact.get(k), str) for k in ("a", "b"))
                        and all(_finite_number(contact.get(k)) for k in ("normal_force_n", "tangent_force_n"))):
                    current.channels.add(("force", *sorted((contact["a"], contact["b"]))))
        if not self._segments:
            raise ValueError("记录中没有可回放的三维采样")

    def times(self, segment):
        return tuple(self._segments[segment].times)

    def recorded_channels(self, segment):
        return sorted(self._segments[segment].channels, key=lambda c: (c[0] != "joint", c[1:]))

    def contact_geometries(self, segment):
        observed = self._segments[segment].contact_geometries
        model = self._engine.model
        collision = {model.geom(i).name or (model.body(model.geom_bodyid[i]).name + f"/geom{i}")
                     for i in range(model.ngeom) if model.geom_contype[i] or model.geom_conaffinity[i]}
        return sorted(observed) + sorted(collision-observed)

    @property
    def force_overlay(self):
        return self._force_overlay

    @force_overlay.setter
    def force_overlay(self, layer):
        change_pose = (layer is None) != (self._force_overlay is None)
        self._force_overlay = layer
        if change_pose and self._position is not None:
            self.seek(self._position[0],self.playback_time,self._interpolate_requested)

    def camera_recordings(self, segment):
        return tuple(self._segments[segment].recordings)

    def script_output(self, segment, cancelled=None):
        with open(self._log.name, "rb") as reader:
            for offset in self._segments[segment].output_offsets:
                _check_cancel(cancelled)
                reader.seek(offset)
                row = json.loads(reader.readline())
                yield dict(time=row["t"], text=row["text"])

    def recorded_samples(self, segment, cancelled=None):
        """读取该段每一采样时刻最终一条原始记录，不改变三维显示游标。"""
        with open(self._log.name, "rb") as reader:
            for offset in self._segments[segment].offsets:
                _check_cancel(cancelled)
                reader.seek(offset)
                yield json.loads(reader.readline())

    def seek(self, segment, time_s, interpolate=True):
        if type(segment) is not int or not 0 <= segment < len(self._segments):
            raise ValueError("回放段索引超出范围")
        if not isfinite(time_s):
            raise ValueError("回放时间必须为有限数")
        section = self._segments[segment]
        times = section.times
        t = min(max(time_s, times[0]), times[-1])
        self.playback_time = t
        self._interpolate_requested = interpolate
        i = bisect_right(times, t) - 1
        animated = bool(interpolate and self.force_overlay is None and t > times[i] and i + 1 < len(times))
        q = section.poses[i]
        if animated:
            ratio = (t - times[i]) / (times[i + 1] - times[i])
            right = section.poses[i + 1]
            mixed = (1 - ratio) * q + ratio * right
            for start in self._engine.quaternion_starts:
                span = slice(start, start + 4)
                mixed[span] = _slerp(q[span], right[span], ratio)
            q = mixed
        else:
            t = times[i]
        self._engine.display_pose(q, t, section.tips[max(0, i - 158):i + 1])
        if self._position != (segment, i):
            self._log.seek(section.offsets[i])
            self._sample = json.loads(self._log.readline())
            self._position = (segment, i)
        self._cursor = dict(time=t, interpolated=animated, sample_index=i)
        return dict(self._cursor)

    def state(self):
        result = dict(self._sample, time=self._sample["t"], display_time=self._cursor["time"],
                      interpolated=self._cursor["interpolated"])
        profile = self._segments[self._position[0]].transmission
        if profile is not None:
            result["transmission"] = deepcopy(profile)
        return result

    def framing(self):
        return self._engine.framing()

    def pick_frame(self, previous, collision):
        return self._engine.pick_frame(previous, collision)

    def render(self, width, height, azimuth, elevation, distance, lookat,
               collision=False, axes=True, trail=False):
        rgb = self._engine.render(width, height, azimuth, elevation, distance, lookat, collision, axes, trail)
        if self.force_overlay is None:
            return rgb
        from .replay_forces import ForcePainter, force_sample
        if self._force_painter is None:
            self._force_painter = ForcePainter()
        sample = force_sample(self._sample,self.force_overlay.target)
        return self._force_painter.paint(rgb,self._engine,self.force_overlay,sample,
                                         self.playback_time,self._sample["t"])

    def close(self):
        if self._engine is not None:
            self._engine.close()
        self._log.close()
