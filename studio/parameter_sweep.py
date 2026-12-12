"""对显式选择的工程脚本运行独立、可复核的单参数仿真实验。"""
import argparse
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
from math import dist, isclose, isfinite
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Event
from time import sleep
from uuid import uuid4
from xml.etree import ElementTree as ET

from .control import Session
from .project import Project, atomic_write, local_file
from .scripting import ScriptRunner
from .script_pump import run_to_end
from .workbench_runs import analyze, read_segments

SCHEMA = "armstudio.parameter-sweep/v1"
IGNORE = {".git",".venv","__pycache__"}


@dataclass(frozen=True)
class Parameter:
    key: str
    title: str
    unit: str
    value: float


def _parameters(arm):
    project = arm.project
    root = ET.parse(local_file(project.root,project.data["robot"])).getroot()
    engine = arm.engine
    model = engine.model
    result = {}
    for node in root.findall("actuator/position"):
        name = node.get("joint")
        joint = engine._joints.get(name)
        if joint is None or joint.actuator is None:
            continue
        a = joint.actuator
        gain = float(model.actuator_gainprm[a,0])
        if (not isclose(-float(model.actuator_biasprm[a,1]),gain) or gain <= 0
                or not isclose(float(node.get("kp",1)),gain)):
            continue
        unit = "N·m/rad" if joint.kind == "hinge" else "N/m"
        key = "kp:"+name
        result[key] = Parameter(key, name+" · 位置增益 Kp",unit,gain)
    for obj in project.data["scene"]:
        if obj["kind"] != "block":
            continue
        name = obj["name"]
        for attr,label,unit,observed in (
                ("mass","质量","kg",model.body_mass[engine._objects[name]]),
                ("friction","滑动摩擦系数","1",model.geom_friction[model.geom(name).id,0])):
            if isclose(float(obj[attr]),float(observed),rel_tol=1e-12):
                key = attr+":"+name
                result[key] = Parameter(key,name+" · "+label,unit,float(observed))
    return result


def parameters(project):
    with Session(project) as arm:
        return _parameters(arm)


def _set_parameter(project, key, value):
    kind,name = key.split(":",1)
    if kind=="kp":
        path = local_file(project.root,project.data["robot"])
        tree = ET.parse(path)
        nodes = [n for n in tree.findall("actuator/position") if n.get("joint")==name]
        if len(nodes)!=1:
            raise ValueError(f"找不到唯一的直接位置驱动 {name}")
        nodes[0].set("kp",repr(value))
        tree.write(path,encoding="utf-8",xml_declaration=True)
    else:
        obj = next(o for o in project.data["scene"] if o["kind"]=="block" and o["name"]==name)
        obj[kind] = value
        project.save()


def _values(values, key):
    if len(values)<2:
        raise ValueError("参数扫描至少需要两个显式数值")
    result = []
    for item in values:
        if type(item) not in (int,float) or not isfinite(item):
            raise ValueError("所有试验值须为有限数")
        if item<0 or (not key.startswith("friction:") and item==0):
            raise ValueError("质量和 Kp 须大于零，滑动摩擦系数须为非负数")
        result.append(float(item))
    return result


def _cancel(stop):
    if stop is not None and stop.is_set():
        raise InterruptedError("已取消参数扫描")


def _excluded(rel):
    return (any(part in IGNORE for part in rel.parts) or rel.parts[0] in ("runs","experiments")
            or rel.parts[:2] in (("firmware","builds"),("firmware","logs")) or rel.suffix in (".pyc",".pyo"))


