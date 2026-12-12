"""Compare the same source frames in the three-block 2-D sandbox and the B125 MuJoCo workbench."""
import argparse
import csv
import json
from math import degrees, isfinite
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp
from time import monotonic, sleep
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
SIDES = ("2d", "3d")
SCHEMA = "armstudio.pad-feedback/v1"


class StartupStopped(Exception):
    """The caller asked to close before both receivers could start recording."""


def result_file(path, folder):
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    folder = folder.resolve()
    payload = dict(folder=str(folder), summary=str(folder/"summary.json"))
    try:
        with temp.open("x", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _legacy_workspace(template):
    """Old portable cores predate studio.example_workspace and the example catalogue."""
    from PySide6.QtCore import QStandardPaths
    from studio.project import Project
    override = os.environ.get("ARMSTUDIO_SETTINGS_DIR")
    profile = Path(override).expanduser() if override else Path(
        QStandardPaths.writableLocation(QStandardPaths.GenericDataLocation))/"ArmStudio"
    dest = (profile/"example-projects"/template.name).resolve()
    if dest.is_relative_to(ROOT.resolve()):
        raise ValueError("个人 V1 工程目录位于安装目录内，请检查 ARMSTUDIO_SETTINGS_DIR")
    if not (dest/"project.json").is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=dest.parent) as tmp:
            stage = Path(tmp)/"project"
            shutil.copytree(template, stage, copy_function=shutil.copyfile,
                            ignore=shutil.ignore_patterns("runs", "recordings", "experiments", "__pycache__", ".venv", ".git"))
            Project.open(stage)
            try:
                stage.rename(dest)
            except OSError:
                if not (dest/"project.json").is_file():
                    raise
    return dest/"project.json"


def comparison_paths(project, out):
    if project is None:
        project = ROOT/"examples/V1_B125"
        if (ROOT/"portable-manifest.json").is_file():
            try:
                from studio.example_workspace import ensure_example_workspace
            except ModuleNotFoundError as exc:
                if exc.name != "studio.example_workspace":
                    raise
                project = _legacy_workspace(project)
            else:
                project = ensure_example_workspace(project, install=ROOT)
    project = Path(project).resolve()
    folder = project.parent if project.name == "project.json" else project
    return project, Path(out).resolve() if out is not None else folder/"runs/pad-compare"


def records(path):
    with path.open(encoding="utf8") as stream:
        header = json.loads(next(stream))
        if header.get("schema") != SCHEMA:
            raise ValueError(f"反馈版本不匹配：{path}")
        rows = [json.loads(line) for line in stream if line.strip()]
    if not rows or rows[-1]["event"] != "closed":
        raise ValueError(f"记录未正常收尾，请检查 {path}")
    return header, rows[:-1], rows[-1]["dropped"]


def values_deg(row, unit):
    return [degrees(x) if unit == "rad" else x for n in ("J1","J2") for x in row["joints"][n]]


