"""Check the V2 frozen assembly view after both pinions have visibly turned."""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import mujoco as mj
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.ui import MainWindow


def run(root,image):
    p = Project.open(ROOT/"examples/V2_J1_J2").save_as(root/"双轴")
    host = MainWindow(p)
    host.physics_timer.stop()
    host.display_timer.stop()
    host.show()
    session = host.session
    e = session.engine
    results = dict(platform=W.QApplication.platformName(),scale=host.devicePixelRatioF(),axes={})
    try:
        session.set_target("J1",1.21)
        session.set_target("J2",1.1)
        session.start()
        session.advance(350)
        session.pause()
        start = e.data.qpos.copy()
        host._display()
        win = host.show_tool("assembly")
        win.resize(1040,680)
        viewer = win.viewer
        QTest.qWait(120)
        def draw():
            W.QApplication.processEvents()
            win.viewport.dirty = True
            win.draw()
            assert not win.failed and win.viewport.tools.frame is viewer.frame,win.measure.text()

        draw()
        assert len(viewer.frame.pinions)==len(e._pinions)==2
        assert viewer.data is not e.data and viewer.model is not e.model
        frozen = viewer.data.geom_xmat.copy()
        for name,gear in e._pinions.items():
            angle = gear.phase(e.data)
            assert abs(angle)>.2 and viewer._pinions[name] is not gear
            ids = gear.ids
            np.testing.assert_allclose(viewer.data.geom_xpos[ids],e.data.geom_xpos[ids],atol=1e-12)
            np.testing.assert_allclose(frozen[ids],e.data.geom_xmat[ids],atol=1e-12)
            g = int(ids[0])
            win.tree.setCurrentItem(win.geom_items[g])
            win.isolate.click()
            win.locate.click()
            QTest.qWait(350)
            draw()
            assert set(viewer.visible)=={g}
            renderer = viewer._renderer
            renderer.enable_segmentation_rendering()
            try:
                seg = renderer.render()
            finally:
                renderer.disable_segmentation_rendering()
            ys,xs=np.where((seg[:,:,0]==g)&(seg[:,:,1]==mj.mjtObj.mjOBJ_GEOM))
            index=len(xs)//2
            assert index>50
            u,v=(xs[index]+.5)/seg.shape[1],(ys[index]+.5)/seg.shape[0]
            frame=viewer.frame
            hit=frame.hit(float(u),float(v))
            assert hit is not None and hit.geom_id==g
            world = e.data.geom_xpos[g]+e.data.geom_xmat[g].reshape(3,3)@hit.local
            np.testing.assert_allclose(frame.world(hit),world,atol=1e-10)
            np.testing.assert_allclose(frame.project(world),[u,v],atol=.002)
            results["axes"][name] = dict(phase_rad=angle,visual_geometries=len(ids),
                                         pixels=len(xs),picked=hit.geom_name)
            if image and name=="J2":
                assert win.grab().save(str(image))
            win.restore.click()
        np.testing.assert_array_equal(start,e.data.qpos)
        session.set_target("J1",.1)
        session.start()
        session.advance(125)
        session.pause()
        draw()
        np.testing.assert_array_equal(frozen,viewer.data.geom_xmat)
        assert not np.array_equal(viewer.data.qpos,e.data.qpos)
        win.close()
        win=host.show_tool("assembly")
        QTest.qWait(60)
        win.draw()
        assert not win.failed
        np.testing.assert_allclose(win.viewer.data.geom_xmat,e.data.geom_xmat,atol=1e-12)
        results.update(old_frame_frozen=True,new_snapshot_matches_turn=True)
        return results
    finally:
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--image",type=Path)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as work:
        root=Path(work)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(root/"profile")
        app=W.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        if app.platformName()=="offscreen":
            for f in ("msyh.ttc","msyhbd.ttc","segoeui.ttf"):
                G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+f)
            app.setFont(G.QFont("Microsoft YaHei UI"))
        result=json.dumps(run(root,args.image),ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(result+"\n",encoding="utf8")
        print(result)