def _copy_inputs(source, dest, stop):
    source=Path(source).resolve()
    # 源快照含脚本的本地模块和用户数据。拒绝指向快照外的软链接与 Windows 联接，
    # 避免实验副本通过重解析目录重新指回活动工程。
    digest = hashlib.sha256()
    def folder(src, target):
        _cancel(stop)
        target.mkdir()
        for path in sorted(src.iterdir()):
            rel = path.relative_to(source)
            if _excluded(rel):
                continue
            if path.is_symlink() or path.resolve() != source.joinpath(rel):
                raise ValueError(f"工程包含无法独立复制的链接 {rel}，请使用普通项目文件")
            _cancel(stop)
            if path.is_dir():
                folder(path,target/path.name)
            elif path.is_file():
                file_hash = hashlib.sha256()
                with path.open("rb") as reader,(target/path.name).open("xb") as out:
                    while block := reader.read(1024*1024):
                        _cancel(stop)
                        file_hash.update(block)
                        out.write(block)
                name = rel.as_posix().encode("utf8")
                digest.update(len(name).to_bytes(4,"big")+name+file_hash.digest())
    folder(source,dest)
    return digest.hexdigest()


def _digest(path):
    with path.open("rb") as stream:
        sha = hashlib.sha256()
        while chunk := stream.read(1024*1024):
            sha.update(chunk)
    return sha.hexdigest()


def _write(path, data):
    content = (json.dumps(data,ensure_ascii=False,allow_nan=False,indent=2)+"\n").encode("utf8")
    for attempt in range(8):
        try:
            atomic_write(path,content)
            return
        except PermissionError as exc:
            # An independent reader on Windows may open the current JSON without FILE_SHARE_DELETE.
            if getattr(exc,"winerror",None) not in (5,32) or attempt==7:
                raise
            sleep(.01*(attempt+1))


def read_experiment(path):
    path = Path(path).resolve()
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if (not isinstance(data,dict) or data.get("schema") != SCHEMA or not isinstance(data.get("trials"),list)
            or not isinstance(data.get("parameter"),dict)):
        raise ValueError("请选择 ArmStudio 参数扫描 manifest.json")
    for trial in data["trials"]:
        if not isinstance(trial,dict) or not {"index","value","status"} <= trial.keys():
            raise ValueError("实验文件缺少试次编号、数值或状态")
        if trial.get("log"):
            local_file(path.parent,trial["log"])
    return data


def _record_trial(arm, script, stop):
    runner = ScriptRunner(arm,lambda text:None)
    reason = ""
    try:
        runner.start(script,command_clock=True)
        run_to_end(runner,lambda:_cancel(stop))
        reason = runner.last_result or "脚本没有结束消息"
    except InterruptedError:
        runner.stop()
        reason = "已取消参数扫描"
    except Exception as exc:
        reason=f"脚本启动或运行出错 · {exc}"
    finally:
        if runner.active:
            runner.stop()
    return runner.last_record,reason


def _publish(log, destination, trial):
    target = destination/f"trial-{trial:03d}.jsonl"
    with log.open(encoding="utf8") as stream:
        header = json.loads(stream.readline())
    archive = header["motion"]["archive"]
    source = local_file(log.parent,archive)
    expected = header["motion"]["sha256"]
    if archive != f"models/{expected}.zip" or _digest(source)!=expected:
        raise ValueError("试次归档的路径或 SHA-256 核对失败")
    model = destination/archive
    model.parent.mkdir(exist_ok=True)
    if not model.exists():
        shutil.copyfile(source,model)
    elif _digest(model)!=expected:
        raise ValueError("实验中已有同名损坏的模型归档")
    if start:=header.get("initial_state"):
        from .checkpoint import read_start, starting_file
        raw=read_start(log,start)
        initial=starting_file(target,start["sha256"])
        if not initial.is_file() or initial.read_bytes()!=raw:
            atomic_write(initial,raw)
    with TemporaryDirectory(dir=destination) as directory:
        staging=Path(directory)/target.name
        _copy_events(log,target,staging,trial)
        staging.replace(target)
    recordings = log.parent/"recordings"
    if recordings.is_dir():
        shutil.copytree(recordings,destination.parent/"recordings"/f"trial-{trial:03d}")
    images = log.parent/"images"
    if images.is_dir():
        shutil.copytree(images,destination.parent/"images"/f"trial-{trial:03d}")
    return target, expected


