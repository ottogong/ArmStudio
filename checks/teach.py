"""在正常控制器记录手动、手柄和轨迹目标，核对 CLI 与脚本子进程的逐步复演。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.control import Session
from studio.gamepad import Binding, Jog, PadState
from studio.motion_replay import MotionReplay
from studio.project import Project
from studio.scripting import ScriptRunner, execute_script
from studio.teach import export_teach, teach_segments
from studio.workbench_runs import read_segments


class Observer(Session):
    def __init__(self, project):
        super().__init__(project)
        self.history = []

    def step(self):
        super().step()
        self.history.append(np.concatenate((self.engine.data.qpos, self.engine.data.qvel,
                                            self.engine.data.ctrl)).copy())


def verify(root):
    project = Project.open(ROOT/"examples/Arm500_R2").save_as(root/"r2")
    with Observer(project) as source:
        assert not source.teach.active
        source.set_target("J1",.53)
        path = source.teach.start()
        source.set_target("J2",1.63)
        source.set_target("J2",1.65)
        source.set_target("J2",1.65)
        source.pause()
        source.start()
        source.advance(3)
        source.set_target("jaw",.005)
        source.advance(6)
        source.set_target("jaw",.006)
        jog = Jog(source)
        jog.arm([Binding("LX","J1",.5),Binding("LY","jaw",.008)],.1)
        jog.poll(PadState({},False))
        for _ in range(12):
            source.advance(7)
            jog.poll(PadState({"LX":.85,"LY":-.8},True))
        jog.release()
        source.schedule([(.056,dict(J2=1.68,J3=-2.13))])
        source.advance(39)
        source.set_target("J1",.59)  # 结束时刻仍有新目标，没有额外物理步。
        assert source.teach.stop("用户结束") == path
        assert source.teach.stop() is None
        truth = np.stack(source.history)
        last_control = source.engine.data.ctrl.copy()
    rows = [json.loads(l) for l in path.read_text(encoding="utf8").splitlines()]
    commands = [(r["tick"],r["joint"],r["value"]) for r in rows if r["event"]=="target"]
    assert commands[:4] == [(0,"J2",1.63),(0,"J2",1.65),(3,"jaw",.005),(9,"jaw",.006)]
    assert all(k!="jaw_follower" for _,k,_ in commands)
    assert rows[-1]["tick"] == commands[-1][0] == len(truth)
    assert rows[0]["teach"]["initial_targets"]["J1"] == .53
    summaries = teach_segments(path)
    assert len(summaries)==1 and summaries[0]["reproducible"] and summaries[0]["changes"]==len(commands)
    normal_log = path.with_name("oldscript.jsonl")
    normal_log.write_text('{"event":"start","t":0,"script":"old.py"}\n',encoding="utf8")
    try:
        teach_segments(normal_log)
    except ValueError as exc:
        assert "每次目标" in str(exc)
    else:
        raise AssertionError("普通运行日志缺少逐步目标")
    fields = {"qpos","joints","tip","contacts","objects","sensors"}
    assert all(fields.issubset(r) and len(r["qpos"])==12 for r in rows if r["event"]=="sample")
    info = {}
    analysis = read_segments(path,replay_info=info)
    assert len(analysis)==1 and analysis[0].samples and analysis[0].samples[-1]["encoders"]
    movie = MotionReplay(path)
    try:
        movie.seek(0,10)
        assert np.allclose(movie.state()["qpos"],truth[-1,:12])
    finally:
        movie.close()
    script = export_teach(project,path,name="复演测试.py")
    assert script.relative_to(project.root).as_posix() in Project.open(project.root).data["scripts"]
    try:
        export_teach(project,path,name="复演测试")
    except FileExistsError:
        pass
    else:
        raise AssertionError("同名文件应被保留")
    with Observer(project) as direct:
        execute_script(script,direct,project.root)
        np.testing.assert_array_equal(truth,direct.history)
        np.testing.assert_array_equal(last_control,direct.engine.data.ctrl)
    with Observer(project) as worker:
        output = []
        run = ScriptRunner(worker,output.append)
        run.start(script)
        try:
            limit = monotonic()+25
            while run.active and monotonic()<limit:
                run.poll()
                sleep(.001)
            assert not run.active and output[-1]=="脚本完成",output
        finally:
            run.stop()
        np.testing.assert_array_equal(truth,worker.history)
        np.testing.assert_array_equal(last_control,worker.engine.data.ctrl)
        generated_run = [json.loads(l) for l in run.last_record.read_text(encoding="utf8").splitlines()]
        assert any(r["event"]=="reset" for r in generated_run)
        assert fields.issubset(generated_run[-2]) and generated_run[-1]["t"]==rows[-1]["t"]
        mid = worker.teach.start()
        worker.set_target("J2",1.7)
        worker.wait(.012)
        worker.reset()
        assert not worker.teach.active and json.loads(mid.read_text(encoding="utf8").splitlines()[-1])["result"]=="仿真复位"
        assert not teach_segments(mid)[0]["reproducible"]
        review = export_teach(project,mid,name="中途示教")
        before = worker.engine.data.qpos.copy()
        try:
            execute_script(review,worker,project.root)
        except RuntimeError as exc:
            assert "自由物体" in str(exc)
        else:
            raise AssertionError("任意初态不得冒充可复演")
        np.testing.assert_array_equal(before,worker.engine.data.qpos)
        instant = worker.teach.start()
        worker.stop()
        assert teach_segments(instant)[0]["end"]==0
        short = export_teach(project,instant)
        execute_script(short,worker,project.root)
        assert worker.clock==0
        close_path = worker.teach.start()
    assert json.loads(close_path.read_text(encoding="utf8").splitlines()[-1])["result"]=="关闭仿真会话"
    project.data["scene"][1]["mass"] += .001
    with Observer(project) as wrong:
        wrong.step()
        t = wrong.clock
        before = wrong.engine.data.qpos.copy()
        try:
            execute_script(script,wrong,project.root)
        except ValueError as exc:
            assert "模型" in str(exc)
        else:
            raise AssertionError("不同模型不能执行示教")
        assert wrong.clock==t and np.array_equal(before,wrong.engine.data.qpos)
    return dict(source="本地仿真，软件注入 PadState 并通过正常 Jog 和 Session 控制",
                sampled_frames=sum(r["event"]=="sample" for r in rows),
                original_changes=len(commands), duration_s=rows[-1]["t"], physics_steps=len(truth),
                dofs=dict(qpos=12,qvel=11,actuators=4), max_per_step_replay_difference=0.,
                cli_and_worker_bitwise_equal=True, follower_feedback_only=True, archive_playable=True,
                analysis_accepted=True, sub_sample_changes_preserved=True, same_tick_order_preserved=True,
                final_command_preserved=True, changed_model_rejected_before_reset=True,
                nonreset_start_review_only=True, early_stop_reset_close_finalized=True)


if __name__=="__main__":
    with TemporaryDirectory() as folder:
        result = verify(Path(folder))
    out=json.dumps(result,indent=2,ensure_ascii=False)
    (ROOT/"evidence/teach.json").write_text(out+"\n",encoding="utf8")
    print(out)
