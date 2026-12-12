"""对齐两段原始仿真采样，区分观察值、插值与缺失。"""
from bisect import bisect_left
from collections import Counter
import csv
from dataclasses import dataclass
import hashlib
from io import StringIO
import json
from math import isfinite, sqrt
from pathlib import Path
from statistics import median
from urllib.parse import quote, unquote
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from .project import atomic_write
from .workbench_runs import analyze, read_segments


@dataclass
class Run:
    path: Path
    segments: list
    model_sha256: str
    model_name: str
    manifest: dict
    warnings: list
    file_stamp: tuple

    def unchanged(self):
        try:
            stat = self.path.stat()
        except OSError:
            return False
        return (stat.st_size,stat.st_mtime_ns) == self.file_stamp


def load_run(path, cancelled=None):
    """与单次分析共用分段、重复时刻覆盖和接触观测。cancelled 可为 threading.Event。"""
    path = Path(path).resolve()
    before = path.stat()
    info = {}
    segments = read_segments(path, cancelled, info)
    if cancelled and cancelled.is_set():
        raise InterruptedError("已取消加载运行")
    meta = info.get("motion") or {}
    digest = meta.get("sha256", "") if isinstance(meta, dict) else ""
    name = meta.get("project_name", "") if isinstance(meta, dict) else ""
    manifest, warnings = {}, []
    if info.get("multiple_runs"):
        warnings.append("此文件含多个 start，不能为整份文件确认一个模型")
        digest = ""
    elif info.get("reason"):
        warnings.append(info["reason"])
    elif digest:
        try:
            archive = path.parent / meta["archive"]
            with archive.open("rb") as stream:
                sha = hashlib.sha256()
                while chunk := stream.read(1024*1024):
                    if cancelled and cancelled.is_set():
                        raise InterruptedError("已取消加载运行")
                    sha.update(chunk)
                if sha.hexdigest() != digest:
                    raise ValueError("模型归档内容与运行指纹不同")
                stream.seek(0)
                with ZipFile(stream) as package:
                    data = json.loads(package.read("source/project.json"))
                    if (not isinstance(data.get("base"), dict) or not isinstance(data.get("tip"), str)
                            or not isinstance(data.get("units"),dict) or not isinstance(data.get("scene"),list)
                            or not all(isinstance(o,dict) and isinstance(o.get("name"),str) and "kind" in o
                                       for o in data["scene"])):
                        raise ValueError("归档缺少基座、单位、末端或场景对象定义")
                    xml = ET.fromstring(package.read("source/" + data["robot"]))
                    frame = hashlib.sha256()
                    for section in ("compiler", "default", "worldbody"):
                        node = xml.find(section)
                        if node is not None:
                            frame.update(ET.tostring(node))
                    scene = ET.fromstring(package.read("generated/scene.xml"))
                    data["geometry_names"] = {g.get("name") for g in scene.iter("geom") if g.get("name")}
                    data["robot_frame"] = frame.hexdigest()
                    manifest = data
        except InterruptedError:
            raise
        except (ValueError, OSError, BadZipFile, KeyError, TypeError, ET.ParseError) as exc:
            warnings.append(f"模型归档无法核实 · {exc}")
    run = Run(path, segments, digest, name, manifest, warnings, (before.st_size,before.st_mtime_ns))
    if not run.unchanged():
        run.warnings.append("读取时运行文件仍在变化，再次打开可取得最新的三维定位")
    return run


def _section(run, index):
    if type(index) is not int or not 0 <= index < len(run.segments):
        raise ValueError("所选复位段不存在")
    segment = run.segments[index]
    if segment.clock != "simulation":
        raise ValueError("此段采用板载时钟，不能与仿真秒对齐")
    if not segment.samples:
        raise ValueError("所选复位段没有采样")
    return segment


def _check_cancel(cancelled):
    if cancelled is not None and cancelled.is_set():
        raise InterruptedError("已取消运行对照")


def _checked(items, cancelled):
    if cancelled is None:
        yield from items
        return
    for i, item in enumerate(items):
        if i % 256 == 0:
            _check_cancel(cancelled)
        yield item


def _kinds(segment, cancelled):
    result = {}
    for sample in segment.iter_samples(cancelled):
        for name, joint in sample["joints"].items():
            result.setdefault(name, set()).add(joint.get("kind"))
    return result


def _valid(v):
    return type(v) in (float, int) and isfinite(v)


