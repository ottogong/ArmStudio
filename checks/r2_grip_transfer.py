"""逐个物理步独立核验 R2 的双侧受力、夹运、释放，再从正式 JSONL 回读。"""
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import mujoco as mj
import numpy as np
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.control import Session
from studio.motion_replay import MotionReplay
from studio.project import Project
from studio.scripting import ScriptRunner

PHASES = ("张开并从侧面进入", "合爪", "水平夹运", "张开释放", "退开")
ARCHIVE = ROOT/"assets/motion/r2-grip/transfer.jsonl"


class ContactObserver:
    """在外部读取动力学求解结果，脚本只能通过 arm 发送目标。"""
    def __init__(self, arm):
        self.arm = arm
        self.phase = "准备"
        self.samples = {name: [] for name in (*PHASES,self.phase)}
        self.messages = []
        m = arm.engine.model
        self.ids = {key:m.geom(key).id for key in ("cube","left_pad","right_pad","table")}

    def on_output(self, message):
        self.messages.append(message)
        if message in PHASES:
            self.phase = message

    def measure(self):
        arm = self.arm
        model, data = arm.engine.model, arm.engine.data
        ids = self.ids
        normal = {"left_pad":0., "right_pad":0., "table":0.}
        inward = {k:np.zeros(3) for k in ("left_pad","right_pad")}
        touching = set()
        for i,c in enumerate(data.contact):
            if ids["cube"] not in (c.geom1,c.geom2):
                continue
            other = c.geom1 if c.geom2 == ids["cube"] else c.geom2
            name = model.geom(other).name
            force = np.zeros(6)
            mj.mj_contactForce(model,data,i,force)
            if force[0] <= 0:
                continue
            touching.add(name)
            if name in normal:
                normal[name] += force[0]
            if name in inward:
                sign = 1 if c.geom2 == ids["cube"] else -1
                inward[name] += sign*force[0]*c.frame[:3]
        n1,n2 = inward.values()
        magnitudes = np.linalg.norm(n1)*np.linalg.norm(n2)
        opposition = float(n1 @ n2 / magnitudes) if magnitudes else 0.
        g = model.geom(ids["cube"])
        cube, tip = data.geom_xpos[g.id], data.site_xpos[model.site("tip").id]
        row = dict(t=arm.clock, xyz=cube.copy(), tip=tip.copy(), force=list(normal.values()),
                   touched=touching, opposition=opposition, jaw=arm.joints()["jaw"]["value"])
        self.samples[self.phase].append(row)


def run(project):
    with Session(project) as arm:
        observer = ContactObserver(arm)
        runner = ScriptRunner(arm, observer.on_output)
        script = project.root/"scripts/04_grip_transfer.py"
        runner.start(script)
        try:
            timeout = monotonic()+45.
            while runner.active:
                if monotonic()>timeout:
                    raise RuntimeError("夹运脚本超时")
                runner.poll()
                if runner.until is not None and arm.clock+1e-10 < runner.until:
                    arm.step()
                    observer.measure()
                elif runner.active:
                    sleep(.0004)
        finally:
            if runner.active:
                runner.stop()
        assert observer.messages[-1] == "脚本完成", observer.messages
        src = runner.last_record
        return observer,src


