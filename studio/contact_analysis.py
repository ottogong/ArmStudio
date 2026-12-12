"""在原始采样时刻汇总两个几何组施加到同一目标上的接触力。"""
import csv
from dataclasses import dataclass
from io import StringIO
from math import dist, isfinite
from pathlib import Path
from statistics import median

from .project import atomic_write
from .workbench_runs import read_segments


def read_log(path, cancelled=None):
    info = {}
    sections = read_segments(path,cancelled,info,contact_details=True)
    if cancelled and cancelled.is_set():
        raise InterruptedError("已取消读取接触记录")
    if not any(any(p.get("contact_rows") is not None for p in s.samples) for s in sections):
        raise ValueError("运行中没有记录接触列表")
    for section in sections:
        section.replay_reason = info.get("reason","未核对模型归档")
    return sections


def geometry_names(section):
    return sorted({n for p in section.samples for c in p.get("contact_rows") or () for n in (c["a"],c["b"])})


def _number(n):
    return type(n) in (int,float) and isfinite(n)


def _vec(v):
    return isinstance(v,(tuple,list)) and len(v)==3 and all(_number(x) for x in v)


def _forces(rows,target,group):
    empty = dict(points=None,loaded_points=None,normal_n=None,tangent_sum_n=None,
                 force_on_target_n=None,slip_speed_mm_s=None,slip_path_mm=None)
    if rows is None or not group:
        return empty
    selected = [(c,1 if c["b"]==target else -1) for c in rows
                if (c["b"]==target and c["a"] in group) or (c["a"]==target and c["b"] in group)]
    empty["points"] = len(selected)
    if any(type(c.get("constraint_active")) is not bool for c,sign in selected):
        return empty
    active = [(c,sign) for c,sign in selected if c["constraint_active"]]
    normals = [c.get("normal_force_n") for c,sign in active]
    if all(_number(n) and n>=0 for n in normals):
        empty["normal_n"] = sum(normals,0.)
        empty["loaded_points"] = sum(n>0 for n in normals)
        loaded = [(n,c.get("slip_speed_m_s")) for n,(c,sign) in zip(normals,active) if n>0]
        if loaded and all(_number(v) and v>=0 for n,v in loaded):
            empty["slip_speed_mm_s"] = 1000*sum(n*v for n,v in loaded)/empty["normal_n"]
    tangents = [c.get("tangent_force_n") for c,sign in active]
    if all(_number(n) and n>=0 for n in tangents):
        empty["tangent_sum_n"] = sum(tangents,0.)
    if all(_vec(c.get("force_world_on_b_n")) for c,sign in active):
        empty["force_on_target_n"] = [sum((sign*c["force_world_on_b_n"][axis] for c,sign in active),0.)
                                      for axis in range(3)]
    return empty


@dataclass
class Report:
    target: str
    groups: tuple
    points: list
    gap: float
    note: str


def analyze(section,target,left,right,cancelled=None):
    if not target or not left:
        raise ValueError("请选择目标和 A 组接触几何。双侧夹持时可继续指定 B 组")
    groups = set(left),set(right)
    if groups[0] & groups[1] or target in groups[0]|groups[1]:
        raise ValueError("目标与左右两组几何名称须互不重叠")
    if not section.samples:
        raise ValueError("所选记录段没有采样")
    times = [p["time"] for p in section.samples]
    intervals = [b-a for a,b in zip(times,times[1:]) if b>a]
    limit = 3*median(intervals) if intervals else 0.
    origin = (section.samples[0].get("objects") or {}).get(target)
    points = []
    missing = False
    for row in section.iter_samples(cancelled):
        contacts = row.get("contact_rows")
        sides = [_forces(contacts,target,group) for group in groups]
        t = row["time"]
        dt = t-points[-1]["t"] if points else 0.
        for i,side in enumerate(sides):
            speed = side["slip_speed_mm_s"]
            if speed is not None:
                prior = points[-1]["sides"][i] if points and dt<=limit+1e-12 else None
                side["slip_path_mm"] = (prior["slip_path_mm"]+dt*(prior["slip_speed_mm_s"]+speed)/2
                    if prior and prior["slip_path_mm"] is not None else 0.)
            missing |= bool(groups[i]) and (side["normal_n"] is None or side["tangent_sum_n"] is None
                or side["force_on_target_n"] is None or bool(side["loaded_points"]) and speed is None)
        loads = [s["normal_n"] for s in sides]
        bilateral = None if not groups[1] else False if 0 in loads else None if None in loads else True
        pos = (row.get("objects") or {}).get(target)
        movement = dist(pos,origin)*1000 if _vec(pos) and _vec(origin) else None
        points.append(dict(t=t,sides=sides,bilateral=bilateral,displacement_mm=movement))
    note = "检测到缺失的接触力字段。已记录的量保留，其余量留空。" if missing else ""
    known = set(geometry_names(section))
    unseen = (groups[0]|groups[1]|{target})-known
    if unseen:
        note += " 此段接触中未出现 "+"、".join(sorted(unseen))+"。"
    if not _vec(origin):
        note += " 目标没有段首场景物体中心记录，净位移留空。"
    return Report(target,tuple(tuple(sorted(s)) for s in groups),points,limit,note.strip())


def export_csv(path,report,source,segment):
    buf = StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(["source","segment","simulation_time_s","target","side","geometry_group","contact_points",
                     "positive_normal_points","normal_sum_N","tangent_magnitude_sum_N","target_fx_N","target_fy_N",
                     "target_fz_N","normal_weighted_slip_mm_s","sampled_slip_path_mm","both_positive",
                     "target_center_net_displacement_mm"])
    for p in report.points:
        for i,s in enumerate(p["sides"]):
            writer.writerow([Path(source).name,segment,p["t"],report.target,("A","B")[i]," | ".join(report.groups[i]),
                             s["points"],s["loaded_points"],s["normal_n"],s["tangent_sum_n"],
                             *(s["force_on_target_n"] or [None]*3),s["slip_speed_mm_s"],s["slip_path_mm"],
                             p["bilateral"],p["displacement_mm"]])
    atomic_write(path,buf.getvalue().encode("utf-8-sig"))
