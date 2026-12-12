"""用裁剪的 arm 接口和独立每步动力学真值验证三组 RGB-D 夹运与遮挡退出。"""
from contextlib import redirect_stdout
from io import StringIO
import hashlib
import json
from math import atan2, degrees, pi, radians
from pathlib import Path
import runpy
import shutil
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace

import mujoco as mj
import numpy as np
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.control import Session
from studio.motion_replay import MotionReplay
from studio.project import Project
from studio.scripting import ScriptRunner
from studio.vision import colored_tops, read_image, save_image

SCRIPT="scripts/05_vision_grip_transfer.py"
CASES=[(.070,.135,0.),(.090,.145,17.),(.050,.150,-23.)]


class Observed(Session):
    def __init__(self,project):
        super().__init__(project)
        self.snapshots, self.images, self.movements=[],[],[]
        self.stage=None
        self.expect_retreat=False
        self.sent_commands=0

    def truth(self):
        d,m=self.engine.data,self.engine.model
        i=m.geom("cube").id
        R=d.geom_xmat[i].reshape(3,3)
        return d.geom_xpos[i].copy(), atan2(R[1,0],R[0,0])

    def pad_force(self):
        d,m=self.engine.data,self.engine.model
        normal={"left_pad":0.,"right_pad":0.}
        for index,c in enumerate(d.contact):
            pair=[m.geom(c.geom1).name,m.geom(c.geom2).name]
            if "cube" not in pair:
                continue
            for k in normal:
                if k in pair:
                    wrench=np.zeros(6)
                    mj.mj_contactForce(m,d,index,wrench)
                    normal[k]+=wrench[0]
        return list(normal.values())

    def trajectory(self,points):
        self.sent_commands+=1
        keys=points[-1][1]
        pressure=self.pad_force()
        retreat=self.expect_retreat and "J1" in keys
        carry="J1" in keys and all(f>.05 for f in pressure)
        if carry or retreat:
            self.stage=dict(kind="carry" if carry else "retreat", forces=[],positions=[], initial=self.truth()[0])
            self.movements.append(self.stage)
        self.expect_retreat=(set(keys)=={"jaw"} and keys["jaw"]==self.joints()["jaw"]["maximum"]
                             and all(f>.05 for f in pressure))
        try:
            super().trajectory(points)
        finally:
            self.stage=None

    def step(self):
        super().step()
        if self.stage is not None:
            self.stage["forces"].append(self.pad_force())
            self.stage["positions"].append(self.truth()[0])

    def optical_frame(self,name,depth):
        frame=self.capture(name,depth)
        truth,yaw=self.truth()
        self.snapshots.append((frame["time"],truth,yaw))
        return {k:frame[k] for k in ("time","bgr","depth","K","T_world_camera","T_camera_world")}

    def interface(self):
        return SimpleNamespace(capture=self.optical_frame,show_image=lambda title,image:self.images.append(image.copy()),
                reset=self.reset,wait=self.wait,trajectory=self.trajectory,contacts=self.contacts,joints=self.joints)


def overview(images,stamps,filename="r2-vision-grip.png",captions=("首次定位","粗移后复测","修正后复测")):
    app=QGuiApplication.instance() or QGuiApplication([])
    w,h=330,270
    sheet=QImage(w*3,h+48,QImage.Format.Format_RGB888)
    sheet.fill(QColor("#f0f2ef"))
    painter=QPainter(sheet)
    painter.setFont(QFont("Microsoft YaHei UI",12))
    painter.setPen(QColor("#19282b"))
    try:
        for i,(caption,image,stamp) in enumerate(zip(captions,images[:3],stamps[:3])):
            # 各面板使用同一个相机区域；橙色方块与绿色轮廓均来自该帧。
            region=np.ascontiguousarray(image[95:365,233:563])
            frame=QImage(region.data,w,h,region.strides[0],QImage.Format.Format_BGR888)
            painter.drawImage(i*w,0,frame)
            painter.drawText(i*w+10,h+29,f"{caption}  {stamp:.2f} s")
    finally:
        painter.end()
    assert sheet.save(str(ROOT/"evidence"/filename))