def read_results(observer):
    phases = observer.samples
    carry, retreat = phases["水平夹运"],phases["退开"]
    assert len(carry)==1000 and len(retreat)==725
    normal = np.array([s["force"] for s in carry])
    assert np.all(normal[:,:2]>.05) and max(s["opposition"] for s in carry) < -.99
    assert set.union(*(s["touched"] for s in carry)) == {"left_pad","right_pad","table"}
    assert all(s["touched"] == {"table"} for s in retreat)
    assert not any(s["touched"]-{"table"} for s in phases["张开并从侧面进入"])
    at_grip = phases["合爪"][-1]
    transport_end = carry[-1]
    release_end = phases["张开释放"][-1]
    end = retreat[-1]
    origins = phases["张开并从侧面进入"][0]
    movement = (transport_end["xyz"]-origins["xyz"])*1000
    tip_move = (transport_end["tip"]-at_grip["tip"])*1000
    drift = max(np.linalg.norm((s["xyz"]-release_end["xyz"])[:2]) for s in retreat)*1000
    retreat_xy = np.linalg.norm((end["tip"]-release_end["tip"])[:2])*1000
    assert movement[1]>45 and abs(movement[0])<1 and drift<.1 and retreat_xy>70
    cube_z = [1000*s["xyz"][2] for s in carry]
    assert max(cube_z)-min(cube_z) < .5
    return dict(mujoco=mj.__version__, timestep_s=.002, initial_cube_xyz_m=origins["xyz"].tolist(),
                phases_s={p:[v[0]["t"],v[-1]["t"]] for p,v in phases.items() if v},
                carry=dict(command_motion_s=1.7, hold_s=.3, steps=len(carry),
                           simultaneous_positive_pad_force_steps=int(np.count_nonzero(np.all(normal[:,:2]>.05,axis=1))),
                           left_normal_force_N=[normal[:,0].min(),normal[:,0].max()],
                           right_normal_force_N=[normal[:,1].min(),normal[:,1].max()],
                           largest_dot_of_inward_unit_normals=max(s["opposition"] for s in carry),
                           cube_xyz_displacement_mm=movement.tolist(), tip_xyz_displacement_mm=tip_move.tolist(),
                           cube_center_z_range_mm=[min(cube_z),max(cube_z)],
                           table_loaded_steps=int(np.count_nonzero(normal[:,2]>.001)),
                           grip_slide_feedback_mm=1000*at_grip["jaw"]),
                release=dict(steps=len(retreat), any_finger_normal_force_steps=0,
                             max_cube_xy_drift_mm=drift, wrist_xy_retreat_mm=retreat_xy))


def replay_evidence(log, report):
    # 直接把界面可打开的日志与内容寻址 ZIP 放在同一可移动资源目录下。
    rows = [json.loads(x) for x in log.read_text(encoding="utf8").splitlines()]
    rel = rows[0]["motion"]["archive"]
    ARCHIVE.parent.mkdir(parents=True,exist_ok=True)
    (ARCHIVE.parent/rel).parent.mkdir(parents=True,exist_ok=True)
    shutil.copyfile(log.parent/rel,ARCHIVE.parent/rel)
    shutil.copyfile(log,ARCHIVE)
    movie = MotionReplay(ARCHIVE)
    app = QGuiApplication.instance() or QGuiApplication([])
    try:
        segment = len(movie.segments)-1
        times = movie.times(segment)
        width,height = 400,300
        sheet = QImage(width*3,height+52,QImage.Format.Format_RGB888)
        sheet.fill(QColor("#edf0ef"))
        painter = QPainter(sheet)
        painter.setFont(QFont("Microsoft YaHei UI",13))
        painter.setPen(QColor("#182c30"))
        points = [("双指夹住","合爪"),("水平输送结束","水平夹运"),("松开后退回","退开")]
        stamps = []
        try:
            for i,(title,phase) in enumerate(points):
                limit = report["phases_s"][phase][1]
                time = max(t for t in times if t<=limit+1e-9)
                movie.seek(segment,time)
                state = movie.state()
                touch = {k for c in state["contacts"] if "cube" in (c["a"],c["b"])
                         for k in (c["a"],c["b"]) if k in ("left_pad","right_pad")}
                assert len(touch)==(0 if i==2 else 2)
                pixels = movie.render(width,height,25,-25,.37,[.07,.176,.036],axes=False)
                frame = QImage(pixels.data,width,height,pixels.strides[0],QImage.Format.Format_RGB888)
                painter.drawImage(i*width,0,frame)
                painter.drawText(i*width+12,height+32,f"{title}   {time:.2f} s")
                stamps.append(time)
        finally:
            painter.end()
        assert sheet.save(str(ROOT/"evidence/r2-grip-transfer.png"))
        report["replay"] = dict(log=str(ARCHIVE.relative_to(ROOT).as_posix()), archive=rel,
                                sha256=movie.info["sha256"], samples=len(times), pick_times_s=stamps)
    finally:
        movie.close()


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        project = Project.open(ROOT/"examples/Arm500_R2").save_as(Path(temp)/"r2-transfer")
        obs,log = run(project)
        result = read_results(obs)
        replay_evidence(log,result)
    out = json.dumps(result,ensure_ascii=False,indent=2)
    (ROOT/"evidence/r2-grip-transfer.json").write_text(out+"\n",encoding="utf8")
    print(out)
