"""关键帧、自由体随动、截取导出、编码核对及原静态镜头路径。"""
from dataclasses import replace
import json
from math import isclose,sqrt
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

import cv2 as cv
import mujoco as mj
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.motion_export import Animation,ExportView,render_animation
from studio.motion_replay import MotionReplay
from studio.view_track import ViewTrack,follow_center,follow_targets
from studio.vision import save_image

BASE=ROOT/"assets/motion/r2-grip"
VISION=BASE/"vision-transfer.jsonl"
NORMAL=BASE/"transfer.jsonl"
EXAMPLE=BASE/"vision-camera.json"
DEFAULT=ExportView(315,-35,.9,(.04,.09,.05),axes=False,trail=False)


def camera(az,el,d,center):
    return replace(DEFAULT,azimuth=az,elevation=el,distance=d,center=tuple(center))


def make_track(movie,seg):
    track=ViewTrack.create(movie,seg)
    # 局部中心为归档自由方块随体坐标；固定镜头为世界坐标。
    plan=[
        (.002, "world","smooth",311,-38,.96,(.045,.080,.070)),
        (3.30,"object:cube","smooth",22,-26,.37,(0,.008,.015)),
        (4.84,"object:cube","smooth",38,-32,.38,(.002,.018,.020)),
        (6.64,"object:cube","cut",92,-82,.46,(.002,.028,.004)),
        (7.45,"object:cube","smooth",92,-82,.46,(.002,.028,.004)),
        (9.74,"object:cube","smooth",155,-26,.35,(.002,0,.018)),
        (11.28,"object:cube","smooth",144,-34,.39,(0,.014,.017)),
        (13.38,"world","smooth",218,-47,.68,(.060,.180,.063))]
    e=movie._engine
    cube=e._objects["cube"]
    for t,follow,transition,az,el,d,center in plan:
        movie.seek(seg,t)
        world=np.array(center)
        if follow=="object:cube":
            world=e.data.xpos[cube]+e.data.xmat[cube].reshape(3,3)@world
        track.put(movie,t,camera(az,el,d,world),follow,transition)
    track.save(EXAMPLE)
    return ViewTrack.load(EXAMPLE,movie,seg)