def _copy_events(log,target,staging,trial):
    from . import run_inputs
    copied=set()
    with log.open("rb") as source_log, staging.open("xb") as published:
        for line in source_log:
            if any(tag in line for tag in (b'"script_source"',b'"camera_recording"',b'"project_input"')):
                event = json.loads(line)
                if event.get("event")=="project_input":
                    run_inputs.check_row(event)
                    key=(event["sha256"],event["bytes"])
                    if key not in copied:
                        raw=run_inputs.read_version(log,event)
                        run_inputs.store_bytes(target,event["sha256"],raw)
                        copied.add(key)
                if event.get("event") == "script_source" and event.get("sha256"):
                    from . import run_sources
                    raw=run_sources.read(log,event)
                    run_sources.store(target,event["path"],event["source_state"],raw,None)
                if event.get("event") == "camera_recording":
                    relative = Path(event["index"]).relative_to("recordings")
                    event["index"] = (Path("recordings")/f"trial-{trial:03d}"/relative).as_posix()
                    event["root"] = "experiment"
                    line = (json.dumps(event,ensure_ascii=False)+"\n").encode("utf8")
            published.write(line)


def _summarize(path, name, free_objects, stop, channel=None):
    sections = read_segments(path,stop)
    _cancel(stop)
    i,section = next((i,s) for i,s in reversed(list(enumerate(sections))) if s.samples)
    initial,final = section.samples[0],section.samples[-1]
    objects = {}
    for key,pos in (initial.get("objects") or {}).items():
        if key in free_objects and key in (final.get("objects") or {}):
            objects[key] = 1000*dist(pos,final["objects"][key])
    metrics=dict(segment=i,samples=len(section.samples),start=initial["time"],end=final["time"],object_displacement_mm=objects)
    if name:
        result=analyze(section,name,cancelled=stop)
        metrics.update(joint=name,unit=result.unit,rms=result.rms,peak=result.peak,end_error=result.points[-1]["error"])
    summary={"metrics":metrics}
    if channel:
        from .sweep_measurements import summarize
        summary["measurement_segments"]=summarize(sections,channel,stop.is_set if stop is not None else lambda:False)
    return summary


