"""Windows 私有桌面 F5 与两种批处理模式，逐字段核对同一份大构型结果并测量响应。"""
import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
import traceback

HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(HERE.parent)]
ENTRY = "scripts/批量构型.py"
SCRIPT = '''from hashlib import sha256
import json
from pathlib import Path

n = int(Path("采样数.txt").read_text(encoding="utf8"))
# 仅供验收的慢读取夹具：在已取得文件句柄后等待，覆盖用户在这时复位或停止的情况。
if Path("暂停领取").exists():
    from time import monotonic, sleep
    from studio import script_cspace, scripting
    original_read = script_cspace.read_rows
    def delayed_read(receipt):
        until = monotonic() + 12
        with script_cspace.open_rows(receipt[script_cspace.TRANSFER],"rb"):
            Path("已开始领取").touch()
            while Path("暂停领取").exists() and monotonic() < until:
                sleep(.01)
            return original_read(receipt)
    scripting.read_rows = delayed_read

arm.wait(.016)
before = arm.state()["time"]
result = arm.configuration_segment([-.2, -.3], [.23, .4], samples=n)
after = arm.state()["time"]
encoded = json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
print("CSPACE_RESULT " + json.dumps(dict(count=len(result["samples"]),
      contacts=sum(len(p["contacts"]) for p in result["samples"]),
      digest=sha256(encoded).hexdigest(), bytes=len(encoded), times=[before,after])))
'''


def result_in(text):
    for line in text.splitlines():
        if "CSPACE_RESULT {" in line:
            return json.loads(line.split("CSPACE_RESULT ",1)[1])
    raise AssertionError(text[-2000:])


def setup(folder, count):
    from studio.project import Project
    from studio.scene import make_object
    project = Project.open(ROOT/"examples/bench").save_as(folder/"实验")
    wall = make_object("横挡","obstacle")
    wall.update(pos=[.165, 0, .041],size=[.09, .075, .075])
    project.data["scene"].append(wall)
    (project.root/ENTRY).write_text(SCRIPT,"utf8")
    (project.root/"采样数.txt").write_text(str(count),"utf8")
    project.data["scripts"].insert(0, ENTRY)
    project.save()
    return project


def gui(folder, count, baseline):
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from PySide6.QtTest import QTest
    from studio.ui import MainWindow
    from studio.project import Project
    from teach_frame_edit import await_condition

    app = W.QApplication([])
    host = MainWindow(Project.open(folder/"实验"))
    host.resize(1024,640)
    host.show()
    host.workspace.select("program")
    editor = host.show_tool("editor")
    editor.open_path(folder/"实验"/ENTRY)
    host.script_clock.setChecked(True)
    runner = host.runner
    root = host.session.project.root
    original_poll = runner.poll
    measurements = []
    beats = []
    gui_payloads = []
    pulse = C.QTimer(interval=12, timerType=C.Qt.PreciseTimer)
    pulse.timeout.connect(lambda: beats.append(perf_counter()))
    pulse.start()
    def measured_poll():
        before = perf_counter()
        job = runner.preview_job
        ready = job is not None and not job.is_alive()
        original_poll()
        if job is not None:
            measurements.append((ready,(perf_counter()-before)*1000))
    runner.poll = measured_poll
    def start(n):
        (root/"采样数.txt").write_text(str(n),"utf8")
        host.session.reset()
        editor.activateWindow()
        editor.raise_()
        editor.code.setFocus()
        await_condition(editor.code.hasFocus,"编辑器没有焦点")
        QTest.keyClick(editor.code,C.Qt.Key_F5)
        await_condition(lambda: runner.active,"编辑器 F5 没有运行")
        send = runner.pipe.send
        def measured_send(message):
            if len(message)==2 and isinstance(message[1],dict):
                value=message[1]
                if "configuration_rows_v1" in value:
                    gui_payloads.append(len(json.dumps(value).encode("utf8")))
                elif "samples" in value and "completed" in value:
                    gui_payloads.append(len(json.dumps(value).encode("utf8")))
            return send(message)
        if not baseline:
            runner.pipe.send=measured_send
    def stop():
        host.findChild(G.QAction,"action_abort_script").trigger()
        assert not runner.active and runner.last_result=="已中止脚本"
    try:
        start(count)
        await_condition(lambda: runner.preview_job is not None,"未收到构型查询")
        (folder/"hwnd").write_text(str(int(host.winId())),"ascii")
        beats.clear()
        await_condition(lambda: not runner.active,"大构型结果未返回",100)
        assert runner.last_result=="脚本完成",(runner.last_result,runner.last_failure)
        result=result_in(host.console.toPlainText())
        (folder/"hwnd").unlink()
        gaps = [(b-a)*1000 for a,b in zip(beats,beats[1:])]
        assert len(gaps)>4 and any(r for r,_ in measurements)
        report=dict(f5=result, heartbeat_count=len(gaps),
                    heartbeat_p95_ms=round(statistics.quantiles(gaps,n=20)[18],2),
                    heartbeat_max_ms=round(max(gaps),2),
                    ready_poll_max_ms=round(max(t for ready,t in measurements if ready),2))
        if baseline:
            return report
        assert len(gui_payloads)==1 and gui_payloads[0]<2048,gui_payloads
        report["large_query_gui_receipt_json_bytes"]=gui_payloads[0]
        def query_started(n):
            start(n)
            await_condition(lambda: runner.preview_job is not None,"未进入异步采样")
            return runner.preview_job
        def restarted():
            start(9)
            await_condition(lambda: not runner.active,"中止/过期后不能重新运行")
            assert runner.last_result=="脚本完成" and last_result()["count"]==9
        def last_result():
            return result_in("\n".join(reversed(host.console.toPlainText().splitlines())))
        def stale():
            await_condition(lambda: not runner.active,"未结束过期任务")
            assert runner.last_result=="脚本异常" and "原现场已改变" in runner.last_failure["traceback"]
        # 真实中止 QAction、重新 F5，旧线程继续清理时新任务仍有自己的回执。
        job = query_started(100000)
        assert job.is_alive()
        stop()
        restarted()
        await_condition(lambda: not job.is_alive(),"取消后工作线程未退出")
        assert job.path is None
        job = query_started(100000)
        host.session.set_target("shoulder",.25)
        stale()
        assert job.path is None
        host.script_clock.setChecked(False)
        marker,gate=root/"已开始领取",root/"暂停领取"
        cases=[]
        for action in ("abort","reset"):
            marker.unlink(missing_ok=True)
            gate.touch()
            job=query_started(4097)
            await_condition(marker.exists,"领取阶段没有打开分块结果")
            path=job.path
            assert path and path.is_file() and job.awaiting_receipt
            stamp=host.session.clock
            tick=len(beats)
            await_condition(lambda:len(beats)>=tick+8,"慢读期间窗口没有响应")
            assert stamp==host.session.clock
            if action=="abort":
                stop()
                gate.unlink()
            else:
                host.session.reset()
                gate.unlink()
                stale()
            assert not path.exists() and runner.preview_job is None
            cases.append(dict(action=action,wall_clock_held_at_s=stamp,cleaned=True))
        host.script_clock.setChecked(True)
        restarted()
        assert not list((folder/"tmp").glob("armstudio-cspace-*.jsonl"))
        report.update(cancel_while_computing=True, stale_while_computing=True, reread_after_restart=9,
                      while_receiving=cases)
        return report
    finally:
        pulse.stop()
        runner.stop()
        host.close()
        app.processEvents()


