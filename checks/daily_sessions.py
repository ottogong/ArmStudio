"""从固定 Git 归档启动两个独立 Windows 会话，检查输入、试走、示教和 F5 的交接。"""
import argparse
from contextlib import ExitStack
import ctypes as ct
from ctypes import wintypes as wt
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import quantiles
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import perf_counter as clock, sleep
import traceback
from zipfile import ZipFile

HERE = Path(__file__).resolve()


def put(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), "utf8")
    os.replace(tmp, path)


def read(path):
    for attempt in range(5):
        try:
            return json.loads(path.read_bytes())
        except PermissionError:
            if attempt == 4:
                raise
            sleep(.003)


def timing(values):
    return dict(samples=len(values), p95_ms=round(1000*quantiles(values, n=20, method="inclusive")[-1], 2),
                max_ms=round(1000*max(values), 2)) if len(values) > 1 else dict(samples=len(values))


def worker(root, folder, model):
    sys.path.insert(0, str(root))
    from math import radians
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from PySide6.QtTest import QTest
    from studio.project import Project
    from studio import ui
    from studio.workbench_teach import TeachExportDialog
    assert Path(ui.__file__).resolve().is_relative_to(root)
    app = W.QApplication([])
    project = Project.open(root/"examples"/model).save_as(folder/"个人工程")
    high = 1/project.data["timestep"]
    project.data["sensors"] = [dict(name=n+"_"+kind, joint=n, kind=kind, rate_hz=high)
                               for n in ("J1", "J2") for kind in ("position", "velocity")]
    script = project.root/"scripts/交接.py"
    script.write_text('v = float(input("目标弧度"))\narm.set_target("J2", v)\narm.wait(.24)\n'
                      'print("会话脚本完成", arm.joints()["J2"]["target"])\n', "utf8")
    project.data["scripts"].insert(0, "scripts/交接.py")
    project.save()
    host = ui.MainWindow(project)
    host.resize(1060, 610)
    host.show()
    pad = host.show_tool("gamepad", dock=(model=="V1_B125"))
    pad.source.setCurrentIndex(pad.source.findData("snapshot"))
    target_file = folder/"input.json"
    pad.set_input_file(target_file)
    if not pad.embedded:
        pad.view_button.setChecked(True)
    s = host.session
    d = host.tip_drag
    left = C.Qt.LeftButton
    host.script_clock.setChecked(True)
    errors = []
    sys.excepthook = lambda t,v,b: errors.append("".join(traceback.format_exception(t,v,b)))
    beats = []
    last = clock()
    def measure():
        nonlocal last
        now = clock()
        beats.append(now-last)
        last = now
    pulse = C.QTimer(interval=15)
    pulse.setTimerType(C.Qt.PreciseTimer)
    pulse.timeout.connect(measure)
    pulse.start()
    seq = 0

    def current():
        dlg = app.activeModalWidget()
        fit = dlg.fit if isinstance(dlg, TeachExportDialog) else None
        src = pad.reader.previous if pad.reader else None
        values = s.joints()
        return dict(host=int(host.winId()), pad=int(pad.winId()) if pad.isWindow() else None,
                    minimized=host.isMinimized(), pad_minimized=pad.isMinimized(), docked=pad.embedded,
                    phase=pad.jog.phase, source=pad.source.currentData(), input_seq=src.seq if src else None,
                    targets={n:j["target"] for n,j in values.items()}, feedback={n:j["value"] for n,j in values.items()},
                    clock=s.clock, initial_input=str(pad.file_path.text()), stage=s.status, motion=s.trajectory_active,
                    teaching=s.teach.active, active=host.runner.active, input=host.runner.input_request is not None,
                    trial=d.trial.active, trial_ready=d.trial.result is not None,
                    trial_code=d.trial.result.code if d.trial.result else None, trial_play=d.trial.play_origin is not None,
                    tip_go=d.go.isEnabled(), fit=bool(fit and fit.generate.isEnabled()),
                    template=project.data["name"], render_error=host._render_failed,
                    sensor_stamp=s.sensors()["J1_position"]["time"], last_result=host.runner.last_result,
                    status=pad.status.text(), errors=errors[:2], selected=host.scripts.currentData())

    def dispatch(op, arg):
        if op=="snapshot":
            return
        if op=="arm":
            pad.start_button.click()
        elif op=="refresh":
            pad.refresh.click()
        elif op=="dock":
            host.show_tool("gamepad", dock=True)
        elif op=="float":
            host.gamepad_dock.detach()
        elif op=="open_pad":
            host.findChild(G.QAction, "action_gamepad").trigger()
        elif op=="transport":
            host._transport(arg)
        elif op=="teach":
            host.teach_action.trigger()
        elif op=="keyframes":
            C.QTimer.singleShot(0, host.findChild(G.QAction,"action_export_teach").trigger)
        elif op=="edit":
            panel = app.activeModalWidget().fit
            panel.axis.setCurrentText("J1")
            panel.edit.frame.setValue(len(panel.preview.keys))
            panel.edit.target.setFocus()
            panel.edit.target.selectAll()
            QTest.keyClicks(panel.edit.target, "39.25")
            panel.edit.apply_btn.click()
        elif op=="generate":
            app.activeModalWidget().fit.generate.click()
        elif op=="f5":
            editor = host.show_tool("editor")
            editor.window().activateWindow()
            editor.code.setFocus()
            C.QTimer.singleShot(100, lambda: QTest.keyClick(editor.code,C.Qt.Key_F5))
        elif op=="input":
            host.script_input.field.setText(str(arg))
            host.script_input.submit()
        elif op=="drag_trial":
            host.workspace.select("control")
            host.activateWindow()
            v = host.viewport
            host._home()
            host._display()
            def pixel(xyz):
                x,y = v.tools.frame.project(xyz)
                p = C.QPoint(round(x*v.width()), round(y*v.height()))
                assert v.rect().contains(p), (v.size(),p)
                return p
            start = pixel(s.pose()["pos"])
            end = pixel(d.arm.point([radians(45),radians(80)]))
            QTest.mousePress(v,left,pos=start)
            QTest.mouseMove(v,end)
            QTest.mouseRelease(v,left,pos=end)
            assert d.preview and d.preview.valid and d.test.isEnabled()
            d.duration.setValue(1.6)
            QTest.mouseClick(d.test,left)
        elif op=="trial_play":
            d.trial.play.click()
        elif op=="go":
            d.go.click()
        elif op=="stats":
            result = timing(beats[1:])
            beats.clear()
            return result
        elif op=="close":
            C.QTimer.singleShot(20, host.close)
        else:
            raise ValueError(op)

    def requests():
        nonlocal seq
        path = folder/f"in-{seq+1}.json"
        if not path.exists():
            return
        seq += 1
        try:
            query = read(path)
            extra = dispatch(query["op"], query.get("arg"))
            result = dict(current(), extra=extra)
        except Exception:
            result = dict(error=traceback.format_exc())
        put(folder/f"out-{seq}.json", result)

    commands = C.QTimer(interval=12)
    commands.timeout.connect(requests)
    commands.start()
    C.QTimer.singleShot(500, lambda: put(folder/"ready.json", current()))
    return app.exec()