def summarize(folder, write=False):
    report = {"schema": SCHEMA, "receivers": {}}
    per_side = []
    for side in SIDES:
        header, rows, drops = records(folder/f"{side}.jsonl")
        frames = {}
        for row in rows:
            src = row["source"]
            if src:
                key = (src["session"], src["seq"], src["mono_ns"])
                frames.setdefault(key, row)
        if not rows:
            raise ValueError(f"{side} 未得到仿真状态")
        unit = header["unit"]
        report["receivers"][side] = dict(header=header, samples=len(rows), distinct_frames=len(frames),
            dropped=drops, phases=sorted({r["phase"] for r in rows}),
            terminal_status=list(dict.fromkeys(r["reason"] for r in rows if r["phase"]=="off")),
            sim_s=rows[-1]["sim_s"], final_target_value_deg=values_deg(rows[-1], unit),
            max_target_value_error_deg=max(max(abs(v-w) for v,w in zip(a[::2],a[1::2]))
                                         for a in (values_deg(r,unit) for r in rows)))
        per_side.append(frames)
    first, second = per_side
    shared = first.keys() & second.keys()
    common = sorted(k for k in shared if first[k]["source"] == second[k]["source"])
    report.update(common_frames=len(common), only_2d=len(first.keys()-second.keys()), only_3d=len(second.keys()-first.keys()),
                  conflicting_frames=len(shared)-len(common),
                  common_enabled_frames=sum(first[k]["source"]["enable"] for k in common),
                  common_active_frames=sum(first[k]["phase"] == second[k]["phase"] == "active" for k in common),
                  source_sessions=sorted({k[0] for table in per_side for k in table}),
                  peak_same_frame_observation_skew_ms=max((abs(first[k]["mono_ns"]-second[k]["mono_ns"])/1e6
                                                         for k in common), default=None))
    if write:
        (folder/"summary.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
        with (folder/"paired.csv").open("w",newline="",encoding="utf-8-sig") as stream:
            csvout=csv.writer(stream)
            fields=["session","frame","source_ns","LX","LY","enable"]
            metrics=["phase","observed_age_ms","sim_s","J1_target_deg","J1_feedback_deg","J2_target_deg","J2_feedback_deg"]
            csvout.writerow(fields+[side+"_"+v for side in SIDES for v in metrics])
            for key in common:
                src = first[key]["source"]
                row = [*key,src["axes"].get("LX",0.),src["axes"].get("LY",0.),src["enable"]]
                for side,table in zip(SIDES,per_side):
                    observed = table[key]
                    row.extend([observed["phase"],(observed["mono_ns"]-key[2])/1e6,observed["sim_s"],
                                *values_deg(observed,report["receivers"][side]["header"]["unit"])])
                csvout.writerow(row)
    return report


def last_sample(path):
    # Read at most the last few rows, even after a long session; tolerate an unfinished line.
    try:
        with path.open("rb") as stream:
            stream.seek(max(0,stream.seek(0,2)-8192))
            tail=stream.read()
        for line in reversed(tail.split(b"\n")[:-1]):
            try:
                row=json.loads(line)
            except ValueError:
                continue
            if row.get("event")=="sample":
                return row
    except (FileNotFoundError,PermissionError):
        pass
    return None


def show_latest(folder):
    text=[]
    for side,unit in zip(SIDES,("deg","rad")):
        row=last_sample(folder/f"{side}.jsonl")
        if not row:
            continue
        seq=row["source"]["seq"] if row["source"] else "—"
        angles=values_deg(row,unit)
        text.append(f"{side.upper()} #{seq} {row['phase']} J1 {angles[0]:+.1f}/{angles[1]:+.1f}° J2 {angles[2]:+.1f}/{angles[3]:+.1f}°")
    if text:
        print("   ".join(text),flush=True)


def run(args):
    stop_file = getattr(args, "stop_file", None)
    def stopping():
        return stop_file is not None and stop_file.is_file()
    if stopping():
        raise StartupStopped
    addon=ROOT/"sandbox-addon"
    bundled=args.sandbox is None and (addon/"launch.py").is_file()
    sandbox=(args.sandbox or (addon/"sandbox" if bundled else ROOT.parent/"状态机/block_sandbox")).resolve()
    old_python=(args.sandbox_python or (Path(sys.executable) if bundled else sandbox/".venv/Scripts/python.exe")).resolve()
    if not old_python.is_file() or not (sandbox/"main.py").is_file():
        raise ValueError("找不到旧二维工程或其环境；请用 --sandbox 和 --sandbox-python 指定")
    trace=ROOT/"studio/gamepad_trace.py"
    if bundled and not trace.is_file():
        trace=addon/"compat/studio/gamepad_trace.py"
    if not (sandbox/"gamepad_trace.py").is_file() or trace.read_text(encoding="utf8")!=(sandbox/"gamepad_trace.py").read_text(encoding="utf8"):
        raise ValueError("二维工程缺少匹配的反馈模块，请同步 gamepad_trace.py")
    project, out = comparison_paths(args.project, args.out)
    out.mkdir(parents=True,exist_ok=True)
    folder=Path(mkdtemp(prefix="pad-",dir=out)).resolve()
    external=args.input is not None
    source=args.input.resolve() if external else folder/"input.json"
    logs=[]
    children=[]

    def launch(name,command,cwd,stdin=None):
        log=(folder/f"{name}.log").open("xb")
        logs.append(log)
        child=subprocess.Popen(command,cwd=cwd,stdin=stdin,stdout=log,stderr=subprocess.STDOUT)
        children.append(child)
        return child

    print(f"三维工程 {project}\n记录目录 {folder}\n请保持二维窗口在前台。Esc 结束。显示为目标/反馈，单位度。",flush=True)
    publisher=None
    a=b=None
    try:
        # Start the 3-D receiver offscreen so it cannot take focus from pygame.
        receiver=[sys.executable,str(addon/"launch.py"),"receiver"] if bundled else [sys.executable,"-m","studio.gamepad_compare"]
        sandbox_cmd=[str(old_python),"-u",str(addon/"launch.py"),"sandbox"] if bundled else [str(old_python),"-u",str(sandbox/"main.py")]
        b=launch("3d",[*receiver,str(project),str(source),str(folder)],ROOT)
        if stopping():
            raise StartupStopped
        a=launch("2d",[*sandbox_cmd,"--three","--gamepad-json",str(source),"--compare-pad",str(folder)],sandbox)
        end=monotonic()+50
        while not all((folder/f"{side}.jsonl").exists() for side in SIDES):
            if stopping():
                raise StartupStopped
            if any(c.poll() is not None for c in (a,b)) or monotonic()>end:
                raise RuntimeError(f"接收端启动失败或超时，请检查 {folder} 中的日志")
            sleep(.05)
        if not external and not stopping():
            publisher=launch("publisher",[sys.executable,"-I","-S",str(ROOT/"studio/gamepad_tape.py"),str(args.take.resolve()),str(source),"--lead","3","--stdio"],ROOT,subprocess.PIPE)
        deadline=monotonic()+args.seconds
        while not stopping() and monotonic()<deadline and a.poll() is None and b.poll() is None:
            if not external and publisher.poll() not in (0,None):
                raise RuntimeError(f"发布器失败，请检查 {folder/'publisher.log'}")
            show_latest(folder)
            sleep(.25)
    except KeyboardInterrupt:
        print("结束本次联调，正在保存接收记录。",flush=True)
    finally:
        (folder/"STOP").touch()
        if publisher and publisher.stdin:
            try:
                if publisher.poll() is None:
                    publisher.stdin.write(b"stop\n")
                publisher.stdin.close()
            except OSError:
                pass
        for c in children:
            try:
                c.wait(timeout=3)
            except subprocess.TimeoutExpired:
                c.terminate()
                c.wait(timeout=3)
        for log in logs:
            log.close()
    if not a or not b or a.returncode or b.returncode:
        raise RuntimeError(f"接收端退出异常，详见 {folder}")
    return folder,summarize(folder,write=True)


def main():
    cli=argparse.ArgumentParser(description="二维三块场景与一代 B125 同源手柄联调，默认回放键盘模拟手柄")
    src=cli.add_mutually_exclusive_group()
    src.add_argument("--input",type=Path,help="采用现有发布器持续更新的本机 JSON")
    src.add_argument("--take",type=Path,default=ROOT/"examples/bench/input/recordings/keyboard-demo.pad.json",help="改用指定的手柄录像")
    cli.add_argument("--sandbox",type=Path,help="指定外部二维工程；默认优先使用便携附包")
    cli.add_argument("--sandbox-python",type=Path,help="旧二维工程所用的 Python")
    cli.add_argument("--project",type=Path,help="指定 J1/J2 工程；便携版默认使用个人 V1 示例")
    cli.add_argument("--seconds",type=float,default=30.,help="接收端都就绪后的最长运行秒数，1 至 300")
    cli.add_argument("--out",type=Path,help="记录父目录，默认使用所选工程的 runs/pad-compare")
    cli.add_argument("--inspect",type=Path,help="重新汇总此前的记录目录")
    cli.add_argument("--stop-file",type=Path,help="出现此文件时停止两个接收端并收尾")
    cli.add_argument("--result-file",type=Path,help="新联调正常汇总后原子写入其记录目录及摘要路径")
    args=cli.parse_args()
    if not isfinite(args.seconds) or not 1<=args.seconds<=300:
        cli.error("--seconds 须在 1 至 300 之间")
    if args.inspect:
        folder=args.inspect
        result=summarize(folder)
    else:
        try:
            folder,result=run(args)
        except StartupStopped:
            print("已在接收端就绪前停止联调。",flush=True)
            return
        if args.result_file is not None:
            result_file(args.result_file,folder)
    print(f"同源同序号帧 {result['common_frames']}，双侧同时使能 {result['common_active_frames']}。结果 {folder}")
    if result["common_enabled_frames"] and not result["common_active_frames"]:
        print("已收到按住使能的帧，但两侧未同时接管。请查看 phases 列；二维窗口需保持前台，双方先松开使能并回中。")


if __name__=="__main__":
    main()