def math_and_ordinary(tmp):
    movie=MotionReplay(NORMAL)
    try:
        seg=len(movie.segments)-1
        first_time=movie.segments[seg]["start"]
        movie.seek(seg,first_time)
        t=ViewTrack.create(movie,seg)
        opts=follow_targets(movie)
        assert {"world","tip","object:cube","body:wrist"}.issubset(opts)
        assert follow_center(movie,"world")== (0.,0.,0.)
        t.put(movie,first_time,camera(176,-10,.2,(0,0,0)))
        movie.seek(seg,2)
        t.put(movie,2,camera(-176,-30,.8,(1,2,3)))
        midpoint=(first_time+2)/2
        movie.seek(seg,midpoint)
        middle=t.evaluate(movie,midpoint,DEFAULT)
        assert isclose(middle.azimuth,180) and isclose(middle.distance,.4)
        assert isclose(middle.elevation,-20) and np.allclose(middle.center,[.5,1,1.5])
        movie.seek(seg,2)
        assert t.put(movie,2,camera(88,-50,.6,(.3,.2,.1)),transition="cut")==1 and len(t.keyframes)==2
        movie.seek(seg,1.999)
        assert t.evaluate(movie,1.999,DEFAULT).azimuth==176
        movie.seek(seg,2)
        assert t.evaluate(movie,2,DEFAULT).azimuth==88
        t.remove(1)
        t.remove(0)
        assert t.evaluate(movie,2,DEFAULT)==DEFAULT
        e=movie._engine
        offset=np.array([.038,.011,.008])
        cube=e._objects["cube"]
        movie.seek(seg,.2)
        start=e.data.xpos[cube]+e.data.xmat[cube].reshape(3,3)@offset
        t.put(movie,.2,camera(0,-40,.35,start),"object:cube")
        movie.seek(seg,5.5)
        finish=t.evaluate(movie,5.5,DEFAULT)
        assert np.allclose(finish.center,e.data.xpos[cube]+e.data.xmat[cube].reshape(3,3)@offset)
        motion=1000*np.linalg.norm(start-finish.center)
        assert motion>45
        for target,raw_center in (("tip",e.data.site_xpos[e._tip]),("body:wrist",e.data.xpos[e.model.body("wrist").id])):
            assert np.allclose(follow_center(movie,target),raw_center)
            t.put(movie,5.5,camera(20,-20,.6,raw_center+[.01,.02,.03]),target)
            assert np.allclose(t.evaluate(movie,5.5,DEFAULT).center,raw_center+[.01,.02,.03])
        # 另造精确的 90° 旋转测试日志。它只修改日志副本的 qpos，未对任何实时会话赋值。
        rows=[json.loads(r) for r in NORMAL.read_text(encoding="utf8").splitlines()]
        first=next(r for r in rows if r["event"]=="sample")
        addr=next(int(a) for a,j in zip(e.model.jnt_qposadr,e.model.jnt_type) if j==mj.mjtJoint.mjJNT_FREE)
        def fixture(stamp,xyz,quat):
            q=first["qpos"].copy()
            q[addr:addr+7]=[*xyz,*quat]
            return dict(first,t=stamp,qpos=q)
        data=[rows[0],fixture(0,[0,0,.025],[1,0,0,0]),fixture(1,[.1,0,.025],[sqrt(.5),0,0,sqrt(.5)])]
        path=tmp/"rotation.jsonl"
        path.write_text("\n".join(json.dumps(row) for row in data)+"\n",encoding="utf8")
        model=rows[0]["motion"]["archive"]
        (tmp/model).parent.mkdir(exist_ok=True)
        shutil.copyfile(BASE/model,tmp/model)
        rotated=MotionReplay(path)
        try:
            rt=ViewTrack.create(rotated,0)
            rt.put(rotated,0,camera(20,-25,.4,(.05,0,.025)),"object:cube")
            rotated.seek(0,.5)
            expected=[.05+.05/sqrt(2),.05/sqrt(2),.025]
            assert np.allclose(rt.evaluate(rotated,.5,DEFAULT).center,expected,atol=1e-12)
            rotated.seek(0,1)
            assert np.allclose(rt.evaluate(rotated,1,DEFAULT).center,[.1,.05,.025],atol=1e-12)
        finally:
            rotated.close()
        return dict(shortest_arc_mid_deg=middle.azimuth,log_distance_mid_m=middle.distance,
                    cube_follow_motion_mm=float(motion),quarter_turn_local_offset_verified=True,
                    duplicate_time_replaced=True,cut_until_boundary=True,ordinary_run=NORMAL.name)
    finally:
        movie.close()


def check_render(movie,seg,track,path,settings):
    n=render_animation(VISION,path,settings,lambda:False,lambda i,n:None)
    cap=cv.VideoCapture(str(path))
    images=[]
    maes=[]
    try:
        assert round(cap.get(cv.CAP_PROP_FRAME_COUNT))==n and abs(cap.get(cv.CAP_PROP_FPS)-settings.fps)<.1
        picks=[0,n-1]
        if settings.track is not None and settings.start==movie.segments[seg]["start"]:
            picks=[0,165,166,244,n-1]
        for num in picks:
            time=min(settings.end,settings.start+num*settings.speed/settings.fps)
            movie.seek(seg,time,settings.interpolate)
            v=track.evaluate(movie,time,settings.view) if settings.track is not None else settings.view
            reference=movie.render(settings.width,settings.height,v.azimuth,v.elevation,v.distance,v.center,
                                   collision=v.collision,axes=v.axes,trail=v.trail)
            cap.set(cv.CAP_PROP_POS_FRAMES,num)
            ok,img=cap.read()
            assert ok
            mae=float(cv.absdiff(img,cv.cvtColor(reference,cv.COLOR_RGB2BGR)).mean())
            assert mae<5,(time,mae)
            maes.append(mae)
            images.append(img)
        if len(images)==5:
            before_after=float(cv.absdiff(images[1],images[2]).mean())
            assert before_after>10,before_after
            save_image(ROOT/"evidence/r2-view-cut.png",np.hstack(images[1:3]))
        else:
            before_after=None
    finally:
        cap.release()
    return dict(frames=n,pixels=[settings.width,settings.height],fps=settings.fps,
                speed=settings.speed,start=settings.start,end=settings.end,
                decoded_frame_indices=picks,mean_abs_errors=maes,cut_pixel_mae=before_after)


