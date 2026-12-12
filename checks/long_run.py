"""真实十分钟仿真与长记录的桌面读取基准。日志和模型仅写到指定的临时目录。"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
import csv
import gc
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter as monotonic, sleep

import numpy as np
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.control import Session
from studio.project import Project
from studio.scripting import ScriptRunner
from studio.workbench_replay import MotionReplayWindow
from studio.workbench_runs import RunAnalysisWindow, write_csv

SCRIPT='''for cycle in range(120):
    arm.trajectory([(1.0, {"shoulder": 0.45, "elbow": 0.0})])
    arm.wait(1.5)
    arm.trajectory([(1.0, {"shoulder": 0.0, "elbow": 0.0})])
    # 以绝对时刻对齐循环末步。中点阈值避免十进制秒的累加误差多跨一格 2 ms。
    arm.wait(max(0,5.0*(cycle+1)-arm.state()["time"]-0.001))
'''


def generate(folder):
    project=Project.open(ROOT/"examples/bench").save_as(folder/"bench")
    script=project.root/"scripts/十分钟往返.py"
    script.write_text(SCRIPT,encoding="utf8")
    began=monotonic()
    steps=0
    with Session(project) as arm:
        dt=arm.dt
        output=[]
        runner=ScriptRunner(arm,output.append)
        runner.start(script,command_clock=True)
        try:
            while runner.active:
                runner.poll()
                if runner.active and runner.until is not None:
                    runner.advance_clock(64)
                elif runner.active:
                    runner.pipe.poll(.002)
            assert arm.status!="error" and not runner.last_failure,output[-3:]
            steps=round(arm.clock/dt)
        finally:
            if runner.active:
                runner.stop()
    clock,samples,pair_frames,changes=0,0,{},0
    before=None
    with runner.last_record.open(encoding="utf8") as stream:
        for line in stream:
            row=json.loads(line)
            if row["event"]=="sample":
                clock=row["t"]
                samples+=1
                pairs={tuple(sorted((c["a"],c["b"]))) for c in row["contacts"]}
                changes+=int(before is not None and pairs!=before)
                before=pairs
                for pair in pairs:
                    key=" / ".join(pair)
                    pair_frames[key]=pair_frames.get(key,0)+1
    assert steps==round(600/dt) and abs(clock-600)<dt and changes>0 and any("paddle" in k for k in pair_frames)
    return dict(log=runner.last_record.relative_to(folder).as_posix(),sim_s=clock,dt_s=dt,physics_steps=steps,
                bytes=runner.last_record.stat().st_size,samples=samples,contact_pair_frames=pair_frames,
                contact_set_changes=changes,generation_wall_s=round(monotonic()-began,3))


def memory():
    class Counts(ct.Structure):
        _fields_=[("cb",wt.DWORD),("faults",wt.DWORD)]+[(n,ct.c_size_t) for n in
                  ("peak","current","paged_peak","paged","nonpaged_peak","nonpaged","commit","commit_peak")]
    psapi=ct.WinDLL("psapi")
    psapi.GetProcessMemoryInfo.argtypes=[wt.HANDLE,ct.POINTER(Counts),wt.DWORD]
    row=Counts()
    row.cb=ct.sizeof(row)
    if not psapi.GetProcessMemoryInfo(wt.HANDLE(-1),ct.byref(row),row.cb):
        raise ct.WinError()
    return dict(working_set_mib=round(row.current/1048576,2),peak_working_set_mib=round(row.peak/1048576,2))


def wait(app,predicate,limit=90):
    start=monotonic()
    while not predicate():
        if monotonic()-start>limit:
            raise TimeoutError("等待长记录窗口超时")
        app.processEvents()
        sleep(.002)
    app.processEvents()


def measure(folder,kind,control,observe):
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    held=json.loads((folder/"fixture.json").read_bytes())
    path=folder/held["log"]
    if control:
        original=path
        path=original.with_name("first-second-control.jsonl")
        if not path.exists():
            with original.open("rb") as src,path.open("xb") as dst:
                for line in src:
                    if json.loads(line)["t"]>1.0:
                        break
                    dst.write(line)
    small=ROOT/"assets/motion/r2-grip/transfer.jsonl"
    with TemporaryDirectory(prefix="长记录 查看器 ") as scratch:
        project=Project.open(ROOT/"examples/bench").save_as(Path(scratch)/"查看工程")
        def new():
            window=(RunAnalysisWindow(project) if kind=="analysis" else MotionReplayWindow(project))
            window.resize(1000,680)
            window.show()
            app.processEvents()
            return window
        w=new()
        pulse=[]
        timer=C.QTimer(interval=10)
        timer.setTimerType(C.Qt.TimerType.PreciseTimer)
        timer.timeout.connect(lambda:pulse.append(monotonic()))
        timer.start()
        baseline=memory()
        start=monotonic()
        pulse.append(start)
        w.load(path)
        wait(app,lambda:w.loader is None)
        if kind=="replay":
            wait(app,lambda:w.replay is not None and not w.viewport.image.isNull())
            w.viewport.repaint()
        else:
            assert w.analysis is not None,w.metrics.text()
            w.plot.repaint()
        ready=monotonic()
        pulse.append(ready)
        timer.stop()
        at_ready=memory()
        if control:
            rows=len(w.analysis.points) if kind=="analysis" else len(w.times)
            assert rows>1
            w.close()
            return dict(mode=kind,prefix_s=1.0,rows=rows,bytes=path.stat().st_size,
                        open_to_first_paint_s=round(ready-start,3),before_load=baseline,first_ready=at_ready)
        durations=[]
        selected=[]
        positions=np.random.default_rng(21).uniform(.01,.99,32)
        for fraction in positions:
            began=monotonic()
            if kind=="analysis":
                area=w.plot.plot_rect()
                point=C.QPoint(round(area.left()+fraction*area.width()),round(area.center().y()))
                QTest.mouseClick(w.plot,C.Qt.MouseButton.LeftButton,pos=point)
                w.plot.repaint()
                selected.append(w.selected)
            else:
                w.slider.setValue(round(fraction*w.slider.maximum()))
                w._tick()
                w.viewport.repaint()
                selected.append(w.index)
            app.processEvents()
            durations.append(1000*(monotonic()-began))
        if kind=="analysis":
            csv_path=Path(scratch)/"长记录.csv"
            write_csv(csv_path,w.analysis,w.segment.currentIndex()+1)
            joint=w.analysis.joint
            with csv_path.open(encoding="utf-8-sig",newline="") as stream,path.open(encoding="utf8") as raw:
                exported=0
                csv_samples=(r for r in csv.DictReader(stream) if r["record"]=="sample")
                data_samples=(r for line in raw if (r:=json.loads(line))["event"]=="sample")
                for stored,observed in zip(csv_samples,data_samples,strict=True):
                    assert abs(float(stored["time_s"])-observed["t"])<1e-8
                    assert abs(float(stored["target"])-np.degrees(observed["joints"][joint]["target"]))<1e-8
                    assert abs(float(stored["feedback"])-np.degrees(observed["joints"][joint]["value"]))<1e-8
                    exported+=1
            assert exported==len(w.analysis.points)==held["samples"]
            assert w.view_sample.isEnabled()
            total=exported
        else:
            total=len(w.times)
            assert held["samples"]-1<=total<=held["samples"]
            assert abs(w.replay.state()["t"]-w.times[w.index])<1e-8
        assert len(set(selected))>28
        w.close()
        w.deleteLater()
        del w
        C.QCoreApplication.sendPostedEvents(None,C.QEvent.Type.DeferredDelete)
        gc.collect()
        cancel=new()
        cancel.load(path)
        QTest.qWait(35)
        assert cancel.loader is not None
        cancel_start=monotonic()
        cancel.close()
        wait(app,lambda:not cancel.isVisible())
        cancel_ms=1000*(monotonic()-cancel_start)
        swap=new()
        swap.load(path)
        QTest.qWait(35)
        assert swap.loader is not None
        swap_start=monotonic()
        swap.load(small)
        swap.load(path)
        swap.load(small)
        wait(app,lambda:swap.loader is None)
        swap_ms=1000*(monotonic()-swap_start)
        changed=swap.path==small.resolve()
        if not observe:
            assert changed,"读取中最后选择的记录未显示"
        swap.close()
        return dict(mode=kind,open_to_first_paint_s=round(ready-start,3),max_gui_timer_gap_ms=round(max(np.diff(pulse))*1000,2),
                    before_load=baseline,first_ready=at_ready,session_peak_mib=memory()["peak_working_set_mib"],
                    raw_rows=total,drag_count=len(durations),drag_p50_ms=round(float(np.percentile(durations,50)),2),
                    drag_p95_ms=round(float(np.percentile(durations,95)),2),drag_max_ms=round(max(durations),2),
                    cancel_ms=round(cancel_ms,2),switch_during_load_s=round(swap_ms/1000,3),switch_loaded_new_file=changed)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode",choices=("generate","analysis","replay"))
    cli.add_argument("folder",type=Path)
    cli.add_argument("--report",type=Path)
    cli.add_argument("--control",action="store_true",help="仅用真实记录的首秒作为内存/首次显示对照")
    cli.add_argument("--observe",action="store_true",help="历史版本可记录忽略换文件请求的结果")
    args=cli.parse_args()
    folder=args.folder.resolve()
    if args.mode=="generate":
        if folder.is_relative_to(ROOT):
            raise SystemExit("请使用仓库外的新目录存放十分钟记录")
        folder.mkdir(parents=True,exist_ok=True)
        if any(folder.iterdir()):
            raise SystemExit("请使用空目录，保留已有记录")
        data=generate(folder)
        (folder/"fixture.json").write_text(json.dumps(data,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
    else:
        data=measure(folder,args.mode,args.control,args.observe)
    content=json.dumps(data,indent=2,ensure_ascii=False)
    if args.report:
        args.report.write_text(content+"\n",encoding="utf8")
    print(content)