def trial(x,y,angle,occluded=False):
    p=Project.open(ROOT/"examples/Arm500_R2")
    block=next(o for o in p.data["scene"] if o["name"]=="cube")
    block["pos"][:2]=[x,y]
    block["euler"][2]=radians(angle)
    if occluded:
        p.data["scene"].append(dict(block,name="opaque_cover",kind="obstacle",pos=[x,y,.074],
                                    size=[.090,.090,.007],euler=[0,0,0],rgba=[.15,.25,.70,1.]))
    with Observed(p) as arm, redirect_stdout(StringIO()):
        try:
            values=runpy.run_path(str(p.root/SCRIPT),init_globals={"arm":arm.interface()})
        except RuntimeError as exc:
            if not occluded:
                raise
            assert "合格候选 0" in str(exc) and arm.sent_commands==0
            return dict(reason=str(exc),captured_frames=len(arm.snapshots),sent_trajectory_count=0,
                        cube_xy_drift_mm=float(1000*np.linalg.norm(arm.truth()[0][:2]-[x,y])))
        assert not occluded
        measured=values["observations"]
        commanded=np.array(values["commands"])
        assert len(measured)==len(arm.snapshots)==len(commanded)+2
        stamps=[t for t,_,_ in arm.snapshots]
        truth=np.array([pos[:2] for t,pos,a in arm.snapshots])
        xy=np.array([c for c,a in measured])
        theta_errors=[degrees((v[1]-truth_a+pi/4)%(pi/2)-pi/4) for v,(_,_,truth_a) in zip(measured,arm.snapshots)]
        errors=1000*np.linalg.norm(xy-truth,axis=1)
        assert max(errors)<1.2 and max(abs(v) for v in theta_errors)<1.,(x,y,errors,theta_errors)
        measured_move=(xy[-1]-xy[0])*1000
        actual_move=(truth[-1]-truth[0])*1000
        target_error=np.linalg.norm(actual_move-[0,50])
        assert target_error<2.5 and np.linalg.norm(measured_move-actual_move)<1.5
        release_drift=float(1000*np.linalg.norm(truth[-1]-truth[-2]))
        release_yaw_drift=degrees(arm.snapshots[-1][2]-arm.snapshots[-2][2])
        assert release_drift<.1 and abs(release_yaw_drift)<.1
        assert len(commanded)>=2 and not np.allclose(commanded[1],commanded[0])
        remaining=xy[0]+[0,.05]-xy[1]
        assert float(commanded[1]@remaining/(np.linalg.norm(commanded[1])*np.linalg.norm(remaining)))>.99999
        assert len(arm.movements)==2*len(commanded)
        movements=[]
        for stage in arm.movements:
            forces=np.array(stage["forces"])
            xyz=np.array(stage["positions"])
            if stage["kind"]=="carry":
                assert np.all(forces>.05),forces.min(axis=0)
                movements.append(dict(kind="carry",steps=len(forces),
                                      both_loaded_steps=int(np.sum(np.all(forces>.05,axis=1))),
                                      min_normal_N=forces.min(axis=0).tolist(),
                                      physical_xy_displacement_mm=(1000*(xyz[-1]-stage["initial"])[:2]).tolist()))
            else:
                assert np.max(forces)==0
                drift=float(np.max(np.linalg.norm(xyz[:,:2]-stage["initial"][:2],axis=1))*1000)
                assert drift<.10
                movements.append(dict(kind="retreat",steps=len(forces),peak_normal_N=0.,max_cube_xy_drift_mm=drift))
        if angle==17.:
            overview(arm.images,stamps)
        return dict(placement_xy_m=[x,y],yaw_deg=angle,stamps_s=stamps,measured_xy_m=xy.tolist(),
                    measured_edge_deg=[degrees(a) for _,a in measured],contact_checks=movements,
                    simulation_xy_m=truth.tolist(),center_errors_mm=errors.tolist(),
                    simulation_release_xyz_m=arm.snapshots[-1][1].tolist(),
                    simulation_release_yaw_deg=degrees(arm.snapshots[-1][2]),
                    simulation_release_yaw_drift_deg=release_yaw_drift,
                    edge_error_mod90_deg=theta_errors,commands_mm=(1000*commanded).tolist(),
                    measured_xy_displacement_mm=measured_move.tolist(),simulation_xy_displacement_mm=actual_move.tolist(),
                    simulation_target_error_mm=target_error,independent_release_drift_mm=release_drift)


class RunCapture(Session):
    def __init__(self, project):
        super().__init__(project)
        self.frames=[]
        self.overlays=[]
        self.image_sink=lambda title,image:self.overlays.append(image.copy())

    def capture(self, name="overhead", depth=False):
        frame=super().capture(name,depth)
        self.frames.append({key:frame[key] for key in ("time","bgr","depth","K","T_world_camera","T_camera_world")})
        return frame


