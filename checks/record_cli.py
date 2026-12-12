"""同一真实 R2 夹运现场、用户输入与 RGB-D 脚本，经 F5 与终端分别运行和回读。"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.motion_replay import MotionReplay
from studio.project import Project
from studio.replay_observations import camera_tracks, ObservationPixels
from studio.ui import MainWindow
from studio.workbench_checkpoint import restore_path


SCRIPT='''import sys
print("起始", arm.state()["time"])
name=input("试验名称：")
seconds=float(sys.stdin.readline())
arm.start_recording("overhead",fps=25,depth=True)
arm.wait(seconds)
arm.stop_recording()
print(name, "结束", arm.state()["time"], "双指", len(arm.contacts()))
'''
CHECKPOINT="checkpoints/双指夹运.armstate"


def command(p,script):
    return [sys.executable,str(ROOT/"main.py"),str(p.root),"--script",script,"--record","--from-checkpoint",CHECKPOINT]


def record_path(output):
    line=next(x for x in output.splitlines() if x.startswith("RUN_RECORD="))
    return Path(line.split("=",1)[1])


def inspect(path):
    rows=[json.loads(row) for row in path.read_text(encoding="utf8").splitlines()]
    assert rows[0]["checkpoint"]["file"]=="双指夹运.armstate" and rows[0]["checkpoint"]["time"]>4.03
    assert rows[-1].get("result")=="脚本完成"
    samples=[row for row in rows if row["event"]=="sample"]
    model=MotionReplay(path)
    try:
        tracks,errors=camera_tracks(path,model)
        assert len(tracks)==1 and not errors,errors
        track=tracks[0]
        pixels=ObservationPixels(track)
        try:
            frames=[(f["time"],sha256(pixels.color(f).tobytes()).hexdigest(),
                     sha256(pixels.depth(f).tobytes()).hexdigest())
                    for f in track["frames"]]
        finally:
            pixels.close()
    finally:
        model.close()
    return samples,frames,[row["text"] for row in rows if row["event"]=="output"]


def interrupted(p):
    script=p.root/"scripts"/"中止.py"
    # A blocked user read must not keep either the CLI or the script child alive.
    script.write_text('import os\nprint("WORKER_PID",os.getpid())\ninput("WAITING_INPUT")\n',encoding="utf8")
    proc=subprocess.Popen(command(p,"scripts/"+script.name),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                          stdin=subprocess.PIPE,text=True,encoding="utf8",
                          creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name=="nt" else 0)
    start=[]
    try:
        for line in proc.stdout:
            start.append(line)
            if "WAITING_INPUT" in line:
                break
        assert any("WAITING_INPUT" in x for x in start), start
        os.kill(proc.pid,signal.CTRL_BREAK_EVENT if os.name=="nt" else signal.SIGINT)
        assert proc.wait(timeout=10)==130
        record=record_path("".join(start))
        assert json.loads(record.read_text(encoding="utf8").splitlines()[-1])["result"]=="已中止脚本"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdin.close()
        proc.stdout.close()
    return 130


def check(folder):
    app=W.QApplication.instance() or W.QApplication([])
    p=Project.open(ROOT/"examples/Arm500_R2").save_as(folder/"终端与窗口")
    script=p.root/"scripts"/"录制.py"
    script.write_text(SCRIPT,encoding="utf8")
    run=subprocess.run(command(p,"scripts/录制.py"),input="夹运甲\n0.16\n",capture_output=True,
                       encoding="utf8",errors="replace",timeout=45)
    assert run.returncode==0,(run.stdout,run.stderr)
    cli_samples,cli_frames,cli_output=inspect(record_path(run.stdout))
    assert len(cli_frames)==5
    host=MainWindow(p)
    host.show()
    editor=host.show_tool("editor")
    try:
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.StandardButton.Yes):
            assert restore_path(host,p.root/CHECKPOINT)
        host.script_clock.setChecked(True)
        editor.open_path(script)
        editor.activateWindow()
        editor.code.setFocus()
        QTest.qWait(120)
        QTest.keyClick(editor.code,C.Qt.Key.Key_F5)
        assert host.runner.active,host.console.toPlainText()
        for line in ("夹运甲","0.16"):
            await_condition(lambda:bool(host.runner.input_request),"桌面脚本未要求输入")
            field=editor.script_input.field
            assert field.isVisible() and field.isEnabled()
            field.setText(line)
            QTest.keyClick(field,C.Qt.Key.Key_Return)
        await_condition(lambda:not host.runner.active,"窗口脚本未完成")
        gui_samples,gui_frames,gui_output=inspect(host.runner.last_record)
        assert cli_samples==gui_samples and cli_frames==gui_frames and cli_output==gui_output
        assert len(cli_samples)>=4 and cli_samples[-1]["t"]>cli_samples[0]["t"]
    finally:
        host.close()
    script.write_text('raise ValueError("测试异常路径")',encoding="utf8")
    failed=subprocess.run(command(p,"scripts/录制.py"),capture_output=True,encoding="utf8",timeout=15)
    assert failed.returncode==1 and "测试异常路径" in failed.stdout
    log=record_path(failed.stdout)
    assert json.loads(log.read_text(encoding="utf8").splitlines()[-1])["result"]=="脚本异常"
    return dict(start_s=cli_samples[0]["t"],end_s=cli_samples[-1]["t"],equal_samples=len(cli_samples),
                equal_decoded_rgbd_frames=len(cli_frames),frames=cli_frames,output=cli_output,
                exception_exit=failed.returncode,interrupted_exit=interrupted(p))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as tmp,patch.dict(os.environ,PYTHONIOENCODING="utf8"):
        result=check(Path(tmp))
    text=json.dumps(result,ensure_ascii=False,indent=2)
    print(text)
    if args.report:
        args.report.write_text(text+"\n",encoding="utf8")