def _xyz(sample, kind, name):
    obj = sample.get(kind)
    coords = obj.get(name) if isinstance(obj, dict) else None
    if isinstance(coords, (tuple, list)) and len(coords) == 3 and all(_valid(v) for v in coords):
        return coords
    return None


def options(run_a, seg_a, run_b, seg_b, cancelled=None):
    _check_cancel(cancelled)
    a, b = _section(run_a, seg_a), _section(run_b, seg_b)
    warnings = [f"{side} · {msg}" for side, run in (("A", run_a), ("B", run_b)) for msg in run.warnings]
    ma, mb = run_a.manifest, run_b.manifest
    signals = {}
    if not ma or not mb:
        warnings.append("模型或单位缺少归档佐证。关节按日志 hinge/slide 的 rad/m 约定显示，世界位置对照不可用")
    elif run_a.model_sha256 != run_b.model_sha256:
        warnings.append("模型指纹不同。关节按同名同类匹配，请核对两份模型的零点与正方向")
    compatible_units = all(not m or m.get("units", {}).get("angle") == "rad"
                           and m.get("units", {}).get("length") == "m" for m in (ma,mb))
    if not compatible_units:
        warnings.append("归档长度/角度单位与 ArmStudio 的米/弧度约定不同，已停用连续量对照")
    kinds_a, kinds_b = _kinds(a,cancelled), _kinds(b,cancelled)
    for name in sorted(kinds_a.keys() | kinds_b.keys()):
        ca, cb = kinds_a.get(name), kinds_b.get(name)
        if ca == cb and ca in ({"hinge"}, {"slide"}) and compatible_units:
            signals["joint:"+name] = "关节 · " + name
        else:
            warnings.append(f"关节 {name} 在两段中缺失、类型不同或单位不兼容")
    world = bool(compatible_units and ma and mb and ma["base"] == mb["base"])
    if ma and mb and ma["base"] != mb["base"]:
        warnings.append("模型的世界安装位姿不同，世界位置对照不可用")
    if world:
        def axes(prefix, label):
            for axis in "xyz":
                signals[f"{prefix}:{axis}"] = f"{label} · 世界 {axis.upper()}"
        if ma["tip"] == mb["tip"] and ma["robot_frame"] == mb["robot_frame"]:
            if all(any(_xyz(row, "tip", "pos") for row in seg.iter_samples(cancelled)) for seg in (a,b)):
                axes("tip", "末端")
            else:
                warnings.append("至少一段缺少末端位置")
        else:
            warnings.append("末端或机构坐标定义不同，已跳过末端对照")
        free_a, free_b = ({o["name"] for o in m["scene"] if o["kind"] == "block"} for m in (ma,mb))
        for obj in sorted(free_a & free_b):
            if all(any(_xyz(row, "objects", obj) for row in seg.iter_samples(cancelled)) for seg in (a,b)):
                axes("object:"+obj, "自由物体 · "+obj)
            else:
                warnings.append(f"至少一段缺少自由物体 {obj} 的位置")
    for name in sorted(a.measurements.keys() | b.measurements.keys()):
        left,right=a.measurements.get(name),b.measurements.get(name)
        if left is None or right is None:
            warnings.append(f"脚本测量 {name} 只在一份运行中出现")
        elif left["unit"] != right["unit"]:
            warnings.append(f"脚本测量 {name} 的单位不同：A {left['unit'] or '未标单位'}，B {right['unit'] or '未标单位'}")
        elif left["samples"] and right["samples"]:
            signals["measurement:"+name]="脚本测量 · "+name
    count_a,count_b=(Counter(name for _,name,_ in seg.markers) for seg in (a,b))
    marker_choices=[(name,k) for name in sorted(count_a.keys() & count_b.keys())
                    for k in range(1,min(count_a[name],count_b[name])+1)]
    spans_a, spans_b = a.intervals(cancelled), b.intervals(cancelled)
    common = sorted(spans_a.keys() & spans_b.keys())
    if all(any(row["contacts"] is not None for row in s.iter_samples(cancelled)) for s in (a,b)):
        for pair in sorted(spans_a.keys() | spans_b.keys()):
            if pair in common or (ma and mb and set(pair) <= ma["geometry_names"] & mb["geometry_names"]):
                signals["contact:"+"|".join(quote(name, safe="") for name in pair)] = "接触 · " + " ↔ ".join(pair)
    else:
        warnings.append("至少一段缺少接触观测")
    return dict(signals=signals, contacts=common, markers=marker_choices, warnings=warnings)


