"""Joint waypoint files, target-curve sampling and ordinary editor scripts."""
from bisect import bisect_right
from dataclasses import dataclass, field
from hashlib import sha256
import json
from math import degrees, isclose, isfinite, radians
from pathlib import Path
from pprint import pformat
from uuid import uuid4

from .project import atomic_write
from .motion_timing import timed_segments, validate_limits


FORMAT = "armstudio.joint-waypoints/v1"
LIMITED_FORMAT = "armstudio.joint-waypoints/v2"
MAX_POINTS = 2000


def compiled_spec(session):
    """Use the bytes retained at compilation, including referenced meshes and textures."""
    sources = session.engine._recording_files
    project = json.loads(sources["source/project.json"])
    assets = json.loads(sources["generated/assets.json"])
    asset_hash = sha256()
    for _, key in sorted(assets.items()):
        asset_hash.update(sha256(sources[key]).digest())
    xml = sources["source/"+project["robot"]]
    drives = {n: [j["kind"], j["minimum"], j["maximum"]] for n,j in session.joints().items()
              if j["target"] is not None}
    return {"xml_sha256":sha256(xml).hexdigest(), "assets_sha256":asset_hash.hexdigest(),
            "base":project["base"], "timestep":session.dt, "drives":drives}


def check_model(arm, expected):
    if arm.waypoint_model() != expected:
        raise ValueError("模型定义、安装基座、物理步长或驱动关节已改变，请重新核对路点")


def finite(value):
    try:
        return type(value) in (float,int) and isfinite(value)
    except OverflowError:
        return False


@dataclass
class Plan:
    model: dict
    points: list
    limits: dict = field(default_factory=dict)
    origin: str = ""

    def validate(self):
        drives = self.model["drives"]
        if not isinstance(self.origin, str) or len(self.origin) > 1024:
            raise ValueError("路点来源说明无效")
        validate_limits(self.limits,drives)
        if not 1 <= len(self.points) <= MAX_POINTS:
            raise ValueError(f"请添加 1 至 {MAX_POINTS} 个路点")
        previous = 0.
        for i, row in enumerate(self.points, 1):
            if not isinstance(row,(tuple,list)) or len(row)!=2:
                raise ValueError(f"路点 {i} 格式不符")
            t, pose = row
            if not finite(t) or t <= previous:
                raise ValueError(f"路点 {i} 的到达时间须为严格递增的正数")
            if not isinstance(pose,dict) or not pose or pose.keys()!=drives.keys():
                raise ValueError(f"路点 {i} 的驱动关节与模型不符")
            for name, value in pose.items():
                kind, low, high = drives[name]
                if not finite(value) or not low <= value <= high:
                    unit = "rad" if kind=="hinge" else "m"
                    raise ValueError(f"路点 {i} 的 {name} 超出范围 [{low:g}, {high:g}] {unit}")
            previous = t
        return self

    def document(self):
        self.validate()
        return {"format":LIMITED_FORMAT if self.limits else FORMAT, "time":"relative_s", "start":"current_drive_targets",
                **({"limits":self.limits} if self.limits else {}),
                **({"teaching_origin":self.origin} if self.origin else {}),
                "units":{"hinge":"rad","slide":"m"}, "model":self.model,"points":self.points}

    def timed(self,start):
        if not self.limits:
            return self.points
        times=[0.,*(t for t,_ in self.points)]
        poses=[start,*(p for _,p in self.points)]
        segments=timed_segments(times,poses,self.limits,self.model["timestep"])
        return [(s["end"],pose) for s,(_,pose) in zip(segments,self.points)]

    @classmethod
    def load(cls, path, expected):
        with Path(path).open("rb") as f:
            raw=f.read(8*1024*1024+1)
        if len(raw)>8*1024*1024:
            raise ValueError("路点文件超过 8 MiB")
        try:
            doc=json.loads(raw)
        except RecursionError as exc:
            raise ValueError("路点文件嵌套过深") from exc
        if (not isinstance(doc,dict) or doc.get("format") not in (FORMAT,LIMITED_FORMAT) or doc.get("time")!="relative_s"
                or doc.get("start")!="current_drive_targets" or doc.get("units")!={"hinge":"rad","slide":"m"}):
            raise ValueError("路点文件版本、单位或起点约定不符")
        if doc.get("model")!=expected:
            raise ValueError("此文件属于不同模型、基座、驱动关节或物理步长")
        if not isinstance(doc.get("points"),list):
            raise ValueError("路点列表无效")
        if (doc["format"]==LIMITED_FORMAT) != bool(doc.get("limits")):
            raise ValueError("路点版本与保存的速度限制不一致")
        return cls(expected,doc["points"],doc.get("limits",{}),doc.get("teaching_origin","")).validate(), sha256(raw).hexdigest()

    def save(self, path, previous_hash=None):
        path = Path(path)
        raw = (json.dumps(self.document(),ensure_ascii=False,indent=2,allow_nan=False)+"\n").encode("utf8")
        if path.exists() and (previous_hash is None or sha256(path.read_bytes()).hexdigest()!=previous_hash):
            raise FileExistsError("文件已存在或被其他程序修改，请另存为新文件名")
        atomic_write(path, raw)
        return sha256(raw).hexdigest()


