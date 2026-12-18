"""独立测量构型图的绘制、弧度选点、固定轴、反馈和冻结网格。"""
import argparse
import json
from math import degrees, radians
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.configuration_space import ConfigurationSpace
from studio.control import Session
from studio.cspace_view import BLOCKED, CELL_COLORS, ConfigSpaceView
from studio.project import Project
from studio.scene import make_object


def check_mirrors(w):
    """反向刻度、受阻标记、路线和键盘同向，翻转本身不触发选点。"""
    canvas=w.canvas
    start,end=np.deg2rad([[-8,72],[67,118]])
    w.constraint.setCurrentIndex(0)
    w.set_plan([start,end])
    w.set_alternate([end,start])
    w.set_blocked_samples([end])
    w.set_cursor(None)
    w.set_preview(start)
    w.grab()
    raster=canvas.map_image
    for axis in (0,1,0,1):
        w.set_flipped(axis,not w.flipped[axis])
        image=canvas.grab().toImage()
        assert canvas.map_image is raster and w.preview==tuple(start)
        assert canvas.plan_path.pointAtPercent(0)==canvas.pixel(start)
        assert canvas.alternate_path.pointAtPercent(0)==canvas.pixel(end)
        assert (canvas.blocked_path.boundingRect().center()-canvas.pixel(end)).manhattanLength()<1e-6
        (x0,x1),(y0,y1)=w.limits
        fx,fy=w.flipped
        r=canvas.plot_rect()
        # 非均匀矩阵左下方的从动轴越限色应随两轴一起翻转。
        pos=canvas.pixel((x0+.215*(x1-x0),y0+.12*(y1-y0)),r)
        assert image.pixelColor((pos*image.devicePixelRatio()).toPoint()).name()==CELL_COLORS[3]
        for corner,a,b in ((r.topLeft(),fx,not fy),(r.bottomRight(),not fx,fy)):
            np.testing.assert_allclose(canvas.angles(corner,r),[x1 if a else x0,y1 if b else y0])
        QTest.keyClick(canvas,C.Qt.Key_Right)
        QTest.keyClick(canvas,C.Qt.Key_Up,C.Qt.ShiftModifier)
        np.testing.assert_allclose(np.rad2deg(w.preview)-np.rad2deg(start),
                                   [-1 if fx else 1,-.1 if fy else .1],atol=1e-8)
        w.set_preview(start)
    w.set_plan([])


