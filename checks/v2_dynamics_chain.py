"""独立核算 V2 松开屏幕手柄后的每一步，对照临时传动、检查点与跨段 F5 回放。"""
import argparse
from contextlib import ExitStack, closing
import json
from math import ceil, dist, radians
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

import mujoco as mj
import numpy as np

APP = Path(os.environ.get("ARMSTUDIO_CHAIN_TEST_APP", Path(__file__).resolve().parents[1]))
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, default=APP)
    parser.add_argument("--baseline", action="store_true", help="只量测已知偏差，用于检查修订前源码")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    APP = args.app.resolve()
    os.environ["ARMSTUDIO_CHAIN_TEST_APP"] = str(APP)  # Keep Windows spawn on the same source snapshot.
sys.path.insert(0, str(APP))
from studio.checkpoint import open_checkpoint, save
from studio.control import Session
from studio.example_workspace import copy_template
from studio.gamepad import Binding, Jog, PadState
from studio.motion_replay import MotionReplay
from studio.motion_trial import trial
from studio.scripting import ScriptRunner
from studio.scene import make_object
from studio.run_project import stage_run


def ticks(seconds, dt):
    return ceil(seconds / dt - 1e-10)


def velocity_release(s):
    jog = Jog(s)
    jog.arm([Binding("LX", "J1", .5)], .1)
    jog.poll(PadState())
    for _ in range(5):
        s.advance(max(1,round(.02/s.dt)))
        jog.poll(PadState({"LX": .55}, True))
    s.advance(max(1,round(.02/s.dt)))
    before = s.joints()["J1"]["velocity"]
    jog.poll(PadState())
    jog.release()
    s.pause()
    j = s.joints()["J1"]
    assert j["velocity"] == before and before > .02 and j["target"] == j["value"]
    assert j["drive"]["rate_velocity"] == 0
    return before


def active(s):
    m,d=s.engine.model,s.engine.data
    mode=mj.mjtState.mjSTATE_INTEGRATION
    values=np.empty(mj.mj_stateSize(m,mode))
    mj.mj_getState(m,d,values,mode)
    return values


def pinion(s):
    e=s.engine if hasattr(s,"engine") else s
    return np.array([e.data.geom_xpos[e.model.geom(n+"_pinion_M3x6_visual").id] for n in ("J1","J2")])