class TargetCurve:
    """Target interpolation used by Session.schedule: piecewise cubic smoothstep."""
    def __init__(self, start, points):
        self.times = [0., *(t for t,_ in points)]
        self.poses = [start.copy(), *(pose.copy() for _,pose in points)]

    def value(self, name, t):
        if t<=0 or len(self.times)==1:
            return self.poses[0][name]
        if t>=self.times[-1]:
            return self.poses[-1][name]
        i=bisect_right(self.times,t)
        fraction=(t-self.times[i-1])/(self.times[i]-self.times[i-1])
        weight=fraction*fraction*(3-2*fraction)
        a,b=self.poses[i-1][name],self.poses[i][name]
        return a+(b-a)*weight


def to_si(model, keyframes):
    """将可编辑表格中的度和毫米转为轨迹接口使用的弧度和米。"""
    rows = []
    drives = model["drives"]
    for when, frame in keyframes:
        if not isinstance(frame, dict) or frame.keys() != drives.keys():
            raise ValueError("关键帧须列出模型的所有主动关节")
        pose = {}
        for name, value in frame.items():
            if not finite(value):
                raise ValueError(f"请为 {name} 填写数值")
            kind, low, high = drives[name]
            q = radians(value) if kind == "hinge" else value/1000
            # 度与弧度互转会造成末位舍入，尤其是恰在限位上的目标。
            if q < low and isclose(q, low, abs_tol=1e-12, rel_tol=1e-14):
                q = low
            if q > high and isclose(q, high, abs_tol=1e-12, rel_tol=1e-14):
                q = high
            pose[name] = q
        rows.append((when, pose))
    return Plan(model, rows).validate().points


def _teaching_script(plan):
    drives = plan.model["drives"]
    script = ['"""可编辑的示教路点。按 F5 从当前驱动目标过渡到首帧，再按表格运动。"""',
              "from studio.waypoints import check_model, to_si", "",
              "# 每行是 (到达时间，全部主动关节的目标)。第一行的时间留给入场。",
              "# 时间从脚本开始运动起累计，单位为秒。转轴填度，滑轨填毫米。",
              "KEYFRAMES = ["]
    for when, pose in plan.points:
        values = {n: round(degrees(v) if drives[n][0] == "hinge" else v*1000, 10) for n,v in pose.items()}
        script.append(f"    ({when!r}, {values!r}),")
    script.extend(["]", "", "# 下方记录提取来源、模型指纹和单位换算。修改动作只需编辑上表。",
                   f"ORIGIN = {plan.origin!r}", "MODEL = "+pformat(plan.model,width=86,sort_dicts=False),
                   "POINTS = to_si(MODEL, KEYFRAMES)", ""])
    return script


def export_script(project, plan):
    plan.validate()
    folder = (project.root/"scripts").resolve()
    if not folder.is_relative_to(project.root.resolve()):
        raise ValueError("脚本目录须位于工程内")
    folder.mkdir(parents=True,exist_ok=True)
    path = folder/("waypoints_"+uuid4().hex[:10]+".py")
    if plan.origin:
        script = _teaching_script(plan)
    else:
        script = ['"""关节路点。时间为相对仿真秒，旋转关节为 rad，移动关节为 m。"""',
                  "from studio.waypoints import check_model", "",
                  "# 从执行时的当前驱动目标平滑过渡到第一个路点。",
                  "MODEL = "+pformat(plan.model,width=86,sort_dicts=False), "",
                  "POINTS = ["]
        script.extend(f"    ({when!r}, {pose!r})," for when, pose in plan.points)
        script.extend(["]", ""])
    if plan.limits:
        script.extend(["LIMITS = "+pformat(plan.limits,width=86,sort_dicts=False),""])
    call="arm.trajectory(POINTS, limits=LIMITS)" if plan.limits else "arm.trajectory(POINTS)"
    script.extend(["check_model(arm, MODEL)", call,
                   "print('轨迹结束时的实际关节值', {n: j['value'] for n, j in arm.joints().items()})", ""])
    rel = path.relative_to(project.root).as_posix()
    with path.open("x",encoding="utf8") as f:
        try:
            f.write("\n".join(script))
        except BaseException:
            f.close()
            path.unlink(missing_ok=True)
            raise
    project.data["scripts"].append(rel)
    try:
        project.save()
    except BaseException:
        project.data["scripts"].remove(rel)
        path.unlink(missing_ok=True)
        raise
    return path