class Source:
    def __init__(self, path):
        from studio.gamepad_exchange import Publisher
        self.writer = Publisher(path)
        self.command = (0.,False)
        self.stop = Event()
        self.stamps = []
        self.error = None
        self.thread = Thread(target=self.loop)
        self.thread.start()

    def loop(self):
        try:
            while not self.stop.is_set():
                axis, enable = self.command
                self.writer.publish({"LX":axis}, enable)
                self.stamps.append(clock())
                self.stop.wait(.008)
        except Exception:
            self.error = traceback.format_exc()

    def close(self):
        self.stop.set()
        self.thread.join(3)
        assert not self.thread.is_alive() and self.error is None, self.error


class DesktopSession:
    def __init__(self, root, folder, model, stack):
        from portable_gui_launcher import PrivateDesktop
        from gamepad_minimize import observing_desktop
        self.bind = observing_desktop
        self.folder = folder
        self.model = model
        self.desk = stack.enter_context(PrivateDesktop())
        env = dict(os.environ, QT_QPA_PLATFORM="windows", QT_SCALE_FACTOR="1.5", ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"))
        self.desk.start(Path(sys.executable).with_name("pythonw.exe"),
                        ["-B","-X","utf8",HERE,"--worker",folder,"--source",root,"--model",model], folder, env)
        self.seq = 0
        state = self.wait_file(folder/"ready.json",30)
        self.host = state["host"]
        self.pad = state["pad"]
        self.monitor_error = None
        self.label = "启动"
        self.probes = {}
        self.stop = Event()
        self.probe = Thread(target=self.monitor)
        self.probe.start()
        stack.callback(self.stop_probe)
        self.source = Source(folder/"input.json")
        stack.callback(self.source.close)

    def wait_file(self,path,timeout):
        end = clock()+timeout
        while not path.is_file():
            if (self.folder/"failure.json").exists():
                raise RuntimeError(json.loads((self.folder/"failure.json").read_bytes()))
            if clock()>end or self.desk.kernel.WaitForSingleObject(self.desk.proc,0)==0:
                raise TimeoutError(f"{self.model} 未响应 {path.name}")
            sleep(.006)
        return read(path)

    def monitor(self):
        try:
            with self.bind(self.desk):
                u = self.desk.user
                u.SendMessageTimeoutW.argtypes = [wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM,wt.UINT,wt.UINT,
                                                  ct.POINTER(ct.c_size_t)]
                u.SendMessageTimeoutW.restype = ct.c_ssize_t
                while not self.stop.is_set():
                    label = self.label
                    for hwnd in (self.host,self.pad):
                        if hwnd and u.IsWindow(wt.HWND(hwnd)):
                            start = clock()
                            answer = ct.c_size_t()
                            ok = u.SendMessageTimeoutW(hwnd,0,0,0,2,2000,ct.byref(answer))
                            if not ok and u.IsWindow(wt.HWND(hwnd)):
                                raise TimeoutError(f"{label} · Win32 消息超时 {clock()-start:.3f}s")
                            self.probes.setdefault(label,[]).append(clock()-start)
                    self.stop.wait(.04)
        except Exception:
            self.monitor_error = traceback.format_exc()

    def stop_probe(self):
        self.stop.set()
        self.probe.join(3)

    def command(self, op="snapshot", arg=None):
        assert self.monitor_error is None, self.monitor_error
        self.seq += 1
        put(self.folder/f"in-{self.seq}.json", dict(op=op,arg=arg))
        result = self.wait_file(self.folder/f"out-{self.seq}.json",15)
        assert "error" not in result and not result["errors"] and not result["render_error"], result
        self.pad = result["pad"]
        return result

    def until(self, test, description, timeout=10):
        end = clock()+timeout
        while True:
            state = self.command()
            if test(state):
                return state
            assert clock()<end, (self.model,description,state)
            sleep(.018)

    def system(self, hwnd, code):
        with self.bind(self.desk):
            assert self.desk.user.PostMessageW(hwnd,0x112,code,0), ct.get_last_error()

    def finish(self):
        self.stop_probe()
        self.command("close")
        assert self.desk.kernel.WaitForSingleObject(self.desk.proc,10000)==0
        code = wt.DWORD()
        self.desk.kernel.GetExitCodeProcess(self.desk.proc,ct.byref(code))
        assert code.value == 0
        self.desk.kernel.CloseHandle(self.desk.proc)
        self.desk.proc = None


def exercise(root, work, record):
    sys.path.insert(0,str(root))
    with ExitStack() as stack:
        cases = []
        for model in ("V1_B125","V2_J1_J2"):
            directory = work/model
            directory.mkdir()
            cases.append(DesktopSession(root,directory,model,stack))
        v1,v2 = cases
        marks = record["stages"] = []

        def stage(name):
            for case in cases:
                case.label = name
            marks.append(name)
            print(name, flush=True)

        def drive(case, direction):
            case.source.command = (0.,False)
            sleep(.09)
            start = case.command("arm")
            case.until(lambda q:q["phase"]=="ready","等待中位")
            case.source.command = (.64*direction,True)
            return case.until(lambda q:q["phase"]=="active" and
                              (q["targets"]["J1"]-start["targets"]["J1"])*direction>.025,"真实驱动未移动")

        stage("独立空闲")
        a0, b0 = [case.command() for case in cases]
        assert a0["docked"] and not b0["docked"] and a0["initial_input"] != b0["initial_input"]
        for case in cases:
            case.command("stats")
        sleep(.75)
        idle = []
        for case in cases:
            state = case.command("stats")
            assert state["clock"]==0 and not state["teaching"] and state["extra"]["samples"]>15
            idle.append(state["extra"])
        record["idle_qt"] = idle
        stage("V2 示教与原生最小化")
        v2.command("teach")
        b = drive(v2,1)
        v2.system(b["pad"],0xf020)
        hidden = v2.until(lambda q:q["pad_minimized"] and q["phase"]=="off","独立窗口最小化后未释放")
        sleep(.24)
        assert v2.command()["targets"]==hidden["targets"] and v1.command()["targets"]==a0["targets"]
        b = v2.command("open_pad")
        assert not b["pad_minimized"] and b["phase"]=="off"
        v2.command("dock")
        assert v2.command()["docked"]
        b = drive(v2,1)
        v2.system(b["host"],0xf020)
        hidden = v2.until(lambda q:q["minimized"] and q["phase"]=="off","停靠最小化后未释放")
        stage("V2 最小化期间 V1 接管 F5")
        v1.command("teach")
        a = drive(v1,-1)
        v1.command("f5")
        a = v1.until(lambda q:q["active"] and q["input"], "F5 等待输入")
        assert a["phase"]=="off" and not a["teaching"]
        assert v1.command("arm")["phase"]=="off"
        sleep(.20)
        assert v2.command()["targets"]==hidden["targets"], "V1 改动串到了 V2"
        v2.system(b["host"],0xf120)
        v2.until(lambda q:not q["minimized"],"主窗口未还原")
        v2.command("transport","pause")
        stopped = v2.command("teach")
        assert not stopped["teaching"] and stopped["stage"]=="paused"
        v1.command("input",1.42)
        v1.until(lambda q:q["active"] and abs(q["targets"]["J2"]-1.42)<1e-10,"脚本未接管 J2")
        v1.command("transport","pause")
        a = v1.command()
        sleep(.22)
        assert v1.command()["clock"]==a["clock"]
        v1.command("transport","start")
        a = v1.until(lambda q:not q["active"],"F5 未结束")
        assert a["last_result"]=="脚本完成" and abs(a["targets"]["J2"]-1.42)<1e-10
        record["f5_v1_target_rad"] = a["targets"]["J2"]
        stage("三维拖动与动力学副本")
        v2.command("drag_trial")
        trial = v2.until(lambda q:q["trial_ready"], "动力学试走无结果")
        assert trial["trial_code"]=="complete" and trial["feedback"]==stopped["feedback"] and trial["clock"]==stopped["clock"], trial
        v2.command("trial_play")
        v2.system(trial["host"],0xf020)
        v2.until(lambda q:q["minimized"] and not q["trial_play"],"试走播放未因最小化停住")
        v2.system(trial["host"],0xf120)
        v2.until(lambda q:not q["minimized"] and q["tip_go"],"试走原窗未恢复")
        v2.command("go")
        v2.until(lambda q:q["motion"] and q["clock"]>stopped["clock"]+.07,"没有正式轨迹")
        assert v2.command("arm")["phase"]=="off", "手柄夺走正在执行的轨迹"
        v2.command("transport","pause")
        frozen = v2.command()
        sleep(.2)
        pause = v2.command()
        assert pause["clock"]==frozen["clock"] and pause["targets"]==frozen["targets"]
        v2.command("transport","start")
        executed = v2.until(lambda q:not q["motion"], "恢复后轨迹未结束")
        v2.command("transport","pause")
        record["drag_trial"] = dict(code=trial["trial_code"], live_clock_before=stopped["clock"],
                                    live_clock_at_preview=trial["clock"], before=stopped["targets"],
                                    after=executed["targets"], paused_mid_path=True)
        stage("示教微调与断流交错")
        v2.command("keyframes")
        v2.until(lambda q:q["fit"],"示教草稿未就绪")
        v2.command("edit")
        v2.until(lambda q:q["fit"],"示教修改未完成")
        a = drive(v1,-1)
        v1.source.close()
        lost_at = clock()
        off = v1.until(lambda q:q["phase"]=="off","断流仍控制",2)
        record["input_lost_wall_s"] = clock()-lost_at
        sleep(.18)
        assert v1.command()["targets"]==off["targets"]
        v1.source = Source(v1.folder/"input.json")
        stack.callback(v1.source.close)
        v1.source.command = (.8,True)
        sleep(.075)
        v1.command("refresh")
        assert v1.command()["phase"]=="off"
        a = v1.command("arm")
        assert a["phase"]=="neutral" and a["targets"]==off["targets"], a
        v1.command("transport","pause")
        v2.command("generate")
        b = v2.command("f5")
        v2.until(lambda q:q["active"],"关键帧 F5 没有运行")
        assert v2.command("arm")["phase"]=="off"
        b = v2.until(lambda q:not q["active"],"微调脚本未正常结束",25)
        from math import degrees
        assert b["last_result"]=="脚本完成" and abs(degrees(b["targets"]["J1"])-39.25)<1e-9, b
        record["f5_teaching_endpoint_deg"] = degrees(b["targets"]["J1"])
        assert v1.command()["targets"]==off["targets"]
        stage("各自恢复与关闭")
        previous = v1.command()
        resumed = drive(v1,1)
        v1.command("transport","pause")
        assert resumed["clock"]>previous["clock"] and v2.command()["targets"]==b["targets"]
        for case in cases:
            state = case.command("stats")
            assert state["errors"]==[] and case.monitor_error is None
            record.setdefault("sessions",{})[case.model] = dict(final_clock=state["clock"], final_targets=state["targets"],
                 sensor_last_s=state["sensor_stamp"], sensor_hz=500, qt=state["extra"],
                 windows_messages={k:timing(v) for k,v in case.probes.items()})
        record["publish_intervals"] = timing([y-x for x,y in zip(v2.source.stamps,v2.source.stamps[1:])])
        for case in cases:
            case.finish()
            logs = sorted((case.folder/"个人工程/runs").glob("*.jsonl"))
            ends = []
            for log in logs:
                with log.open(encoding="utf8") as stream:
                    rows = [json.loads(line) for line in stream if line.strip()]
                assert rows[-1]["event"]=="end"
                ends.append(dict(file=log.name,kind=rows[0].get("source","script"),end=rows[-1]["result"],
                                 targets=sum(r["event"]=="target" for r in rows)))
            assert len(ends)==2 and sum(e["targets"]>1 for e in ends)==1
            record["sessions"][case.model]["logs"] = ends


def run(ref, work, output):
    source = HERE.parents[1]
    def git(*args):
        return subprocess.check_output(["git","-C",str(source),*args])
    revision = git("rev-parse",ref+"^{commit}").decode().strip()
    archive = work/"source.zip"
    git("archive","--format=zip","-o",str(archive),revision)
    root = work/"冻结源码"
    with ZipFile(archive) as z:
        z.extractall(root)
    report = dict(commit=revision, archive_sha256=sha256(archive.read_bytes()).hexdigest(),
                  check_sha256=sha256(HERE.read_bytes()).hexdigest(), hardware=False,
                  platform="Windows private desktops", wall_start=clock())
    try:
        exercise(root,work,report)
        report["pass"] = True
    except Exception:
        report.update(error=traceback.format_exc(), **{"pass":False})
    report["wall_s"] = round(clock()-report.pop("wall_start"),2)
    if output:
        output.parent.mkdir(parents=True,exist_ok=True)
        put(output,report)
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0 if report["pass"] else 1


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref",default="HEAD")
    parser.add_argument("--report",type=Path)
    parser.add_argument("--work-dir",type=Path,help="保留归档、独立工程和双方进程原始通信。须为全新目录")
    parser.add_argument("--source",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--model",help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.worker:
        try:
            sys.exit(worker(args.source.resolve(),args.worker,args.model))
        except Exception:
            put(args.worker/"failure.json",traceback.format_exc())
            raise
    with ExitStack() as resources:
        if args.work_dir:
            work = args.work_dir.resolve()
            work.mkdir(parents=True,exist_ok=False)
        else:
            work = Path(resources.enter_context(TemporaryDirectory(prefix="日常联用 ")))
        sys.exit(run(args.ref,work,args.report))
