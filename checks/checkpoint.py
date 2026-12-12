"""从 R2 双侧接触运动中保存现场，迁移工程后跨进程继续并与原试验逐步比较。"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import mujoco as mj
import numpy as np
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import action, await_condition
from studio import checkpoint
from studio.control import Session
from studio.project import Project
from studio.ui import MainWindow


def step_digest(s):
    engine=s.engine
    integr=np.empty(mj.mj_stateSize(engine.model,checkpoint.INTEGRATION))
    mj.mj_getState(engine.model,engine.data,integr,checkpoint.INTEGRATION)
    h=sha256(integr.tobytes())
    h.update(json.dumps([s.contacts(),s.joints(),s.sensors(),s._motion],
                        sort_keys=True,allow_nan=False).encode())
    return h.hexdigest()


def child(folder, file):
    with Session.load(folder) as baseline, checkpoint.open_checkpoint(baseline,file) as s:
        assert s.status=="paused" and s.trajectory_active
        trace=[step_digest(s)]
        for _ in range(500):
            s.step()
            trace.append(step_digest(s))
        return trace


def grip(folder,sample):
    project=Project.open(ROOT/"examples/Arm500_R2").save_as(folder/"原工位")
    file=project.root/"checkpoints"/"双侧接触.armstate"
    trace=[]
    info={}
    with Session(project) as s:
        step=s.step
        def measured_step():
            step()
            if not trace and s.clock>=4.037:
                contacts=[c for c in s.contacts() if "cube" in (c["a"],c["b"]) and c["normal_force_n"]]
                pads={g for c in contacts for g in (c["a"],c["b"]) if g in ("left_pad","right_pad")}
                assert len(pads)==2 and s.trajectory_active
                cube=next(j for j in range(s.engine.model.njnt)
                          if s.engine.model.jnt_bodyid[j]==s.engine.model.body("__scene_cube").id)
                addr=s.engine.model.jnt_dofadr[cube]
                speed=float(np.linalg.norm(s.engine.data.qvel[addr:addr+3]))
                assert speed>.01 and np.any(s.engine.data.qacc_warmstart)
                held={k:v["time"] for k,v in s.sensors().items() if v["time"]<s.clock}
                assert held
                info.update(time_s=s.clock,block_speed_mm_s=speed*1000,contact_pads=sorted(pads),
                            sensor_sample_times=held,transition_count=500)
                checkpoint.save(s,file)
                if sample:
                    sample.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(file,sample)
            if file.exists() and len(trace)<=500:
                trace.append(step_digest(s))
        s.step=measured_step
        runpy.run_path(str(project.root/"scripts/04_grip_transfer.py"),init_globals={"arm":s})
    moved=folder/"已迁移的机械臂"
    project.root.rename(moved)
    file=moved/"checkpoints"/file.name
    proc=subprocess.run([sys.executable,__file__,"--child",str(moved),str(file)],capture_output=True,
                        encoding="utf8",errors="replace",check=True)
    assert json.loads(proc.stdout)==trace and len(trace)==501
    info.update(digest=sha256("".join(trace).encode()).hexdigest(),file_bytes=file.stat().st_size)
    with Session.load(moved) as ref:
        original=step_digest(ref)
        doc=json.loads(file.read_bytes())
        doc["payload"]["clock"]+=1
        bad=file.with_name("损坏.armstate")
        bad.write_text(json.dumps(doc),encoding="utf8")
        for rehash in (False,True):
            if rehash:
                doc["sha256"]=sha256(checkpoint._json(doc["payload"])).hexdigest()
                bad.write_text(json.dumps(doc),encoding="utf8")
            try:
                checkpoint.open_checkpoint(ref,bad)
            except ValueError:
                pass
            else:
                raise AssertionError("损坏或时钟不符的现场可恢复")
            assert step_digest(ref)==original
        ref.engine.model.opt.gravity[2]=-.1
        try:
            checkpoint.open_checkpoint(ref,file)
        except ValueError:
            pass
        else:
            raise AssertionError("修改了模型重力仍能恢复")
    return info


def gui(folder,screenshot):
    app=W.QApplication.instance() or W.QApplication([])
    p=Project.open(ROOT/"examples/bench").save_as(folder/"现场修改器")
    host=MainWindow(p)
    host.show()
    editor=host.show_tool("editor")
    result={}
    try:
        script=p.root/"scripts"/"续算.py"
        script.write_text("print('restored start', arm.state()['time'])\narm.wait(.08)\n",encoding="utf8")
        editor.open_path(script)
        editor.code.appendPlainText("# 待保存的分支")
        host.session.set_target("shoulder",.36)
        host.session.wait(.154)
        host.session.pause()
        host.session.set_target("shoulder",-.18)
        original=step_digest(host.session)
        file=p.root/"checkpoints"/"中文实验.armstate"
        with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(file),"")):
            action(host,"save_checkpoint")
        assert file.is_file() and original==step_digest(host.session)
        host.session.wait(.26)
        host.session.pause()
        before_cancel=step_digest(host.session)
        with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(file),"")),patch.object(
                W.QMessageBox,"question",return_value=W.QMessageBox.StandardButton.Cancel):
            action(host,"restore_checkpoint")
        assert step_digest(host.session)==before_cancel
        with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(file),"")),patch.object(
                W.QMessageBox,"question",return_value=W.QMessageBox.StandardButton.Yes):
            action(host,"restore_checkpoint")
        assert host.session.status=="paused" and step_digest(host.session)==original
        assert editor.code.document().isModified() and "待保存的分支" in editor.code.toPlainText()
        host.script_clock.setChecked(True)
        editor.activateWindow()
        QTest.keyClick(editor.code,C.Qt.Key.Key_F5)
        await_condition(lambda:host.runner.last_record and not host.runner.active,"恢复后未能运行自己的 F5")
        lines=[json.loads(x) for x in host.runner.last_record.read_text(encoding="utf8").splitlines()]
        assert lines[-1]["result"]=="脚本完成" and "restored start 0.154" in host.console.toPlainText()
        assert abs(host.session.clock-.234)<1e-8
        editor.close()
        host.activateWindow()
        await_condition(lambda:not host.viewport.image.isNull() and not host.viewport.dirty,"未看到恢复后的主窗口")
        if screenshot:
            host.grab().save(str(screenshot))
        result.update(saved_at_s=.154,branch_end_s=host.session.clock,dirty_script_retained=True,
                      cancel_preserves_later_state=True,loaded_in_paused_state=True)
    finally:
        editor.code.document().setModified(False)
        host.close()
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--child",nargs=2,type=Path)
    for option in ("report","screenshot","sample"):
        parser.add_argument("--"+option,type=Path)
    args=parser.parse_args()
    if args.child:
        print(json.dumps(child(*args.child)))
    else:
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            result=dict(r2=grip(folder,args.sample),desktop=gui(folder,args.screenshot))
            print(json.dumps(result,ensure_ascii=False,indent=2))
            if args.report:
                args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