def main():
    with TemporaryDirectory() as directory:
        tmp=Path(directory)
        report=math_and_ordinary(tmp)
        m=MotionReplay(VISION)
        try:
            seg=len(m.segments)-1
            track=make_track(m,seg)
            data=json.loads(EXAMPLE.read_text(encoding="utf8"))
            # 模型指纹、段号、重复采样与不存在的随动体均需在渲染前给出错误。
            for bad in (dict(data,model_sha256="0"*64),dict(data,segment=0),
                        dict(data,keyframes=data["keyframes"]*2),
                        dict(data,keyframes=[dict(data["keyframes"][0],follow="body:missing")])):
                (tmp/"bad.json").write_text(json.dumps(bad),encoding="utf8")
                try:
                    ViewTrack.load(tmp/"bad.json",m,seg)
                except ValueError:
                    pass
                else:
                    raise AssertionError("错误镜头文件应被拒绝")
            relocated=tmp/"relocated"
            relocated.mkdir()
            model=m.info["archive"]
            (relocated/model).parent.mkdir()
            shutil.copyfile(BASE/model,relocated/model)
            shutil.copyfile(VISION,relocated/"run.jsonl")
            shutil.copyfile(EXAMPLE,relocated/"camera.json")
            moved=MotionReplay(relocated/"run.jsonl")
            try:
                moved.seek(seg,6.64)
                m.seek(seg,6.64)
                restored=ViewTrack.load(relocated/"camera.json",moved,seg)
                assert restored.evaluate(moved,6.64,DEFAULT)==track.evaluate(m,6.64,DEFAULT)
                report["relocated_archive_track"]=True
            finally:
                moved.close()
            config=Animation(seg,m.segments[seg]["start"],13.38,25,1.,480,288,True,DEFAULT,track)
            video=tmp/"show.mp4"
            report["vision_demo"]=check_render(m,seg,track,video,config)
            shutil.copyfile(video,ROOT/"evidence/r2-vision-camera.mp4")
            report["vision_demo"]["file_bytes"]=video.stat().st_size
            # 用户实时固定视角配置的旧调用不传 track；速度/裁切/离散姿态仍有效。
            static=Animation(seg,6.20,6.68,10,2.,320,192,False,DEFAULT)
            report["legacy_static"]=check_render(m,seg,track,tmp/"static.avi",static)
            moving_clip=replace(static,track=track)
            report["cropped_track"]=check_render(m,seg,track,tmp/"clip.avi",moving_clip)
            progress=[]
            try:
                render_animation(VISION,tmp/"cancel.avi",config,lambda:len(progress)>=2,
                                 lambda i,n:progress.append(i))
            except InterruptedError:
                assert progress==[1,2]
            else:
                raise AssertionError("导出未响应取消")
            report.update(cancelled_after_frames=2,model_sha256=m.info["sha256"],segment=seg,
                          keyframes=[k.time for k in track.keyframes])
        finally:
            m.close()
    out=json.dumps(report,indent=2,ensure_ascii=False)
    (ROOT/"evidence/view-track.json").write_text(out+"\n",encoding="utf8")
    print(out)


if __name__=="__main__":
    main()