def _signal(segment, key, cancelled):
    if key.startswith("joint:"):
        analysis = analyze(segment, key[6:], cancelled=cancelled)
        return analysis.unit, [(p["target"], p["feedback"]) for p in _checked(analysis.points,cancelled)]
    if key.startswith("contact:"):
        pair = tuple(unquote(name) for name in key[8:].split("|", 1))
        return "0/1", [(None, None if p["contacts"] is None else int(pair in p["contacts"]))
                       for p in segment.iter_samples(cancelled)]
    location, axis = key.rsplit(":", 1)
    kind, name = ("tip","pos") if location == "tip" else ("objects",location[7:])
    values = []
    for p in segment.iter_samples(cancelled):
        xyz = _xyz(p, kind, name)
        values.append((None, None if xyz is None else xyz["xyz".index(axis)]*1000))
    return "mm", values


class _Series:
    def __init__(self, segment, signal, anchor, cancelled):
        self.discrete=signal.startswith("contact:")
        if signal.startswith("measurement:"):
            channel=segment.measurements[signal.removeprefix("measurement:")]
            latest={round(stamp-anchor,12):value for stamp,value,_ in _checked(channel["samples"],cancelled)}
            self.unit=channel["unit"]
            self.times=sorted(latest)
            self.values=[(None,latest[t]) for t in self.times]
        else:
            self.unit, self.values = _signal(segment, signal, cancelled)
            self.times = [round(p["time"] - anchor, 12) for p in segment.iter_samples(cancelled)]
        steps = [b-a for a,b in _checked(zip(self.times, self.times[1:]),cancelled) if b>a]
        self.gap = 3*median(steps) if steps else 0.

    def at(self, t):
        i = bisect_left(self.times, t)
        observed = i < len(self.times) and t == self.times[i]
        target = feedback = None
        if observed:
            target, feedback = self.values[i]
        elif not self.discrete and 0 < i < len(self.times):
            lo, hi = self.times[i-1:i+1]
            if hi-lo <= self.gap+1e-12:
                left, right = self.values[i-1:i+1]
                if left[0] is not None and right[0] is not None:
                    target = left[0]
                if left[1] is not None and right[1] is not None:
                    feedback = left[1]+(right[1]-left[1])*(t-lo)/(hi-lo)
        error = target-feedback if target is not None and feedback is not None else None
        return dict(target=target, feedback=feedback, error=error, observed=observed)


@dataclass
class Comparison:
    signal: str
    unit: str
    anchors: tuple
    overlap: tuple
    points: list
    metrics: dict
    warnings: list
    paths: tuple
    segments: tuple
    model_sha256: tuple
    alignment: str
    marker_name: str = ""
    marker_occurrence: int | None = None


def _anchor(segment, mode, contact, manual, cancelled, marker=None):
    if mode == "start":
        return segment.samples[0]["time"]
    if mode=="marker":
        if not isinstance(marker,(list,tuple)) or len(marker)!=2 or type(marker[1]) is not int or marker[1]<1:
            raise ValueError("请选择两份运行中共同出现的标记及次数")
        matches=[t for t,name,_ in _checked(segment.markers,cancelled) if name==marker[0]]
        if len(matches)<marker[1]:
            raise ValueError(f"此段没有第 {marker[1]} 次 {marker[0]} 标记")
        return matches[marker[1]-1]
    if mode == "contact":
        if not isinstance(contact, (tuple,list)) or len(contact) != 2:
            raise ValueError("请指定一对接触几何名称")
        spans = segment.intervals(cancelled).get(tuple(sorted(contact)), [])
        if not spans:
            raise ValueError("所选接触在此段没有采样观测")
        return spans[0][0]
    if mode == "manual" and _valid(manual) and segment.samples[0]["time"] <= manual <= segment.samples[-1]["time"]:
        return manual
    raise ValueError("对齐方式或手动基准时刻无效，时刻须在各自记录段内")


def _metrics(values, end):
    n = len(values)
    return dict(n=n, rms=sqrt(sum(v*v for v in values)/n) if n else None,
                peak=max(map(abs,values)) if n else None, end=end)