def check(count, baseline):
    from portable_gui_launcher import PrivateDesktop
    with TemporaryDirectory(prefix="构型 F5 批量 ") as temp:
        folder = Path(temp)
        project = setup(folder,count)
        (folder/"tmp").mkdir()
        env=dict(os.environ, ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"), PYTHONIOENCODING="utf8",
                 TEMP=str(folder/"tmp"),TMP=str(folder/"tmp"))
        modes={}
        for name, extra in (("direct",[]),("record",["--record"])):
            cmd=[sys.executable,"-B","-X","utf8",str(ROOT/"main.py"),str(project.root/"project.json"),
                 "--no-render","--script",ENTRY,*extra]
            p=subprocess.run(cmd,cwd=folder,env=env,capture_output=True,encoding="utf8",timeout=100)
            assert p.returncode==0,(p.stdout[-1200:],p.stderr[-1200:])
            modes[name]=result_in(p.stdout)
        assert modes["direct"]==modes["record"]
        env.update(QT_QPA_PLATFORM="windows",QT_SCALE_FACTOR="1")
        with PrivateDesktop() as desktop:
            args=["-B","-X","utf8",HERE,"--worker",folder,"--count",str(count)]
            if baseline:
                args.append("--baseline")
            desktop.start(sys.executable,args,folder,env)
            from gamepad_minimize import observing_desktop
            latencies=[]
            with observing_desktop(desktop):
                send=desktop.user.SendMessageTimeoutW
                send.argtypes=[wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM,
                               wintypes.UINT,wintypes.UINT,ctypes.POINTER(ctypes.c_size_t)]
                send.restype=ctypes.c_ssize_t
                deadline=perf_counter()+140
                while desktop.kernel.WaitForSingleObject(desktop.proc,23)!=0:
                    assert perf_counter()<deadline,"私有桌面超时"
                    try:
                        hwnd=int((folder/"hwnd").read_text("ascii"))
                    except (FileNotFoundError,PermissionError,ValueError):
                        continue
                    out=ctypes.c_size_t()
                    t=perf_counter()
                    assert send(hwnd,0,0,0,2,2000,ctypes.byref(out)),"Win32 消息两秒无应答"
                    latencies.append((perf_counter()-t)*1000)
            code=wintypes.DWORD()
            desktop.kernel.GetExitCodeProcess(desktop.proc,ctypes.byref(code))
            desktop.kernel.CloseHandle(desktop.proc)
            desktop.proc=None
        text=(folder/"GUI.json").read_text("utf8")
        assert code.value==0,text
        data=json.loads(text)
        assert data["f5"]==modes["direct"],(data,modes)
        assert data["f5"]["contacts"]>count//2
        assert len(set(data["f5"]["times"]))==1
        assert latencies
        return dict(**modes,**data,win32_responses=len(latencies),win32_max_ms=round(max(latencies),2))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    parser.add_argument("--count",type=int,default=65001)
    parser.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--baseline",action="store_true")
    args=parser.parse_args()
    if args.worker:
        target=args.worker/"GUI.json"
        try:
            target.write_text(json.dumps(gui(args.worker,args.count,args.baseline)),"utf8")
        except BaseException:
            target.write_text(traceback.format_exc(),"utf8")
            raise
    else:
        data=json.dumps(check(args.count,args.baseline),ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(data+"\n","utf8")
        print(data)