def run_case(root, dt, baseline, extreme=False):
    def prepare(p):
        p.data.pop("transmission")
        p.data["timestep"]=dt
        for sensor in p.data["sensors"]:
            if "rate_hz" in sensor:
                sensor["rate_hz"]=min(sensor["rate_hz"],1/dt)
        obj=make_object("trial_post","obstacle")
        obj.update(pos=[.336,.133,.07],size=[.012,.012,.14])
        if not extreme:
            p.data["scene"].append(obj)
    p=copy_template(APP/"examples/V2_J1_J2",root/f"{dt}-{extreme}",prepare=prepare)
    with Session(p) as arm:
        if extreme:
            cap=dict(speed_rad_s=radians(3600),acceleration_rad_s2=radians(36000),backlash_rad=0.,torque_nm=3.)
            arm.transmission(dict(enabled=True,payload_kg=5.,J1=cap,J2=cap))
            goal,t,tail=dict(J1=radians(118),J2=radians(160)),.1,1.65
        else:
            arm.transmission(dict(enabled=True,payload_kg=1.5))
            goal,t,tail=dict(J1=radians(10),J2=radians(75)),.8,.35
        v=velocity_release(arm)
        clock = arm.clock
        keep=root/"松手.armstate"
        save(arm,keep)
        with open_checkpoint(arm,keep) as restored, arm.fork() as shadow, ExitStack() as children:
            delta0=float(np.max(np.linalg.norm(pinion(restored)-pinion(arm),axis=1)))
            started=monotonic()
            r=trial(shadow,[(t,goal)],settle_s=tail,max_samples=10000)
            used=monotonic()-started
            assert r.complete and len(r.samples) == r.steps+1, r.message
            maxstate=maxq=maxv=maxgoal=maxp=maxfk=maxmid=0.
            mid=None
            first_contact=first_limit=None
            arm.schedule([(t,goal)])
            restored.schedule([(t,goal)])
            end=ticks(t,dt)
            total=end+ticks(tail,dt)
            for i in range(total+1):
                if i:
                    arm.step()
                    restored.step()
                    if mid is not None: mid.step()
                if i==end//3:
                    midfile=root/"轨迹中途.armstate"
                    save(arm,midfile)
                    mid=children.enter_context(open_checkpoint(restored,midfile))
                    assert mid.trajectory_active and mid.transmission()==arm.transmission()
                if mid is not None:
                    maxmid=max(maxmid,float(np.max(abs(active(arm)-active(mid)))))
                if i==end:
                    pending=arm.trajectory_active
                if i>=len(r.samples):
                    continue
                j=arm.joints()
                actual=np.array([j[n]["value"] for n in ("J1","J2")])
                row=r.samples[i]
                targets={n:item["target"] for n,item in j.items()}
                maxq=max(maxq,float(np.max(abs(actual-row.qpos))))
                maxgoal=max(maxgoal,max(abs(targets[n]-row.targets[n]) for n in targets))
                maxv=max(maxv,max(abs(j[n]["velocity"]-row.velocity[n]) for n in j))
                maxfk=max(maxfk,dist(row.target_tip,arm.engine.forward(targets)["pos"]))
                maxp=max(maxp,dist(row.tip,arm.pose()["pos"]))
                maxstate=max(maxstate,float(np.max(abs(active(arm)-active(restored)))))
                if first_limit is None:
                    for n,axis in j.items():
                        lo,hi=arm.engine.model.joint(n).range
                        excess=float(axis["value"]-min(hi,max(lo,axis["value"])))
                        if abs(excess)>1e-8:
                            first_limit=(i,n,excess)
                            break
                if first_contact is None and arm.engine.data.ncon:
                    touch=min(arm.contacts(),key=lambda h:h["distance"])
                    first_contact=(i,tuple(sorted((touch["a"],touch["b"]))),touch["point_world_m"],touch["distance"])
            first=None if not r.first_hit else (r.first_hit["step"],r.first_hit["pair"],r.first_hit["pos"],r.first_hit["distance"])
            bound=None if not r.first_limit else (r.first_limit["step"],r.first_limit["joint"],r.first_limit["excess"])
            assert first_contact==first and first_limit==bound
            assert (first_limit if extreme else first_contact)
            assert maxq==maxv==maxgoal==maxp==maxstate==maxmid==0 and maxfk<1e-12
            final=dist(r.samples[-1].tip,arm.pose()["pos"])
            if not baseline:
                assert not pending and r.steps==total and final==0 and delta0<1e-12
            return dict(dt_s=dt, extreme=extreme, release_velocity_rad_s=v, clock_at_release_s=clock,
                        reported_steps=r.steps, expected_steps=total, pending_when_command_should_end=pending,
                        first_hit=first_contact,first_limit=first_limit,
                        initial_restored_gear_error_mm=1000*delta0,max_checkpoint_state_delta=maxstate,
                        mid_trajectory_restore_step=end//3,max_midpoint_checkpoint_delta=maxmid,
                        max_qpos_delta_rad=maxq,max_velocity_delta_rad_s=maxv,max_target_delta_rad=maxgoal,
                        max_tip_fk_delta_m=maxfk,max_tip_feedback_delta_m=maxp,final_delta_mm=final*1000,
                        trial_wall_s=used)


SCRIPT = """import json
def observe(label):
    st = arm.state()
    drive = arm.transmission()
    print(json.dumps(dict(label=label,t=st['time'],joints=st['joints'],tip=st['tip']['pos'],cfg=drive)))
arm.trajectory([(2.096, {'J1':.3,'J2':1.5})])
observe("end")
arm.wait(.311)
observe("tail")
arm.transmission({'enabled':True,'payload_kg':.3,'J1':{'torque_nm':.45}})
arm.set_target('J1',.8)
arm.wait(.017)
observe("loaded")
arm.transmission({'enabled':False,'payload_kg':0.})
observe("direct")
"""


def pump(s, script, batch):
    runner=ScriptRunner(s,lambda _:None)
    runner.start(script,command_clock=True)
    stop=monotonic()+30
    start=s.clock
    once=True
    try:
        while runner.active:
            assert monotonic()<stop, "F5 运行超时"
            runner.poll()
            if runner.active and runner.until is not None:
                if once:
                    s.pause()
                    runner.advance_clock(25)
                    assert s.clock==start
                    s.step()
                    s.start()
                    once=False
                runner.advance_clock(batch)
            elif runner.active:
                runner.pipe.poll(.003)
    finally:
        if runner.active: runner.stop()
    assert runner.last_result=="脚本完成"
    return runner.last_record