def compare(run_a, seg_a, run_b, seg_b, signal, alignment="start", contact=None, anchors=None, cancelled=None, marker=None):
    choices = options(run_a, seg_a, run_b, seg_b,cancelled)
    if signal not in choices["signals"]:
        raise ValueError("此信号在两段中不可对照 · " + "；".join(choices["warnings"]))
    if anchors is None:
        anchors = (None,None)
    if not isinstance(anchors,(list,tuple)) or len(anchors) != 2:
        raise ValueError("手动对齐须分别给出 A/B 的原始仿真时刻")
    segments = _section(run_a, seg_a), _section(run_b, seg_b)
    origins = tuple(_anchor(s,alignment,contact,t,cancelled,marker) for s,t in zip(segments,anchors))
    a,b = (_Series(s,signal,t,cancelled) for s,t in zip(segments,origins))
    low, high = max(a.times[0],b.times[0]), min(a.times[-1],b.times[-1])
    if low > high:
        raise ValueError("对齐后两段没有重叠采样区间")
    sample_times = sorted({t for s in (a,b) for t in _checked(s.times,cancelled) if low <= t <= high})
    markers = set()
    if not a.discrete:
        for s in (a,b):
            for t0,t1 in _checked(zip(s.times,s.times[1:]),cancelled):
                if t1-t0 <= s.gap+1e-12 or t0 < low or t1 > high:
                    continue
                i = bisect_left(sample_times, t0)
                if i+1 < len(sample_times) and sample_times[i+1] == t1:
                    # A gap shared by the two sampling grids would otherwise be drawn as a line.
                    markers.add((t0+t1)/2)
    points = []
    for t in _checked(sorted(set(sample_times) | markers),cancelled):
        pa, pb = a.at(t), b.at(t)
        delta = None if pa["feedback"] is None or pb["feedback"] is None else pb["feedback"]-pa["feedback"]
        points.append(dict(t=t, t_a=t+origins[0], t_b=t+origins[1], a=pa, b=pb, delta=delta,
                           gap_marker=t in markers))
    field = "error" if signal.startswith("joint:") else "feedback"
    summary = {}
    for side in ("a","b"):
        src = [p[side] for p in _checked(points,cancelled)]
        values = [p[field] for p in _checked(src,cancelled) if p["observed"] and p[field] is not None]
        summary[side] = _metrics(values, src[-1][field] if src[-1]["observed"] else None)
    both = [p for p in _checked(points,cancelled) if p["a"]["observed"] and p["b"]["observed"] and p["delta"] is not None]
    summary["delta"] = _metrics([p["delta"] for p in both], both[-1]["delta"] if both and both[-1]["t"]==high else None)
    warnings = list(choices["warnings"])
    if any(m["n"] == 0 for m in summary.values()):
        warnings.append("部分摘要缺少有效原始观测，已留空")
    if any(any(p[s]["feedback"] is None for p in _checked(points,cancelled)) for s in ("a","b")):
        warnings.append("存在缺失观测或过长的采样间隔，曲线对应位置留空")
    if not a.discrete:
        warnings.append(f"插值上限 A {a.gap:g} s、B {b.gap:g} s。摘要只统计重叠区的原始采样")
    else:
        warnings.append("接触仅在采样瞬间观察，空白表示该时刻无观测")
    return Comparison(signal, a.unit, origins, (low,high), points, summary, warnings,
                      (run_a.path,run_b.path), (seg_a,seg_b), (run_a.model_sha256,run_b.model_sha256), alignment,
                      marker[0] if alignment=="marker" else "",marker[1] if alignment=="marker" else None)


def export_csv(path, result):
    stream = StringIO(newline="")
    fields = ["t","t_a","t_b","gap_marker","unit","signal","alignment","file_a","file_b",
              "segment_a","segment_b","anchor_a","anchor_b","model_a","model_b",
              "a_observed","a_target","a_feedback","a_error","b_observed","b_target","b_feedback","b_error","delta"]
    if result.alignment=="marker":
        fields.extend(("marker_name","marker_occurrence"))
    writer = csv.DictWriter(stream, fieldnames=fields)
    writer.writeheader()
    for p in result.points:
        row = {k:p[k] for k in ("t","t_a","t_b","delta","gap_marker")}
        row.update(unit=result.unit, signal=result.signal, alignment=result.alignment)
        if result.alignment=="marker":
            row.update(marker_name=result.marker_name,marker_occurrence=result.marker_occurrence)
        for i,side in enumerate(("a","b")):
            row.update({side+"_"+k:v for k,v in p[side].items()})
            row.update({"file_"+side:result.paths[i].name, "segment_"+side:result.segments[i],
                        "anchor_"+side:result.anchors[i], "model_"+side:result.model_sha256[i]})
        writer.writerow(row)
    atomic_write(path, stream.getvalue().encode("utf-8-sig"))
