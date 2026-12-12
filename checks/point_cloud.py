"""真实仪器 1080p 与 R2 归档帧，用已知的三色 50 mm 方块和桌面对点。"""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
os.environ.setdefault("QT_SCALE_FACTOR","1.5")
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.point_cloud import PointCloud
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_replay import MotionReplayWindow
from vision_grip_window import loaded, choose_frame
from desktop import await_condition
from recorded_observations import SCRIPT


def ply(path):
    with path.open("rb") as file:
        lines = []
        while not lines or lines[-1] != "end_header":
            lines.append(file.readline().decode("ascii").strip())
        count = int(next(s for s in lines if s.startswith("element vertex ")).split()[-1])
        dtype=np.dtype([("xyz","<f4",3),("rgb","u1",3),("uv","<i4",2)])
        arr=np.frombuffer(file.read(),dtype=dtype)
    assert len(arr)==count
    return lines,arr


def live(tmp):
    host = MainWindow(Project.open(ROOT/"examples/vision_table"))
    host.show()
    try:
        host.findChild(G.QAction,"action_instruments").trigger()
        inst = host.workbenches["instruments"]
        inst.resize(520,390)
        await_condition(lambda:inst.frame is not None,"等待仪器采帧",20)
        assert inst.frame["depth"] is None and not inst.cloud_button.isEnabled()
        QTest.mouseClick(inst.depth,C.Qt.MouseButton.LeftButton)
        await_condition(inst.cloud_button.isEnabled,"等待实测 RGB-D",20)
        start=perf_counter()
        QTest.mouseClick(inst.cloud_button,C.Qt.MouseButton.LeftButton)
        w=inst.point_cloud
        w.resize(475,410)
        await_condition(lambda:w.view.cache is not None,"点云画面",10)
        first_ms=(perf_counter()-start)*1000
        c=w.cloud
        h=host.project.data["scene"]
        u,v=c.pixels.T
        assert len(c.camera)<=80000 and c.size==(1920,1080) and w.view.width()>300
        assert np.array_equal(c.rgb,inst.frame["bgr"][v,u,::-1])
        assert np.allclose(c.camera[:,2], inst.frame["depth"][v,u], atol=1e-8)
        summary={}
        for obj in h[1:]:
            p=np.array(obj["pos"])
            ang=obj["euler"][2]
            rot=np.array([[np.cos(ang),-np.sin(ang)],[np.sin(ang),np.cos(ang)]])
            local=(c.world[:,:2]-p[:2])@rot
            # Use a central region for height; measure the top width independently of the CAD box edge.
            center=(abs(local)<.016).all(axis=1)
            z=float(np.median(c.world[center,2]))
            channel={"red":0,"green":1,"blue":2}[obj["name"]]
            channel_values=c.rgb.astype(float)
            others=np.delete(channel_values,channel,axis=1)
            paint=(channel_values[:,channel] > 1.6*others.max(axis=1))
            top=paint & (abs(c.world[:,2]-.05)<.0004) & (abs(local)<.035).all(axis=1)
            widths=np.ptp(local[top],axis=0)*1000
            assert abs(z-.05)<.0005 and np.max(abs(widths-50))<4,(obj["name"],z,widths)
            summary[obj["name"]]={"top_z_mm":z*1000,"top_span_mm":widths.round(3).tolist()}
        table=(abs(c.world[:,0]+.20)<.016)&(abs(c.world[:,1]-.02)<.016)
        ztable=float(np.median(c.world[table,2]))
        assert abs(ztable)<.0005
        # Rotate with a real drag, then pick visible points corresponding to two known surfaces.
        view=w.view
        yaw=view.azimuth
        begin=view.rect().center()
        QTest.mousePress(view,C.Qt.MouseButton.LeftButton,pos=begin)
        QTest.mouseMove(view,begin+C.QPoint(26,-8))
        QTest.mouseRelease(view,C.Qt.MouseButton.LeftButton,pos=begin+C.QPoint(26,-8))
        QTest.qWait(50)
        assert view.azimuth!=yaw
        ratio=view.zoom
        QTest.keyClick(view,C.Qt.Key.Key_Plus)
        QTest.qWait(50)
        assert view.zoom>ratio
        def pick(x,y,z):
            i=view.visible
            sy,sx=np.nonzero(i>=0)
            ids=i[sy,sx]
            delta=np.linalg.norm(c.world[ids]-[x,y,z],axis=1)
            k=int(delta.argmin())
            QTest.mouseClick(view,C.Qt.MouseButton.LeftButton,pos=C.QPoint(int(sx[k]),int(sy[k])))
            return int(ids[k])
        a=pick(-.118,.178,.05)
        b=pick(.004,.103,.05)
        assert view.anchors==[a,b] and "两点距离" in w.readout.text()
        mm=float(np.linalg.norm(c.world[a]-c.world[b])*1000)
        assert abs(mm-np.hypot(122,75))<2
        QTest.qWait(65)
        assert w.grab().save(str(ROOT/"evidence/point-cloud-1080p.png"))
        w.coords.setCurrentIndex(w.coords.findData("camera"))
        assert abs(np.linalg.norm(c.camera[a]-c.camera[b])*1000-mm)<1e-9
        with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(tmp/"彩色.ply"),"")):
            QTest.mouseClick(w.findChild(W.QPushButton,"pointCloudExport"),C.Qt.MouseButton.LeftButton)
        header,arr=ply(tmp/"彩色.ply")
        assert "comment coordinate_frame camera" in header and np.array_equal(arr["uv"],c.pixels)
        assert np.array_equal(arr["rgb"],c.rgb) and np.allclose(arr["xyz"],c.camera,atol=1e-7)
        worldpath=tmp/"世界.ply"
        c.export(worldpath,"world")
        assert np.allclose(ply(worldpath)[1]["xyz"],c.world,atol=1e-7)
        missing_pose=dict(inst.frame,T_world_camera=None)
        w.set_frame(missing_pose,"无外参试验")
        assert w.coords.count()==1 and w.coords.currentData()=="camera" and "未记录" in w.readout.text()
        for patchdata in [dict(depth=None),dict(K=None)]:
            try:
                PointCloud.from_frame(dict(inst.frame,**patchdata))
            except ValueError:
                pass
            else:
                raise AssertionError(patchdata.keys())
        return dict(resolution=c.size,pixels_stride=c.stride,vertices=len(c.camera),table_z_mm=ztable*1000,
                    cubes=summary,A_B_mm=mm,first_frame_including_open_ms=round(first_ms,1),
                    camera_and_world_ply_verified=True,missing_pose_camera_only=True,
                    color_only_and_missing_K_rejected=True,qt_scale=w.devicePixelRatioF())
    finally:
        host.close()


