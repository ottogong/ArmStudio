"""Run the V1 project script through editor F5 with a separate local publisher."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns, sleep

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def _exchange(operation):
    # Windows 上同时替换和打开控制文件会短暂拒绝共享。只重试夹具指令，不补发手柄帧。
    for attempt in range(5):
        try:
            return operation()
        except PermissionError:
            if attempt == 4:
                raise
            sleep(.002)


def sender_mode(folder, name, token="1"):
    from studio.project import atomic_write
    _exchange(lambda: atomic_write(folder/"sender-mode", f"{name} {token}".encode()))


def read_mode(folder):
    return _exchange(lambda: (folder/"sender-mode").read_text(encoding="utf8")).split()


def stop_sender(folder, process):
    # 子进程崩溃也会使心跳停止，不能把这种情况当作预期的断流。
    try:
        if process.poll() is not None:
            raise RuntimeError(f"手柄测试发送进程提前退出，退出码 {process.returncode}")
        sender_mode(folder, "end")
        code = process.wait(timeout=5)
        if code != 0:
            raise RuntimeError(f"手柄测试发送进程异常，退出码 {code}")
        return code
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)


def publisher(folder):
    from studio.gamepad_exchange import Publisher
    path=folder/"input/gamepad-state.json"
    generation=None
    with (folder/"sender-trace.jsonl").open("x",encoding="ascii",buffering=1) as trace:
        while True:
            mode, token=read_mode(folder)
            if mode=="end":
                break
            if generation!=token:
                writer=Publisher(path)
                generation=token
            if mode!="silent":
                start=perf_counter_ns()
                sample=writer.publish({"LX":.72,"LY":-.55} if mode=="on" else {},mode=="on")
                trace.write(json.dumps([sample.session,sample.seq,sample.mono_ns,start,perf_counter_ns()])+"\n")
            sleep(.032)


def sender_diagnostic(folder,console):
    """On a failed wait, print independent publisher timings for the reported frames."""
    matches=re.findall(r"源 ([0-9a-f]{32}) 序号 (\d+)→(\d+)",console)
    if not matches:
        return ""
    session,first,last=matches[-1]
    first,last=int(first),int(last)
    try:
        lines=(folder/"sender-trace.jsonl").read_text("ascii").splitlines()
        rows=[json.loads(line) for line in lines if line.endswith("]")]
    except (ValueError,OSError) as exc:
        return f"\n测试发布器记录未能读取 · {exc}"
    rows=[r for r in rows if r[0]==session and first<=r[1]<=last]
    if len(rows)<2 or len(rows)!=last-first+1 or any(r[1]!=first+i for i,r in enumerate(rows)):
        return "\n测试发布器缺少对应完整序列，本次不能区分中间帧的发布时序。"
    prev,cur=max(zip(rows,rows[1:]),key=lambda pair:pair[1][2]-pair[0][2])
    return (f"\n测试发布器独立记录 {first}→{last}，最大相邻源间隔 {(cur[2]-prev[2])/1e6:.1f} ms"
            f"（{prev[1]}→{cur[1]}）。上次发布完成到本次调用 {(cur[3]-prev[4])/1e6:.1f} ms，"
            f"本次发布调用 {(cur[4]-cur[3])/1e6:.1f} ms。")


def gui(tmp):
    from PySide6 import QtCore as C,QtWidgets as W
    from PySide6.QtTest import QTest
    from studio.project import Project
    from studio.ui import MainWindow
    from studio.gamepad_exchange import SnapshotReader
    p=Project.open(ROOT/"examples/V1_B125").save_as(tmp/"自定义手柄 F5")
    project_source=p.root/"input/gamepad-state.json"
    host=MainWindow(p)
    host.show()
    def cmd(name,token="1"):
        sender_mode(p.root,name,token)
    cmd("on")
    process=subprocess.Popen([sys.executable,__file__,"--sender",str(p.root)])
    def wait(test,timeout=8):
        end=monotonic()+timeout
        while monotonic()<end:
            W.QApplication.processEvents()
            if test():
                return
            QTest.qWait(8)
        log=host.console.toPlainText()[-1700:]
        raise AssertionError(log+sender_diagnostic(p.root,log))
    def settle(sec):
        end=monotonic()+sec
        wait(lambda:monotonic()>=end)
    def targets():
        return [host.session.joints()[name]["target"] for name in ("J1","J2")]
    def start():
        editor.activateWindow()
        editor.code.setFocus()
        W.QApplication.processEvents()
        QTest.keyClick(editor.code,C.Qt.Key.Key_F5)
        wait(lambda:host.runner.active)
    def logged(word):
        return word in editor.output.toPlainText()
    try:
        wait(project_source.exists)
        first=SnapshotReader(project_source).read().session
        pad=host.show_tool("gamepad")
        pad.select_replay(project_source)
        editor=host.show_tool("editor")
        editor.open_path(p.root/"scripts/04_live_gamepad.py")
        editor.activateWindow()
        editor.code.setFocus()
        settle(.1)
        pad.start_button.click()
        assert pad.jog.phase=="neutral"
        start()
        wait(lambda:logged("neutral　源"))
        assert pad.jog.phase=="off"
        pad.start_button.click()
        assert pad.jog.phase=="off" and host.runner.active and "运行" in pad.status.text()
        settle(.2)
        assert targets()==[0.,0.]
        cmd("center")
        wait(lambda:logged("ready　源"))
        cmd("on")
        wait(lambda:targets()[0]>.036 and targets()[1]<-.02)
        moving=targets()
        cmd("center")
        settle(.28)
        held=targets()
        settle(.13)
        assert targets()==held
        cmd("on")
        wait(lambda:targets()[0]>held[0]+.012)
        cmd("on","2")
        wait(lambda:not host.runner.active)
        assert logged("发布会话已切换") and not host.runner.last_failure
        after_swap=targets()
        settle(.15)
        assert targets()==after_swap
        second=SnapshotReader(project_source).read().session
        assert first!=second
        # Run against the new publisher only after an explicit F5 and a fresh neutral sample.
        start()
        wait(lambda:logged(second))
        settle(.10)
        assert targets()==after_swap
        cmd("center","2")
        settle(.16)
        cmd("on","2")
        wait(lambda:targets()[0]>after_swap[0]+.015)
        cmd("silent","2")
        wait(lambda:not host.runner.active)
        assert logged("过期") and not host.runner.last_failure
        after_loss=targets()
        cmd("center","2")
        settle(.14)
        old_count=host.console.toPlainText().count(f"ready　源 {second}")
        start()
        wait(lambda:host.console.toPlainText().count(f"ready　源 {second}")>old_count)
        cmd("on","2")
        wait(lambda:targets()[0]>after_loss[0]+.015)
        editor.activateWindow()
        editor.code.setFocus()
        QTest.keyClick(editor.code,C.Qt.Key.Key_F5,C.Qt.KeyboardModifier.ShiftModifier)
        wait(lambda:not host.runner.active)
        stopped=targets()
        settle(.24)
        assert host.session.status=="stopped" and targets()==stopped
        result = dict(source_sessions=[first,second], gui_was_armed_and_released=True,
                    gui_rearm_during_script_refused=True, held_at_start_targets_rad=[0.,0.],
                    moving_targets_rad=moving, release_held_targets_rad=held,
                    source_swap_held_targets_rad=after_swap, stale_held_targets_rad=after_loss,
                    shift_F5_final_target_rad=stopped, shift_F5_status=host.session.status,
                    independent_F5_worker=True,hardware_connected=False)
    finally:
        try:
            status = stop_sender(p.root,process)
        finally:
            if host.runner.active:
                host.runner.stop()
            host.close()
    return dict(result, sender_exit_code=status)


def verify_fixture(folder):
    """独立注入临时占用、持续占用和异常退出，避免依靠毫秒级竞态复现。"""
    from unittest.mock import patch
    real = os.replace
    def replace(a, b):
        if attempts.call_count == 1:
            raise PermissionError("模拟占用")
        return real(a, b)
    with patch.object(os, "replace", side_effect=replace) as attempts:
        sender_mode(folder, "silent")
        assert attempts.call_count == 2
    with patch.object(Path, "read_text", side_effect=[PermissionError(), "silent 1"]) as read:
        assert read_mode(folder) == ["silent", "1"] and read.call_count == 2
    assert read_mode(folder) == ["silent", "1"]
    with patch.object(Path, "read_text", side_effect=PermissionError) as blocked:
        try:
            read_mode(folder)
        except PermissionError:
            assert blocked.call_count == 5
        else:
            raise AssertionError("持续占用未报告")
    failed = subprocess.Popen([sys.executable, "-I", "-S", "-c", "raise SystemExit(7)"])
    try:
        stop_sender(folder, failed)
    except RuntimeError:
        assert failed.returncode == 7
    else:
        raise AssertionError("发送进程异常退出未报告")
    seq="a"*32
    rows=[[seq,i,30_000_000*i,30_000_000*i,30_000_000*i+1_000_000] for i in (7,8,9)]
    (folder/"sender-trace.jsonl").write_text("".join(json.dumps(r)+"\n" for r in rows),"ascii")
    assert "最大相邻源间隔 30.0 ms" in sender_diagnostic(folder,f"源 {seq} 序号 7→9")
    assert "缺少对应完整序列" in sender_diagnostic(folder,f"源 {seq} 序号 7→10")
    return dict(transient_read_and_write_recovered=True, permanent_failure_attempts=blocked.call_count,
                premature_exit_rejected=failed.returncode)


if __name__=="__main__":
    if len(sys.argv)>1 and sys.argv[1]=="--sender":
        publisher(Path(sys.argv[2]))
    else:
        options=argparse.ArgumentParser(description=__doc__)
        options.add_argument("--report",type=Path,default=ROOT/"evidence/gamepad-f5.json")
        args=options.parse_args()
        from PySide6.QtWidgets import QApplication
        app=QApplication([])
        with TemporaryDirectory() as tmp:
            result=gui(Path(tmp))
            result["fixture"]=verify_fixture(Path(tmp))
        args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
        print("PASS",result["moving_targets_rad"],result["shift_F5_status"])
