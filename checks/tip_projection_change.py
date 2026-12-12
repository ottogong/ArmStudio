"""在倾斜的 V2 和真实透视画面中，用独立栅格像素检验原生拖动与中断。"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import traceback

HERE=Path(__file__).resolve()
ROOT=HERE.parents[1]
sys.path[:0]=[str(ROOT),str(HERE.parent)]


def exercise(folder):
    import cv2
    import mujoco as mj
    import numpy as np
    from PySide6 import QtCore as C,QtWidgets as W
    from PySide6.QtTest import QTest
    from studio.example_workspace import copy_template
    from studio.ui import MainWindow

    app=W.QApplication([])
    project=copy_template(ROOT/"examples/V2_J1_J2", folder/"倾斜裸臂")
    project.data["base"].update(pos=[.04,-.11,.32],euler=[.45,-.36,.24])
    project.save()
    host=MainWindow(project)
    host.physics_timer.stop()
    host.display_timer.stop()
    host.resize(1210,760)
    host.show()
    host.workspace.select("observe")
    view,drag=host.viewport,host.tip_drag
    hwnd=int(host.winId())
    user=ct.WinDLL("user32",use_last_error=True)
    user.PostMessageW.argtypes=[wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM]
    user.SendMessageW.argtypes=[wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM]
    user.GetWindowRect.argtypes=[wt.HWND,ct.POINTER(wt.RECT)]
    user.SetActiveWindow.argtypes=[wt.HWND]
    user.GetCapture.restype=wt.HWND
    user.SetActiveWindow(hwnd)
    QTest.qWait(100)
    shadow=host.session.fork()
    engine=shadow.engine
    base=engine.data.qpos.copy()
    start=engine.data.site_xpos[engine._tip].copy()
    def location(angles):
        d=mj.MjData(engine.model)
        d.qpos[:]=base
        for key,angle in zip(("J1","J2"),angles):
            d.qpos[engine._joints[key].q]=np.deg2rad(angle)
        mj.mj_fwdPosition(engine.model,d)
        return d.site_xpos[engine._tip].copy()
    target=location([54,80])
    def signature():
        s=host.session
        d=s.engine.data
        return (d.qpos.tobytes(),d.qvel.tobytes(),d.ctrl.tobytes(),s.clock,s.command_timestamp,s.trajectory_active)
    before=signature()

    def render(az,el):
        view.center=((start+target)/2).tolist()
        view.azimuth,view.elevation,view.distance=az,el,.65
        view.dirty=True
        host._display()
        app.processEvents()
        assert not host._render_failed

    def point_from_mask(mask):
        y,x=np.where(mask)
        assert len(x)>=3,"独立栅格未看见目标"
        return C.QPoint(round((x.mean()+.5)*view.width()/mask.shape[1]),
                        round((y.mean()+.5)*view.height()/mask.shape[0]))

    def reference():
        # The reference consists only of two real MuJoCo sphere rasterizations. Its
        # pixels are independent of PickFrame.project, ray() and the drag solver.
        args=[view.image.width(),view.image.height(),view.azimuth,view.elevation,view.distance,view.center]
        def markers(scene,_opt):
            scene.ngeom=0
            for xyz,color in ((start,(1,0,1,1)),(target,(0,1,0,1))):
                g=scene.geoms[scene.ngeom]
                mj.mjv_initGeom(g,mj.mjtGeom.mjGEOM_SPHERE,np.full(3,.0035),xyz,np.eye(3).ravel(),
                                np.asarray(color,np.float32))
                g.emission=1.
                scene.ngeom+=1
        engine.viewport_overlay=markers
        try:
            rgb=engine.render(*args,axes=False,trail=False)
        finally:
            engine.viewport_overlay=None
        red,green,blue=rgb.transpose(2,0,1)
        p0=point_from_mask((red>150)&(blue>150)&(green<65))
        p1=point_from_mask((green>150)&(blue<65)&(red<65))
        # A rendered forearm surface, separate from the analytic TCP ring.
        renderer=engine._renderer
        renderer.enable_segmentation_rendering()
        try:
            seg=engine.render(*args,axes=False,trail=False)
        finally:
            renderer.disable_segmentation_rendering()
        body=engine.model.body("forearm").id
        geoms=np.flatnonzero(engine.model.geom_bodyid==body)
        visible=(seg[:,:,1]==int(mj.mjtObj.mjOBJ_GEOM)) & np.isin(seg[:,:,0],geoms)
        assert visible.any()
        g=int(np.bincount(seg[:,:,0][visible]).argmax())
        interior=cv2.distanceTransform((visible & (seg[:,:,0]==g)).astype(np.uint8),cv2.DIST_L2,3)
        y,x=np.unravel_index(interior.argmax(),interior.shape)
        hit=view.tools.frame.hit((x+.5)/seg.shape[1],(y+.5)/seg.shape[0])
        assert hit is not None and hit.geom_id==g,(g,hit)
        return p0,p1,hit.geom_name

    def mouse(message,buttons,pos):
        local=view.mapTo(host,pos)
        dpr=host.devicePixelRatioF()
        x,y=round(local.x()*dpr),round(local.y()*dpr)
        assert user.PostMessageW(hwnd,message,buttons,(x&65535)|((y&65535)<<16))
        QTest.qWait(22)
    def begin(a,b):
        mouse(0x201,1,a)
        assert drag.dragging and user.GetCapture()==hwnd,(a,drag.preview)
        mouse(0x200,1,b)
        assert drag.dragging and drag.preview.valid,drag.preview
    def discard(p):
        # A delayed button-up after an interrupt must not enable either command.
        owned=drag.dragging or user.GetCapture()==hwnd
        mouse(0x202,0,p)
        result=dict(owned_before_release=owned,preview=bool(drag.preview),move=drag.go.isEnabled(),store=drag.save.isEnabled())
        if not result["move"] and not result["store"]:
            drag.go.click()
            drag.save.click()
        drag.clear()
        assert signature()==before
        return result

    try:
        poses=[]
        for az,el in ((305,-54),(73,-49)):
            render(az,el)
            a,b,g=reference()
            begin(a,b)
            mouse(0x202,0,b)
            assert drag.preview.valid and drag.go.isEnabled() and drag.save.isEnabled()
            error=float(np.linalg.norm(drag.preview.point-target)*1000)
            assert error<3.,(az,el,error)
            poses.append(dict(azimuth=az,elevation=el,hit_geom=g,error_mm=error,
                              sampled_message=drag.preview.message))
            assert signature()==before
            drag.clear()
        begin(a,b)
        mouse(0x200,0,b+C.QPoint(5,3))  # No MK_LBUTTON; WM_LBUTTONUP was lost.
        lost=discard(b)
        begin(a,b)
        rect=wt.RECT()
        assert user.GetWindowRect(hwnd,ct.byref(rect))
        # Send the actual Win32 message with the same suggested rect, so the
        # test does not rely on a resize arriving before the old mouse release.
        user.SendMessageW(hwnd,0x02e0,192|(192<<16),ct.addressof(rect))
        QTest.qWait(30)
        dpi=discard(b)
        user.SendMessageW(hwnd,0x02e0,144|(144<<16),ct.addressof(rect))
        QTest.qWait(30)
        render(307,-40)
        a,b,_=reference()
        begin(a,b)
        view.tools.menu.aboutToShow.emit()
        iso=next(action for action in view.tools.menu.actions() if action.text()=="等轴视图")
        iso.trigger()
        QTest.qWait(340)
        host._display()
        camera=discard(b)
        render(315,-54)
        a,b,_=reference()
        begin(a,b)
        host.findChild(C.QObject,"action_home_view").trigger()
        host._display()
        home=discard(b)
        render(315,-54)
        a,b,_=reference()
        begin(a,b)
        mouse(0x202,0,b)
        assert drag.preview.valid and signature()==before
        released=drag.preview.point.copy()
        host.findChild(C.QObject,"action_home_view").trigger()
        host._display()
        assert drag.go.isEnabled() and np.array_equal(drag.preview.point,released)
        return dict(platform=app.platformName(),scale=host.devicePixelRatioF(),base_euler_rad=project.data["base"]["euler"],
                    start_world_mm=(start*1000).tolist(),target_world_mm=(target*1000).tolist(),views=poses,
                    lost_button=lost,dpi_change=dpi,camera_reframed=camera,home_while_dragging=home,
                    completed_world_target_survives_view_change=True,fresh_drag=True,unchanged_live_state=True,
                    dpi_scope="定向 WM_DPICHANGED 192→144；未移动物理显示器",
                    reference="独立 MuJoCo 圆球栅格定位像素，并用分件 ID 渲染图核对实际小臂表面")
    finally:
        shadow.close()
        host.close()


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    p.add_argument("--report",type=Path)
    p.add_argument("--measure-only",action="store_true",help="记录旧版的中断结果")
    args=p.parse_args()
    if args.worker:
        try:
            result=exercise(args.worker)
        except BaseException:
            result=dict(error=traceback.format_exc())
        (args.worker/"result.json").write_text(json.dumps(result),"utf8")
    else:
        from portable_gui_launcher import PrivateDesktop
        with TemporaryDirectory(prefix="端面倾角 ") as td,PrivateDesktop() as desk:
            folder=Path(td)
            env=dict(os.environ,QT_QPA_PLATFORM="windows",QT_SCALE_FACTOR="1.5",ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"))
            desk.start(Path(sys.executable).with_name("pythonw.exe"),["-B","-X","utf8",HERE,"--worker",folder],folder,env)
            assert desk.kernel.WaitForSingleObject(desk.proc,55000)==0
            result=json.loads((folder/"result.json").read_bytes())
            assert "error" not in result,result.get("error")
        print(json.dumps(result,ensure_ascii=True))
        if args.report:
            args.report.write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n","utf8")
        if not args.measure_only:
            assert not any(any(result[key].values()) for key in ("lost_button","dpi_change","camera_reframed","home_while_dragging"))
