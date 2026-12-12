"""从正常场景生成动力学试跑，验证自由落块、完整状态复制、取消与原始姿态回放。"""
import argparse
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

import mujoco as mj
import numpy as np
from PySide6 import QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.collision_planning import CheckedExecution, FrozenScene, plan
from studio.control import Session
from studio.motion_replay import MotionReplay
from studio.path_rehearsal import prepare, rehearse
from studio.project import Project
from studio.ui import MainWindow


def integration(session):
    m,d=session.engine.model,session.engine.data
    flag=mj.mjtState.mjSTATE_INTEGRATION
    state=np.empty(mj.mj_stateSize(m,flag))
    mj.mj_getState(m,d,state,flag)
    return state


def check_nonzero(folder):
    project=Project.open(ROOT/"examples/xy_obstacle").save_as(folder/"当前现场")
    with Session(project) as s:
        s.set_target("y",.012)
        s.wait(.156)
        s.pause()
        assert np.any(s.engine.data.qvel) and np.any(s.engine.data.qacc_warmstart)
        scene=FrozenScene(s)
        route=plan(scene,{"x":.026,"y":.014},search=False)
        assert route.ok,route.message
        before=integration(s)
        encoders=s.sensors()
        loads=s.joints()
        with prepare(s,scene,route) as shadow:
            assert np.array_equal(integration(shadow),before) and shadow.sensors()==encoders and shadow.joints()==loads
            result=rehearse(shadow,route)
            assert result.status=="complete" and result.start>.15
            assert np.array_equal(integration(s),before) and s.sensors()==encoders and s.joints()==loads
            live=CheckedExecution(scene,route,s)
            while not live.done:
                live.step()
            assert live.steps==result.steps
            for key in ("qpos","qvel","ctrl","qacc_warmstart"):
                assert np.array_equal(getattr(s.engine.data,key),getattr(shadow.engine.data,key)),key
            assert s.sensors()==shadow.sensors() and s.joints()==shadow.joints()
        try:
            prepare(s,scene,route)
        except ValueError:
            pass
        else:
            raise AssertionError("过期现场仍能试跑")
        now=FrozenScene(s)
        route=plan(now,{"x":.03,"y":.018},search=False)
        assert route.ok
        existing=set((project.root/"runs").glob("*.jsonl"))
        n=0
        def cancel():
            nonlocal n
            n+=1
            return n>=5
        with prepare(s,now,route) as shadow:
            try:
                rehearse(shadow,route,cancel)
            except InterruptedError:
                pass
            else:
                raise AssertionError("未中止试跑")
        assert set((project.root/"runs").glob("*.jsonl"))==existing
        assert not list((project.root/"runs").glob("*.partial"))
        return dict(start_s=result.start,end_s=result.end,steps=result.steps,peak_error=result.max_error,
                    bitwise_equal=["qpos","qvel","ctrl","qacc_warmstart"],encoder_and_load_counters_equal=True,
                    stale_rejected=True,cancel_not_published=True)


def falling(folder,screenshot,archive):
    p=Project.open(ROOT/"examples/xy_obstacle").save_as(folder/"自由落块")
    cube=next(o for o in p.data["scene"] if o["kind"]=="block")
    cube["pos"]=[-.075,0.,.095]
    p.save()
    host=MainWindow(p)
    host.show()
    try:
        ui=host.show_tool("planning")
        QTest.qWait(50)
        ui.table.cellWidget(0,2).setValue(20)
        ui.line_button.click()
        await_condition(lambda:not ui.worker,"几何试算没有完成")
        assert ui.result.ok and not ui.result.hits,ui.detail.text()
        start=integration(host.session)
        ui.rehearse_button.click()
        await_condition(lambda:not ui.shadow_job,"副本试跑没有结束",30)
        report=ui.last_rehearsal
        assert report and report.status=="contact",ui.detail.text()
        hit=report.contacts[0]
        assert "probe" in hit["pair"] and cube["name"] in hit["pair"] and hit["kind"]=="block"
        assert np.array_equal(integration(host.session),start) and host.session.clock==0
        ui.open_rehearsal.trigger()
        replay=host.show_tool("replay")
        await_condition(lambda:replay.replay and abs(replay.time_s-report.end)<1e-8 and
                        not replay.viewport.image.isNull() and not replay.viewport.dirty,"命中姿态未绘出")
        if screenshot:
            assert replay.grab().save(str(screenshot))
        rows=[json.loads(line) for line in report.log.read_text(encoding="utf8").splitlines()]
        assert rows[0]["source"]=="path_rehearsal" and rows[-2]["status"]=="contact"
        last=next(row for row in reversed(rows) if row["event"]=="sample")
        assert last["objects"][cube["name"]][2]<cube["pos"][2]-.005
        session=host.session
        ui.execute.click()
        await_condition(lambda:ui.execution and ui.execution.done,"正常执行未结束")
        assert ui.execution.steps==report.steps and ui.execution.contacts==report.contacts
        assert np.array_equal(session.engine.data.qpos,last["qpos"])
        if archive:
            archive.mkdir(parents=True,exist_ok=True)
            target=archive/"falling-block.jsonl"
            shutil.copyfile(report.log,target)
            model=Path(rows[0]["motion"]["archive"])
            (archive/model.parent).mkdir(exist_ok=True)
            shutil.copyfile(report.log.parent/model,archive/model)
            moved=MotionReplay(target)
            moved.close()
        return dict(geometry=ui.result.code,steps=report.steps,contact_s=report.end,contact=hit,
                    start_cube_z_m=cube["pos"][2],observed_cube_z_m=last["objects"][cube["name"]][2],
                    live_equal_to_rehearsal=True,main_unchanged_until_explicit_execution=True)
    finally:
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--screenshot",type=Path)
    parser.add_argument("--archive",type=Path)
    args=parser.parse_args()
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp:
        folder=Path(tmp)
        result=dict(nonzero=check_nonzero(folder),falling=falling(folder,args.screenshot,args.archive))
    output=json.dumps(result,indent=2,ensure_ascii=False)
    if args.report:
        args.report.write_text(output+"\n",encoding="utf8")
    print(output)