def exercise(folder,image):
    p=Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"构型图夹具")
    wall=make_object("wall","obstacle")
    wall.update(size=[.03,.03,.22],pos=[.145,-.005,.11])
    p.data["scene"].append(wall)
    w=ConfigSpaceView()
    w.resize(595,410)
    w.show()
    QTest.qWait(45)
    canvas=w.canvas
    try:
        with Session(p) as session:
            space=ConfigurationSpace.from_session(session)
            w.configure(space.names,space.limits)
            # All occupied/free pixels in the demonstration derive from this frozen V2 snapshot.
            grid=space.grid(47,39)
            x,y,z=grid["j1_axis"],grid["j2_axis"],np.array(grid["values"])
            assert set(np.unique(z))=={0,1},np.unique(z)
            w.set_grid(x,y,z)
            def pixel_code(q):
                r=canvas.plot_rect()
                at=canvas.pixel(q,r)-r.topLeft()
                return canvas.grid_image(r).pixelColor(round(at.x()),round(at.y())).name()
            for code in (0,1):
                row,col=next((j,i) for j,i in np.argwhere(z==code) if 0<j<len(y)-1 and 0<i<len(x)-1)
                assert pixel_code((x[col],y[row]))==CELL_COLORS[code+1]
            def updates():
                js=session.joints()
                w.set_live([js[n]["value"] for n in space.names],
                           [js[n]["target"] for n in space.names],session.clock)
            updates()
            session.set_target("J1",radians(-19))
            session.set_target("J2",radians(122))
            session.start()
            for _ in range(25):
                session.advance(8)
                updates()
            session.pause()
            before=(session.clock,session.command_timestamp,session.engine.data.qpos.copy(),
                    session.engine.data.ctrl.copy(),session.engine.data.qvel.copy())
            def unchanged():
                assert session.clock==before[0] and session.command_timestamp==before[1]
                for a,b in zip((session.engine.data.qpos,session.engine.data.ctrl,session.engine.data.qvel),before[2:]):
                    np.testing.assert_array_equal(a,b)
            def qt_drag(start,end):
                positions=[canvas.pixel(q).toPoint() for q in np.linspace(start,end,8)]
                QTest.mousePress(canvas,C.Qt.LeftButton,pos=positions[0])
                for pt in positions[1:]:
                    QTest.mouseMove(canvas,pos=pt)
                QTest.mouseRelease(canvas,C.Qt.LeftButton,pos=positions[-1])
                assert not canvas.dragging
            counts={}
            emitted=[]
            w.picked.connect(lambda a,b:emitted.append((a,b)))
            # The y axis increases upward. Compare all four bounds and a non-round world of angles.
            for a in (x[0],x[-1]):
                for b in (y[0],y[-1]):
                    np.testing.assert_allclose(canvas.angles(canvas.pixel((a,b)),canvas.plot_rect()),[a,b],atol=1e-14)
            assert canvas.pixel((x[0],y[0])).y()>canvas.pixel((x[0],y[-1])).y()
            release=np.deg2rad([70,100])
            qt_drag(np.deg2rad([25,62]),release)
            max_deg=float(np.rad2deg(np.abs(np.asarray(emitted[-1])-release)).max())
            assert max_deg<.8,max_deg
            counts["free"]=len(emitted)
            for index in (0,1):
                anchor=w.preview
                w.constraint.setCurrentIndex(w.constraint.findData(index))
                emitted.clear()
                qt_drag(np.deg2rad([36,80]),np.deg2rad([80,112]))
                assert len(emitted)>=4 and all(q[index]==anchor[index] for q in emitted)
                assert abs(emitted[-1][1-index]-emitted[0][1-index])>.2
                counts["fixed_"+space.names[index]]=len(emitted)
            unchanged()
            # A genuine path for plotting, with a straight constant-J2 leg and two real feedback channels.
            commands=np.deg2rad([[-14,75],[65,75],[81,115],[99,117]])
            w.set_plan(commands)
            hits=[row["q"] for start,end in zip(commands,commands[1:])
                  for row in space.line(start,end,101)["samples"] if row["blocked"]]
            assert hits
            w.set_blocked_samples(hits)
            w.set_cursor(np.deg2rad([37,75]))
            w.set_preview(commands[1])
            w.constraint.setCurrentIndex(w.constraint.findData(1))
            n=len(w.trace)
            for _ in range(500):
                updates()
            assert len(w.trace)==n and n==26,n
            actual,target=np.rad2deg(w.feedback).tolist(),np.rad2deg(w.target).tolist()
            assert np.linalg.norm(np.subtract(actual,target))>.15
            QTest.qWait(45)
            if image:
                assert w.grab().save(str(image))
            captured=canvas.grab().toImage().convertToFormat(G.QImage.Format_RGB888)
            buf=np.frombuffer(captured.constBits(),np.uint8).reshape(captured.height(),captured.bytesPerLine())
            pixels=buf[:,:captured.width()*3].reshape(captured.height(),captured.width(),3)
            rect=canvas.plot_rect()
            scale=captured.devicePixelRatio()
            roi=pixels[int(rect.top()*scale):int(rect.bottom()*scale),int(rect.left()*scale):int(rect.right()*scale)]
            red=np.array(G.QColor(BLOCKED).getRgb()[:3])
            red_pixels=int(np.count_nonzero(np.max(abs(roi.astype(int)-red),axis=2)<24))
            marked=canvas.blocked_marks
            assert red_pixels>25 and 0<marked<=min(len(hits),96),(red_pixels,marked)
            elapsed=[]
            for _ in range(35):
                then=perf_counter()
                w.grab()
                elapsed.append((perf_counter()-then)*1000)
            prev=canvas.map_image
            w.set_cursor(np.deg2rad([42,75]))
            w.grab()
            assert prev is canvas.map_image
            dense=np.stack(np.meshgrid(x,y),axis=-1).reshape(-1,2)
            w.set_blocked_samples(np.repeat(dense,3,axis=0))
            w.grab()
            assert canvas.blocked_marks==96
            w.set_plan(commands)
            assert not w.blocked_samples
            # Compact high-DPI sizing can wrap the legend without taking mouse hits out of the plot.
            w.resize(278,236)
            QTest.qWait(40)
            assert w.width()==278 and canvas.plot_rect().height()>65
            original_rect=canvas.plot_rect()
            w.set_preview(None)
            w.set_cursor(None)
            assert canvas.plot_rect()==original_rect
            parts,height=canvas.legend()
            assert all(0<=px and 0<=py<height for _,_,px,py in parts)
            assert canvas.plot_rect().bottom()<canvas.height()-height-8
            assert not w.grab().isNull()
            w.set_live(w.feedback,w.target,0.)
            assert len(w.trace)==1
            w.set_live(w.feedback,w.target,1.)
            assert len(w.trace)==2
            w.history.click()
            assert not w.trace
            w.set_live(w.feedback,w.target,2.)
            assert not w.trace
            w.history.click()
            for i in range(3000):
                w.set_live(w.feedback,w.target,3+i/150)
            assert len(w.trace)<=360 and w.trace[-1][0]-w.trace[0][0]<=4.00001
            # A display-only nonuniform matrix exercises the reserved unknown/follower categories.
            # It is separate from the real collision grid used for the captured image.
            categories=np.array([[1,2,0],[-1,0,1],[-1,2,0]])
            u=[x[0],x[0]*.8+x[-1]*.2,x[-1]]
            v=[y[0],y[0]*.45+y[-1]*.55,y[-1]]
            w.set_grid(u,v,categories)
            probes=[((u[1],(v[0]*.8+v[1]*.2)),2),
                    ((u[1],(v[1]*.9+v[2]*.1)),0),
                    ((u[0]*.8+u[1]*.2,v[1]),-1)]
            for pos,k in probes:
                color=pixel_code(pos)
                assert color==CELL_COLORS[k+1] or (k==-1 and color=="#c5ccd3"),(pos,k,color)
            check_mirrors(w)
            w.clear_grid()
            assert w.grid is None and canvas.map_image is None
            w.configure(("second","first"),[space.limits[1],space.limits[0]])
            assert w.feedback is w.target is w.preview is w.cursor is None
            assert not w.trace and not w.planned and w.constraint.currentData()==-1
            unchanged()
            return dict(qt=W.QApplication.platformName(),scale=w.devicePixelRatioF(),project="V2 with wall",
                        row_axis="J2",column_axis="J1",shape=list(z.shape),samples=int(z.size),
                        contact_samples=int(np.sum(z==1)),free_samples=int(np.sum(z==0)),
                        feedback_deg=actual,target_deg=target,tracking_samples=n,pick_events=counts,
                        blocked_samples=len(hits),distinct_blocked_marks=marked,red_pixels_on_plot=red_pixels,
                        stress_blocked_inputs=len(dense)*3,maximum_drawn_marks=96,
                        free_pick_error_deg=max_deg,unchanged_live_physics=True,same_time_updates=500,
                        reset_and_history_toggle=True,degree_labels_radian_signals=True,
                        nonuniform_color_matrix_fixture=True,compact=[278,236],grid_cache_reused=True,
                        p95_capture_large_ms=float(np.percentile(elapsed,95)))
    finally:
        w.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image",type=Path)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
    os.environ.setdefault("QT_SCALE_FACTOR","1.5")
    with TemporaryDirectory() as tmp:
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(Path(tmp)/"settings")
        app=W.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        if app.platformName()=="offscreen" and os.name=="nt":
            G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"])/"Fonts"/"msyh.ttc"))
            app.setFont(G.QFont("Microsoft YaHei UI",10))
        report=exercise(Path(tmp),args.image)
        if args.report:
            args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n","utf8")
        print(json.dumps(report,ensure_ascii=True))
