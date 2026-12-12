"""桌面中保存运动到一半的现场，交给无渲染进程，再把现场带回同一工作台续走。"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(Path(__file__).resolve().parent))
from headless_stream import GUARD


def check(folder):
    from PySide6 import QtGui as G,QtWidgets as W
    from studio.headless import advance_steps,open_project,save_checkpoint,snapshot
    from studio.checkpoint import capture
    from studio.project import Project
    from studio.ui import MainWindow
    os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"私有设置")
    app=W.QApplication.instance() or W.QApplication([])
    project=Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"裸臂 复算")
    host=MainWindow(project)
    host.show()
    host.physics_timer.stop()
    host.display_timer.stop()
    cwd=folder/"其他工作目录"
    cwd.mkdir()
    initial=project.root/"checkpoints"/"运动中.armstate"
    second=cwd/"终端续走.armstate"
    exe=Path(sys.executable)
    if exe.name.lower()=="pythonw.exe":
        exe=exe.with_name("python.exe")
    def command(output,checkpoint,steps,close=True,project_source=project.root):
        options=[str(exe),"-B","-X","utf8","-c",GUARD,str(ROOT),str(project_source),
                 "--checkpoint-out",str(output),"--from-checkpoint",str(checkpoint)]
        events=[dict(op="describe"),dict(op="observe"),dict(op="step",count=steps)]
        if close:
            events.append(dict(id="结束",op="close"))
        return subprocess.run(options,cwd=cwd,env=dict(os.environ,QT_QPA_PLATFORM="forbidden",DISPLAY=""),
                capture_output=True,input="".join(json.dumps(x,ensure_ascii=False)+"\n" for x in events).encode(),
                timeout=45)
    try:
        source=host.session
        source.schedule([(.45,{"J1":.70,"J2":1.45}),(.70,{"J1":.65,"J2":1.56})])
        advance_steps(source,32)
        assert source.trajectory_active
        source.pause()
        with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(initial),"")):
            host.findChild(G.QAction,"action_save_checkpoint").trigger()
        original=initial.read_bytes()
        assert original
        project_bytes=(project.root/"project.json").read_bytes()
        reference=source.fork()
        try:
            start=snapshot(reference)
            advance_steps(reference,77)
            end=snapshot(reference)
            assert reference.trajectory_active and start!=end
            run=command(second,initial.relative_to(project.root),77)
            assert run.returncode==0,run.stderr
            info,observed,stepped,closed=map(json.loads,run.stdout.splitlines())
            assert info["result"]["opened_at_time_s"]==start["time_s"]
            assert observed["result"]["q_rad"]==start["joints_rad"] and observed["result"]["step_index"]==0
            assert stepped["result"]["tip_world_m"]==end["tip_world_m"] and stepped["result"]["q_rad"]==end["joints_rad"]
            assert stepped["result"]["time_s"]==end["time_s"] and stepped["result"]["step_index"]==77
            assert closed["result"]["checkpoint"]==str(second) and second.exists()
            assert snapshot(source)==start
            with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(second),"")),patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Yes):
                host.findChild(G.QAction,"action_restore_checkpoint").trigger()
            restored=host.session
            assert restored is not source and restored.trajectory_active and snapshot(restored)==end
            assert json.loads(capture(restored))["payload"]==json.loads(capture(reference))["payload"]
            for n in (1,40,100,180):
                advance_steps(restored,n)
                advance_steps(reference,n)
                assert snapshot(restored)==snapshot(reference)
                assert json.loads(capture(restored))["payload"]==json.loads(capture(reference))["payload"]
            final=snapshot(restored)
        finally:
            reference.close()
        with open_project(project.root,checkpoint=second) as reloaded:
            assert snapshot(reloaded)==end and reloaded.trajectory_active
            ours=cwd/"直接接口.armstate"
            assert save_checkpoint(reloaded,ours)==ours
            original_ours=ours.read_bytes()
            advance_steps(reloaded,12)
            try:
                save_checkpoint(reloaded,ours)
            except FileExistsError:
                pass
            else:
                raise AssertionError("直接接口覆盖了其他现场")
            assert ours.read_bytes()==original_ours
        unchanged=second.read_bytes()
        assert command(second,initial,3).returncode==1 and second.read_bytes()==unchanged
        eof=cwd/"意外关闭不能落盘.armstate"
        ending=command(eof,initial,3,False)
        assert ending.returncode==0 and not eof.exists()
        bad=cwd/"损坏输入.armstate"
        bad.write_bytes(original.replace(b'"sha256":"',b'"sha256":"f',1))
        assert command(eof,bad,3).returncode==1 and not eof.exists()
        assert command(eof,initial,3,project_source=ROOT/"examples/bench").returncode==1 and not eof.exists()
        race=cwd/"另一个程序刚保存.armstate"
        with subprocess.Popen([str(exe),"-B","-X","utf8","-c",GUARD,str(ROOT),str(project.root),
                               "--checkpoint-out",str(race)],cwd=cwd,stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
            proc.stdin.write(b'{"op":"describe"}\n')
            proc.stdin.flush()
            assert json.loads(proc.stdout.readline())["ok"]
            race.write_bytes(b"independent writer")
            packets,errors=proc.communicate(b'{"op":"close"}\n',timeout=15)
            assert proc.returncode==1 and json.loads(packets)["error"]["code"]=="checkpoint_error",errors
            assert race.read_bytes()==b"independent writer"
        assert initial.read_bytes()==original and (project.root/"project.json").read_bytes()==project_bytes
        return dict(platform=app.platformName(),start_time_s=start["time_s"],after_77_steps_s=end["time_s"],
                    final_time_s=final["time_s"],resumed_steps=321,retained_active_trajectory=True,
                    physics_encoders_and_contacts_identical=True,desktop_to_cli_to_desktop=True,
                    cli_guard_forbids_qt_and_opengl=True,stream_eof_wrote_nothing=True,
                    rejects_wrong_model_and_corruption=True,existing_output_untouched=True,concurrent_writer_untouched=True,
                    input_sha256=sha256(original).hexdigest(),project_unchanged=True)
    finally:
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="双轴 移交 ") as tmp:
        data=check(Path(tmp))
    text=json.dumps(data,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(text+"\n","utf8")
    print(text)