def verify_replay(tmp):
    project=Project.open(ROOT/"examples/bench").save_as(tmp/"录像")
    window=MotionReplayWindow(project)
    window.show()
    try:
        QTest.mouseClick(window.vision_example,C.Qt.MouseButton.LeftButton)
        loaded(window)
        result=[]
        points=[]
        for n in (0,1):
            choose_frame(window,n)
            QTest.mouseClick(window.cloud_button,C.Qt.MouseButton.LeftButton)
            cloud=window.point_cloud
            assert cloud.isVisible() and f"{window.frame_times[n]:.3f}" in cloud.source.text()
            c=cloud.cloud
            red=((c.rgb[:,0].astype(float)>1.55*c.rgb[:,2]) & (abs(c.world[:,0]-.07)<.045)
                 & (c.world[:,1]>.08) & (abs(c.world[:,2]-.05)<.0005))
            y=float(np.median(c.world[red,1]))
            points.append(y)
            result.append([window.frame_times[n],round(y*1000,3),len(c.pixels)])
            cloud.close()
        assert .025<points[1]-points[0]<.032,points
        # A session recording supplies actual MJPG RGB and its own NPY, with RGB-only tracks too.
        from studio.control import Session
        from studio.scripting import ScriptRunner
        script=project.root/"scripts/采集.py"
        script.write_text(SCRIPT,encoding="utf8")
        with Session(project) as session:
            runner=ScriptRunner(session,lambda message:None)
            runner.start(script,command_clock=True)
            deadline=perf_counter()+30
            while runner.active:
                if perf_counter()>deadline:
                    runner.stop()
                    raise AssertionError("生成录像超时")
                runner.poll()
                runner.advance_clock(12)
                QTest.qWait(3)
            assert runner.last_record
            window.load(runner.last_record)
        loaded(window)
        assert len(window.tracks)==3
        window._jump_track(1)
        assert not window.cloud_button.isEnabled() and "未录深度" in window.cloud_button.text()
        window._jump_track(0)
        choose_frame(window,2)
        QTest.mouseClick(window.cloud_button,C.Qt.MouseButton.LeftButton)
        w=window.point_cloud
        rgb=w.cloud.rgb
        meta=window.observations["frames"][2]
        from studio.replay_observations import ObservationPixels
        src=ObservationPixels(window.observations)
        try:
            u,v=w.cloud.pixels.T
            assert np.array_equal(rgb,src.color(meta)[v,u,::-1])
            assert np.allclose(w.cloud.camera[:,2],src.depth(meta)[v,u])
        finally:
            src.close()
        return dict(r2_recorded_frames_s_y_mm_vertices=result,mjpg_verified_s=meta["time"],rgb_only_track_disabled=True)
    finally:
        window.close()


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    f=G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"])/"Fonts/msyh.ttc"))
    if f>=0:
        app.setFont(G.QFont(G.QFontDatabase.applicationFontFamilies(f)[0],9))
    with TemporaryDirectory() as folder:
        tmp=Path(folder)
        report={"live":live(tmp),"recordings":verify_replay(tmp)}
    (ROOT/"evidence/point-cloud.json").write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
    print(json.dumps(report,ensure_ascii=True))