def run_sweep(project, script, parameter, values, metric=None, *, measurement=None, stop=None, notify=None):
    """普通 Python 的权限与主编辑器相同。返回新的实验 manifest 路径。"""
    project = Project.open(project.root)
    src = local_file(project.root,script)
    relative = src.relative_to(project.root.resolve())
    if src.suffix.lower()!=".py" or _excluded(relative):
        raise ValueError("请选择工程输入目录中的 .py 文件；生成记录和缓存不在输入快照内")
    values = _values(values,parameter)
    if measurement is not None:
        from .experiment_signals import label
        measurement=label(measurement)
    _cancel(stop)
    with Session(project) as baseline:
        choices = _parameters(baseline)
        if parameter not in choices or (metric is not None and baseline.joints().get(metric,{}).get("target") is None) or not (metric or measurement):
            raise ValueError("请选择当前模型实际支持的参数与具备目标反馈的主动关节")
        param = choices[parameter]
        initial_qpos = baseline.engine.model.qpos0.tolist()
    root = project.root/"experiments"
    if root.resolve()!=project.root.resolve()/"experiments":
        raise ValueError("实验目录必须位于当前工程内")
    root.mkdir(exist_ok=True)
    folder = root/(datetime.now().strftime("%Y%m%d-%H%M%S-")+uuid4().hex[:10])
    folder.mkdir()
    path = folder/"manifest.json"
    (folder/"runs").mkdir()
    data = dict(schema=SCHEMA,project=project.data["name"],script=relative.as_posix(),
                parameter=asdict(param),metric=metric,status="running",trials=[
                    dict(index=i,value=value,status="pending") for i,value in enumerate(values,1)])
    if measurement:
        data["measurement_channel"]=measurement
    def report():
        _write(path,data)
        if notify:
            notify(path,deepcopy(data))
    report()
    try:
        snapshot = folder/"source"
        data["source_sha256"] = _copy_inputs(project.root,snapshot,stop)
        frozen = Project.open(snapshot)
        with Session(frozen) as test:
            if _parameters(test).get(parameter)!=param or initial_qpos!=test.engine.model.qpos0.tolist():
                raise ValueError("建立输入快照期间模型已改变，请重试")
        data["script_sha256"] = _digest(local_file(snapshot,data["script"]))
        data["initial_qpos"] = initial_qpos
        data["timestep"] = frozen.data["timestep"]
        for trial in data["trials"]:
            _cancel(stop)
            trial["status"]="running"
            report()
            try:
                with TemporaryDirectory(prefix="armstudio-sweep-") as directory:
                    work = Path(directory)/"project"
                    if _copy_inputs(snapshot,work,stop)!=data["source_sha256"]:
                        raise ValueError("实验输入快照已改变，请重新建立实验")
                    clone = Project.open(work)
                    _set_parameter(clone,parameter,trial["value"])
                    with Session(clone) as arm:
                        resolved = _parameters(arm).get(parameter)
                        if (resolved is None or not isclose(resolved.value,trial["value"],rel_tol=1e-12)
                                or arm.engine.data.qpos.tolist()!=initial_qpos):
                            raise ValueError("编译模型参数或复位姿态与试验设计不符")
                        log,reason = _record_trial(arm,local_file(work,data["script"]),stop)
                        if log is None or not log.is_file():
                            raise ValueError(reason)
                    log,sha = _publish(log,folder/"runs",trial["index"])
                    trial.update(log=log.relative_to(folder).as_posix(),model_sha256=sha,reason=reason)
                    if reason=="已取消参数扫描":
                        raise InterruptedError(reason)
                    blocks = {o["name"] for o in clone.data["scene"] if o["kind"]=="block"}
                    trial.update(_summarize(log,metric,blocks,stop,measurement))
                    trial["status"]="success" if reason=="脚本完成" else "failed"
                    if trial["status"]=="failed":
                        with log.open(encoding="utf8") as stream:
                            for line in stream:
                                row=json.loads(line)
                                if row.get("event")=="exception":
                                    trial["reason"]=row["traceback"].strip().splitlines()[-1]
            except InterruptedError:
                trial["status"]="cancelled"
                raise
            except Exception as exc:
                trial.update(status="failed",reason=f"{type(exc).__name__} · {exc}")
            report()
        data["status"]="completed" if all(t["status"]=="success" for t in data["trials"]) else "completed_with_errors"
    except InterruptedError:
        data["status"]="cancelled"
    except Exception as exc:
        data.update(status="failed",reason=str(exc))
    finally:
        for trial in data["trials"]:
            if trial["status"]=="pending":
                trial["status"]="skipped"
        if measurement:
            from .sweep_measurements import export
            export(folder/"measurements.csv",data)
        report()
    return path


def main():
    parser = argparse.ArgumentParser(description="工程脚本单参数仿真扫描")
    parser.add_argument("project", type=Path)
    parser.add_argument("--list", action="store_true",help="列出编译后可扫描的参数")
    parser.add_argument("--script")
    parser.add_argument("--parameter")
    parser.add_argument("--values", nargs="+",type=float)
    parser.add_argument("--metric",help="需要统计跟踪误差的关节名")
    parser.add_argument("--measure",help="按复位段统计 arm.measure 的具名通道，写入 measurements.csv")
    args = parser.parse_args()
    project = Project.open(args.project)
    if args.list:
        print(json.dumps([asdict(p) for p in parameters(project).values()],ensure_ascii=False,indent=2))
        return 0
    if not all((args.script,args.parameter,args.values,args.metric or args.measure)):
        parser.error("须指定 --script、--parameter、--values，并选择 --metric 关节或 --measure 脚本测量")
    import signal
    stop = Event()
    signal.signal(signal.SIGINT,lambda *_:stop.set())
    path = run_sweep(project,args.script,args.parameter,args.values,args.metric,measurement=args.measure,stop=stop)
    print(path)
    return 0 if read_experiment(path)["status"]=="completed" else 1


if __name__=="__main__":
    raise SystemExit(main())