def archive_run():
    destination=ROOT/"assets/motion/r2-grip/vision-transfer.jsonl"
    folder=destination.parent/"vision-frames"
    folder.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory() as directory:
        project=Project.open(ROOT/"examples/Arm500_R2").save_as(Path(directory)/"R2")
        with RunCapture(project) as arm:
            messages=[]
            runner=ScriptRunner(arm,messages.append)
            runner.start(project.root/SCRIPT)
            try:
                timeout=monotonic()+70
                while runner.active:
                    if monotonic()>timeout:
                        raise TimeoutError("视觉夹运脚本未按时结束")
                    runner.poll()
                    if runner.until is not None and arm.clock+1e-10 < runner.until:
                        arm.step()
                    elif runner.active:
                        sleep(.0005)
            finally:
                if runner.active:
                    runner.stop()
            assert messages[-1]=="脚本完成",messages
            src=runner.last_record
            rows=[json.loads(line) for line in src.read_text(encoding="utf8").splitlines()]
            meta=rows[0]["motion"]
            archive=destination.parent/meta["archive"]
            archive.parent.mkdir(exist_ok=True)
            if not archive.exists() or archive.read_bytes()!=(src.parent/meta["archive"]).read_bytes():
                shutil.copyfile(src.parent/meta["archive"],archive)
            shutil.copyfile(src,destination)
            frames,overlays=arm.frames,arm.overlays
    output=[(r["t"],r["text"]) for r in rows if r["event"]=="output"]
    assert any("需要重抓" in text for _,text in output) and any("停止重抓" in text for _,text in output)
    assert len(frames)==len(overlays)==4
    names=["initial","after-first","after-second","final"]
    depths={}
    entries=[]
    descriptions=["首次定位","粗移后复测","修正后复测","释放后静置复测"]
    goal=None
    for name,title,frame in zip(names,descriptions,frames):
        save_image(folder/(name+".png"),frame["bgr"])
        depths[name]=frame["depth"]
        optical={k:frame[k] for k in ("K","T_world_camera","T_camera_world")}
        [face]=[obj for obj in colored_tops(frame) if all(.046<=v<=.053 for v in obj["sides_m"])]
        center=np.array(face["world_m"][:2])*1000
        if goal is None:
            goal=center+[0.,50.]
        entries.append(dict(time=round(frame["time"],8),color=name+".png",depth_key=name,label=title,
                            center_xy_mm=center.tolist(),target_error_mm=float(np.linalg.norm(goal-center)),**optical))
    np.savez_compressed(folder/"depth.npz",**depths)
    index=dict(log_file=destination.name,log_sha256_lf=hashlib.sha256(destination.read_bytes().replace(b"\r\n",b"\n")).hexdigest(),
               segment=sum(r["event"]=="reset" for r in rows), events=[dict(time=t,text=line) for t,line in output],
               width=frames[0]["bgr"].shape[1],height=frames[0]["bgr"].shape[0],camera="overhead",
               depth_file="depth.npz",depth_unit="m",frames=entries)
    (folder/"index.json").write_text(json.dumps(index,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    with np.load(folder/"depth.npz",allow_pickle=False) as saved:
        for entry,f in zip(entries,frames):
            rgb=read_image(folder/entry["color"])
            depth=saved[entry["depth_key"]]
            assert np.array_equal(rgb,f["bgr"]) and np.array_equal(depth,f["depth"],equal_nan=True)
            matches=colored_tops(dict(entry,bgr=rgb,depth=depth))
            assert any(all(.046<=l<=.053 for l in face["sides_m"]) for face in matches)
    stamps=[e["time"] for e in entries]
    overview([overlays[0],overlays[1],overlays[-1]],[stamps[0],stamps[1],stamps[-1]],
             "r2-vision-grip-run.png",("首次定位","粗移后决定重抓","释放后最终复测"))
    movie=MotionReplay(destination)
    try:
        seg=len(movie.segments)-1
        times=movie.times(seg)
        movie.seek(seg,times[-1])
        assert abs(times[-1]-stamps[-1])<1e-7 and movie.info["script"]==Path(SCRIPT).name
        result=dict(log=destination.relative_to(ROOT).as_posix(),model=meta["archive"],sha256=meta["sha256"],
                    segment_index=seg,samples=len(times),duration_s=times[-1]-times[0],frames_s=stamps,
                    optical_index=(folder/"index.json").relative_to(ROOT).as_posix(),
                    output=[dict(t=t,text=line) for t,line in output])
    finally:
        movie.close()
    return result


if __name__=="__main__":
    results=[trial(*case) for case in CASES]
    report=dict(script=SCRIPT, inputs_to_script="仅 BGR、深度、标定、仿真时钟、关节及碰撞反馈",
                cases=results,occlusion_exit=trial(*CASES[0],occluded=True),archived_run=archive_run())
    out=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/r2-vision-grip.json").write_text(out+"\n",encoding="utf8")
    print(out)
