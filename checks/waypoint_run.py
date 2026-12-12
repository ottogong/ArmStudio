"""软件摇杆示教、关键帧微调和桌面试走对照无窗口逐步 JSONL。"""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def tree(path):
    return {p.relative_to(path).as_posix():sha256(p.read_bytes()).digest() for p in path.rglob("*") if p.is_file()}


def read(path):
    with path.open(encoding="utf8") as f:
        rows=[json.loads(line) for line in f]
    assert rows[0]["event"]=="start" and rows[-1]["event"]=="end"
    assert [e["step"] for e in rows[1:-1]]==list(range(rows[-1]["samples"]))
    return rows[0],rows[1:-1],rows[-1]


def check(work,bundle,overlay):
    os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(work/"私有设置")
    os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
    from PySide6 import QtWidgets as W
    from desktop import await_condition
    from teach_keyframes import record
    from studio.checkpoint import save, open_checkpoint
    from studio.headless import open_project
    from studio.project import Project
    from studio.teach_keyframes import Recording, TeachingModel
    from studio.ui import MainWindow
    from studio.waypoint_run import export_waypoints, stream_waypoints
    from studio.waypoints import Plan

    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    p=Project.open(ROOT/"examples/V2_J1_J2").save_as(work/"手柄教学工程")
    host=MainWindow(p)
    host.show()
    host.display_timer.stop()
    host.physics_timer.stop()
    try:
        live=host.session
        log=record(live)
        preview=Recording.read(log).take(TeachingModel.capture(live)).extract()
        i=len(preview.keys)//2
        tick=preview.keys[i]
        q=preview.plan.points[i][1]
        preview=preview.revise({i:(tick,dict(q,J1=q["J1"]+.008))})
        window=host.show_tool("waypoints")
        assert window.import_teaching(preview.plan)
        motion=p.root/"motions"/"已微调的手柄示教.waypoints.json"
        assert window.save_path(motion) and window.open_path(motion)
        checkpoint=p.root/"checkpoints"/"当前现场.armstate"
        save(live,checkpoint)
        initial=tree(p.root)
        stamp=(live.clock,live.command_timestamp,live.engine.data.qpos.tobytes())
        window.trial_btn.click()
        panel=host.tip_drag.trial
        await_condition(lambda:panel.result or panel.failed,"桌面三维试走未完成",25)
        gui=panel.result
        assert gui and gui.complete,panel.clock.text()
        assert stamp==(live.clock,live.command_timestamp,live.engine.data.qpos.tobytes())
    finally:
        host.close()

    # Cold API/CLI processes: the ordinary -m command also runs with the installed interpreter below.
    script=work/"禁止图形模块.py"
    script.write_text('''import sys,runpy
class Cold:
    def find_spec(self,name,*args):
        if name.split(".")[0] in {"PySide6","shiboken6","glfw","OpenGL"} or name in {"mujoco.glfw","mujoco.egl","mujoco.osmesa"}:
            raise AssertionError(name)
sys.meta_path.insert(0,Cold())
sys.path.insert(0,sys.argv.pop(1))
runpy.run_module("studio.waypoint_run",run_name="__main__")
''',"utf8")
    def cmd(command,code=0):
        env={k:v for k,v in os.environ.items() if not k.upper().startswith(("MUJOCO_","ARMSTUDIO_NO_RENDER","PYTHONPATH"))}
        run=subprocess.run(command,cwd=work,env=env,capture_output=True,encoding="utf8",timeout=50)
        assert run.returncode==code,(run.returncode,run.stdout[-300:],run.stderr[-1500:])
        return run

    cli=[sys.executable,"-B","-X","utf8",script,ROOT]
    dest=work/"真实逐步数据.jsonl"
    args=[p.root,motion.relative_to(p.root),"--from-checkpoint",checkpoint.relative_to(p.root)]
    cmd(cli+args+["--output",dest])
    meta,rows,end=read(dest)
    assert "微调" in meta["teaching_origin"] and end["steps"]==gui.steps
    for sample in gui.samples:
        row=rows[sample.step]
        assert (row["time_s"],row["targets"],row["feedback"],row["tip_world_m"])==(sample.time,sample.targets,sample.feedback,sample.tip)
    assert end["code"]==gui.code and end["end_error_m"]==gui.end_error
    assert rows[0]["phase"]=="initial" and rows[meta["command_end_step"]]["phase"]=="motion" and rows[-1]["phase"]=="settle"
    seen=[]
    with ExitStack() as clean:
        reference=clean.enter_context(open_project(p.root))
        state=clean.enter_context(open_checkpoint(reference,checkpoint))
        skeleton=state.engine.data.qpos.tobytes()
        stop=Event()
        def receive(e):
            if e["event"]=="sample":
                seen.append(e["step"])
                if len(seen)==17:
                    stop.set()
        try:
            stream_waypoints(state,motion,receive,cancelled=stop)
        except InterruptedError:
            pass
        else:
            raise AssertionError("取消后仍执行了后续路点")
        assert len(seen)==17 and state.clock==meta["start_sim_s"] and state.engine.data.qpos.tobytes()==skeleton
        # Simulate an allocation failure during JSON encoding, after several complete physics steps.
        encode=json.dumps
        def fail(row,**kwargs):
            if row.get("event")=="sample" and row["step"]==8:
                raise MemoryError("注入内存不足")
            return encode(row,**kwargs)
        failed=work/"不足内存.jsonl"
        try:
            with patch("studio.waypoint_run.json.dumps",new=fail):
                export_waypoints(state,motion,failed)
        except MemoryError:
            pass
        else:
            raise AssertionError("应返回内存不足")
        assert not failed.exists() and not list(work.glob(".armstudio-waypoints-*.tmp"))
        assert state.engine.data.qpos.tobytes()==skeleton
        # Independent replay directly through the controller, with no trial or JSON writer.
        plan,_=Plan.load(motion,state.waypoint_model())
        state.schedule(plan.points,limits=plan.limits)
        for row in rows:
            if row["step"]:
                state.step()
            info=state.state()
            joints=info["joints"]
            assert row["sim_s"]==info["time"] and row["contacts"]==info["contacts"]
            assert row["targets"]=={n:j["target"] for n,j in joints.items() if j["target"] is not None}
            assert row["feedback"]=={n:j["value"] for n,j in joints.items()} and row["tip_world_m"]==info["tip"]["pos"]
    assert tree(p.root)==initial
    cmd(cli+args+["--output",dest],2)
    cmd(cli+args+["--output",failed,"--max-steps","3"],2)
    cmd(cli+args+["--output",failed,"--cancel-file",dest],130)
    assert not failed.exists() and not list(work.glob(".armstudio-waypoints-*.tmp"))
    v1=ROOT/"examples/V1_B125"
    collision=work/"一代接触.jsonl"
    cmd(cli+[v1,"motions/关节往返.waypoints.json","--output",collision])
    h,v1_rows,contact=read(collision)
    hit=contact["first_robot_contact"]
    assert contact["code"]=="collision" and contact["complete"] and 0<hit["step"]<h["command_end_step"]<contact["steps"]
    assert any(sorted((c["a"],c["b"]))==hit["pair"] for c in v1_rows[hit["step"]]["contacts"])
    cmd(cli+[v1,motion,"--output",failed],2)
    assert not failed.exists()
    r2=ROOT/"examples/Arm500_R2"
    with open_project(r2) as s:
        start={n:j["target"] for n,j in s.joints().items() if j["target"] is not None}
        goal=dict(start,J1=start["J1"]+.08)
        capped=work/"限速及从动夹爪.waypoints.json"
        Plan(s.waypoint_model(),[(.04,goal)],limits={"J1":{"speed":.3}}).save(capped)
    r2_trace=work/"限速逐步.jsonl"
    cmd(cli+[r2,capped,"--output",r2_trace,"--settle","0"])
    rh,rrows,re=read(r2_trace)
    assert rh["requested_waypoint_s"]==[.04] and rh["effective_waypoint_s"][0]>=.3999999
    assert rh["command_end_step"]==re["steps"] and rrows[-1]["phase"]=="motion"
    assert rh["joint_units"]["jaw_follower"]=="m" and "jaw_follower" in rrows[-1]["feedback"]
    assert "jaw_follower" not in rrows[-1]["targets"]
    portable=None
    if bundle:
        root=work/"便携实验"
        shutil.copytree(bundle,root)
        if overlay:
            for name in ("waypoint_run.py","motion_trial.py"):
                shutil.copyfile(ROOT/"studio"/name,root/"studio"/name)
        packaged=work/"包内解释器复验.jsonl"
        cmd([root/"runtime/python.exe","-B","-X","utf8","-m","studio.waypoint_run",*args,"--output",packaged])
        assert packaged.read_bytes()==dest.read_bytes()
        portable=dict(bundle=json.loads((root/"portable-manifest.json").read_bytes())["application_git_commit"],
                      overlay=["waypoint_run.py","motion_trial.py"] if overlay else [],equal_jsonl_bytes=dest.stat().st_size)
    return dict(geometry="V2 裸臂，软件手柄示教并微调中间关键帧；V1 内置往返路线",
                platform=app.platformName(),start_sim_s=meta["start_sim_s"],teaching_keyframes=len(preview.keys),
                gui_samples=len(gui.samples),raw_samples=len(rows),step_s=meta["dt_s"],
                command_duration_s=end["command_duration_s"],elapsed_s=end["elapsed_s"],
                max_gui_sample_delta=0,each_target_feedback_tip_and_contact_matches=True,source_unchanged=True,
                v1_first_robot_contact=hit,v1_final_step=contact["steps"],memory_error_at_step=8,
                cancelled_after_samples=len(seen),new_files_after_failure=0,portable=portable,
                r2_requested_s=rh["requested_waypoint_s"][0],r2_speed_limited_s=re["command_duration_s"],
                r2_passive_feedback_only=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portable",type=Path)
    parser.add_argument("--overlay-source",action="store_true",help="在 R6 临时副本只补两个试走源文件")
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="路点无窗口复算 ") as tmp:
        result=json.dumps(check(Path(tmp),args.portable,args.overlay_source),ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(result+"\n","utf8")
    print(result)