def f5(root, baseline):
    p=copy_template(APP/"examples/V2_J1_J2",root/"长时钟")
    script=p.root/"scripts/跨段对照.py"
    script.write_text(SCRIPT,encoding="utf8")
    with Session(p) as warm:
        warm.transmission(dict(payload_kg=.2))
        warm.wait(100.)
        velocity_release(warm)
        start=warm.clock
        expected=[]
        profiles=[]
        with warm.fork() as ref:
            def add():
                expected.append((ref.clock,ref.joints(),ref.pose()["pos"],pinion(ref)))
                profiles.append(ref.transmission())
            ref.trajectory([(2.096,{"J1":.3,"J2":1.5})])
            add()
            ref.wait(.311)
            add()
            ref.transmission(dict(enabled=True,payload_kg=.3,J1={"torque_nm":.45}))
            ref.set_target("J1",.8)
            ref.wait(.017)
            add()
            ref.transmission(dict(enabled=False,payload_kg=0.))
            add()
        batches=[]
        for batch in (1,189):
            with warm.fork() as s:
                log=pump(s,script,batch)
            rows=[json.loads(raw) for raw in log.read_bytes().splitlines()]
            out=[json.loads(row["text"]) for row in rows if row["event"]=="output"]
            assert [o["label"] for o in out]==["end","tail","loaded","direct"]
            extra=[round((o["t"]-ref[0])/warm.dt) for o,ref in zip(out,expected)]
            tip_delta=[dist(o["tip"],ref[2])*1000 for o,ref in zip(out,expected)]
            assert [o["cfg"] for o in out]==profiles
            # Without a render call, seeking must already orient the two visible gears.
            with closing(MotionReplay(log)) as replay:
                assert len(replay.segments)==3
                ends=[x["end"] for x in replay.segments]
                tzero=[x["start"] for x in replay.segments]
                replay_profile=[]
                visual_delta=0.
                for i,k in enumerate((1,2,3)):
                    replay.seek(i,ends[i])
                    sample=replay.state()
                    replay_profile.append(sample.get("transmission"))
                    for axis in ("J1","J2"):
                        joint=sample["joints"][axis]
                        assert joint["value"]==replay._engine.data.qpos[replay._engine._joints[axis].q]
                    old=pinion(replay._engine)
                    replay._engine._sync_pinions(replay._engine.data)
                    visual_delta=max(visual_delta,float(np.linalg.norm(old-pinion(replay._engine),axis=1).max()))
                complete_segments=all(abs(ends[i]-out[k]["t"])<1e-8 for i,k in enumerate((1,2,3)))
                segments_match=replay_profile==[profiles[k] for k in (1,2,3)]
            if not baseline:
                assert extra==[0,0,0,0] and max(tip_delta)==0
                assert all(row["joints"]==ref[1] for row,ref in zip(out,expected))
                assert tzero[1:]==[0.,0.] and complete_segments and segments_match and visual_delta<1e-12
            batches.append(dict(batch=batch, first_command_steps=round((out[0]["t"]-start)/warm.dt),
                                sync_command_steps=round((expected[0][0]-start)/warm.dt),
                                delta_from_sync_steps=extra, tip_delta_mm=tip_delta,
                                recovered_all_segment_settings=segments_match, captured_all_segment_ends=complete_segments,
                                segment_start=tzero,segment_end=ends,seek_gear_error_mm=visual_delta*1000))
        stage,recovered=stage_run(log,root/"只从运行记录重建")
        try:
            restored=stage.publish()
            assert recovered.transmission()==warm.transmission() and restored.data["transmission"]["payload_kg"]==.2
            np.testing.assert_array_equal(active(recovered),active(warm))
            recovered_script=restored.root/restored.data["scripts"][0]
            assert recovered_script.read_bytes()==script.read_bytes()
            newlog=pump(recovered,recovered_script,189)
            repeat=[json.loads(r["text"]) for line in newlog.read_bytes().splitlines()
                    if (r:=json.loads(line))["event"]=="output"]
            assert repeat==out
        finally:
            recovered.close()
            stage.close()
        return dict(actual_warmup_s=start, physical_steps_before_start=round(start/warm.dt),
                    manual_step_while_paused=True,rebuilt_archived_script_outputs_identical=True,scenarios=batches)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="逐步传动核对 ") as folder:
        folder=Path(folder)
        case=[run_case(folder,dt,args.baseline) for dt in (.0005,.002,.003,.005,.01,.02,.05)]
        case.extend(run_case(folder,dt,args.baseline,True) for dt in (.002,.005))
        data=dict(mujoco=mj.__version__,software_controller=True,baseline=args.baseline,
                  trials=case,script=f5(folder,args.baseline))
    text=json.dumps(data,ensure_ascii=False,indent=2)
    if args.report:
        args.report.parent.mkdir(exist_ok=True,parents=True)
        args.report.write_text(text+"\n",encoding="utf8")
    print(text)
