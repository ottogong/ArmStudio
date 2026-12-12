"""Exercise real Qt dock/floating transitions. Use a private Windows desktop for native runs."""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
L=C.Qt.MouseButton.LeftButton


def exercise(root, folder, cycles, images):
    sys.path.insert(0,str(root))
    from studio.example_workspace import ensure_example_workspace
    from studio.project import Project
    from studio.ui import MainWindow
    from studio.arm_guidance import predict
    from studio.recent_projects import RecentProjects
    import numpy as np

    recent=RecentProjects(folder/"profile/settings.json")
    example=root/"examples/V2_J1_J2/project.json"
    source_before=example.read_bytes()
    user_project=ensure_example_workspace(example,recent.profile)
    project=Project.open(user_project)
    project.data["name"]="自定义名称 · V2"
    project.save()
    personal_before=user_project.read_bytes()
    host=MainWindow(project,recent=recent)
    host.resize(1350,850)
    host.show()
    host.activateWindow()
    host.display_timer.stop()
    host.physics_timer.stop()
    dock=host.gamepad_dock
    view=host.viewport
    app=W.QApplication.instance()
    failures=[]
    old_hook=sys.excepthook
    def unexpected(tp,value,tb):
        failures.append(repr(value))
        old_hook(tp,value,tb)
    sys.excepthook=unexpected
    def events(ms=12):
        QTest.qWait(ms)
        app.sendPostedEvents(None, C.QEvent.Type.DeferredDelete)
        app.processEvents()
        assert not failures,failures
        assert not host._render_failed,host.console.toPlainText()[-350:]

    def paint(save=None):
        events()
        view.dirty=True
        host._display()
        events()
        if images and save:
            assert host.grab().save(str(images/(save+".png")))

    def clicks(button):
        assert button.isVisible() and button.isEnabled(),(button.objectName(),button.isVisible())
        QTest.mouseClick(button,L)
        events()

    def arm(pad):
        if pad.jog.phase!="off":
            pad.release_control()
        clicks(pad.start_button)
        assert pad.jog.phase=="ready",pad.status.text()
        s=pad.keyboard
        center,r=s.geometry_for(0)
        QTest.mousePress(s,L,pos=center.toPoint())
        QTest.mouseMove(s,(center+C.QPointF(.8*r,-.38*r)).toPoint())
        host.session.advance(25)
        pad.poll()
        assert pad.jog.phase=="active" and pad.jog.axes["LX"]>.4,pad.status.text()
        assert pad.frequency.isActive() and s.state().enable

    def released(pad):
        assert pad.jog.phase=="off" and not pad.frequency.isActive()
        assert not pad.jog.axes and not pad.keyboard.state().enable and not pad.keyboard.state().axes["LX"]

    try:
        events(70)
        assert host.open_project(example)
        assert host.project.root==user_project.parent and host.project.data["name"]==project.data["name"]
        assert host.open_project(example)
        assert host.project.root==user_project.parent
        paint()
        clicks(host.workspace.pad_button)
        pad=host.workbenches["gamepad"]
        pad.deadzone.setValue(.18)
        initial=pad.jog
        assert dock.contains(pad) and pad.embedded and not pad.isWindow()
        assert not pad.scene_view.isVisible()
        paint()
        clicks(host.tip_drag.fit_button)
        vphase=view.tools.phase
        vphase.setCurrentTime(vphase.duration())
        paint("panel-reach")
        uv=np.asarray([view.tools.frame.project(point) for curve in host.tip_drag.curves for point in curve])
        assert uv.min()>.02 and uv.max()<.98,(uv.min(0),uv.max(0))
        host._home()
        arm(pad)
        host.session.advance(55)
        pad.poll()
        host.session.advance(45)
        pad.local_feedback()
        paint("panel-active")
        assert not host.tip_drag.action.isEnabled()
        joints=host.session.joints()
        pred=predict(pad.jog,host.tip_drag.arm,joints)
        assert len(pred.path)==13 and pred.direction and not pred.limited
        actual=host.session.engine.forward({n:j["target"] for n,j in joints.items()})
        assert np.allclose(pred.target,actual["pos"],rtol=0,atol=1e-9)
        held={n:j["target"] for n,j in joints.items()}
        for b in pad.jog.bindings:
            v=pad.jog.axes[b.axis]
            held[b.joint]+=v*b.rate*.4*(-1 if b.inverse else 1)
        assert np.allclose(pred.path[-1],host.session.engine.forward(held)["pos"],atol=1e-9)
        ctrl=host.session.engine.data.ctrl.copy()
        stamp=host.session.command_timestamp
        with_guides=view.image.copy()
        pad.guides.setChecked(False)
        paint()
        assert not with_guides==view.image
        assert stamp==host.session.command_timestamp and np.array_equal(ctrl,host.session.engine.data.ctrl)
        pad.guides.setChecked(True)
        clicks(pad.stop_button)
        released(pad)
        host._transport("reset")
        sizes=[]
        for width,height in ((936,461),(900,440)):
            host.resize(width,height)
            events(60)
            assert dock.scroll.horizontalScrollBar().maximum()==0
            for w in (pad.keyboard,pad.start_button,pad.stop_button,pad.dock_button):
                assert w.isVisible() and w.visibleRegion().boundingRect().contains(w.rect()),(w,w.geometry(),w.visibleRegion())
            clicks(pad.start_button)
            clicks(pad.stop_button)
            released(pad)
            sizes.append([host.width(),host.height()])
        host.resize(1350,850)
        events(55)
        host.workspace.select("program")
        paint("panel-code")
        editor=host.workbenches["editor"]
        assert host.workspace.embedded(editor)
        original=editor.code.toPlainText()
        clicks(pad.mapping_button)
        assert pad.details_scroll.isVisible()
        clicks(pad.mapping_button)
        assert pad.meters.isVisible()
        # A hidden top-level parent must not retain a live local input.
        minima=0
        reopens=0
        start=monotonic()
        for i in range(cycles):
            host.workspace.select(("control","observe","program")[i%3])
            events()
            arm(pad)
            host.showMinimized()
            events(55)
            assert host.isMinimized()
            released(pad)
            previous=view.image.cacheKey()
            host._display()
            assert previous==view.image.cacheKey()
            host.showNormal()
            host.activateWindow()
            events(55)
            assert dock.contains(pad) and pad.isVisible()
            released(pad)
            arm(pad)
            clicks(pad.dock_button)
            assert not dock.isVisible() and pad.isWindow() and not pad.embedded
            assert pad.jog is initial and host.workbenches["gamepad"] is pad
            released(pad)
            if i==0:
                clicks(pad.view_button)
            paint()
            arm(pad)
            pad.showMinimized()
            events(55)
            released(pad)
            assert host.show_tool("gamepad") is pad
            events(55)
            assert pad.isVisible() and not pad.isMinimized()
            released(pad)
            clicks(pad.dock_button)
            assert dock.contains(pad) and pad.jog is initial and abs(pad.deadzone.value()-.18)<1e-10
            assert not pad.isWindow() and pad.isVisible()
            assert not pad.scene_view.isVisible() and not pad.view_button.isChecked()
            assert editor.code.toPlainText()==original
            released(pad)
            host.session.advance(15)
            paint()
            minima+=2
        elapsed=monotonic()-start
        for _ in range(5):
            arm(pad)
            previous=pad
            assert dock.close()
            events()
            released(previous)
            assert dock.isHidden() and not dock.contains(previous)
            pad=host.show_tool("gamepad",dock=True)
            events()
            assert dock.contains(pad) and previous is not pad
            reopens+=1
        arm(pad)
        assert host.open_project(root/"examples/V1_B125/project.json")
        assert not dock.isVisible() and not host.workbenches.get("gamepad")
        events()
        pad=host.show_tool("gamepad",dock=True)
        host.workspace.select("observe")
        events()
        assert pad.jog.session is host.session
        arm(pad)
        paint()
        clicks(pad.stop_button)
        released(pad)
        assert user_project.read_bytes()==personal_before and example.read_bytes()==source_before
        assert not failures
        return dict(platform=app.platformName(),scale=host.devicePixelRatioF(),cycles=cycles,
                    minimized_and_restored=minima,reopened_after_close=reopens,compact_sizes=sizes,
                    projected_bounds_uv=[uv.min(0).tolist(),uv.max(0).tolist()],
                    seconds=elapsed,settings_preserved=True,script_preserved=True,
                    same_instance_between_switches=True,personal_manifest_unchanged=True,
                    control_released_on_hide=True,forecast_fk_horizon_s=.4,controls_unchanged_by_overlay=True,
                    physical_controller=False,project_switch="V2 to B125")
    finally:
        host.close()
        app.processEvents()
        sys.excepthook=old_hook


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--app-root",type=Path,default=ROOT)
    parser.add_argument("--cycles",type=int,default=12)
    parser.add_argument("--report",type=Path)
    parser.add_argument("--images",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as work:
        folder=Path(work)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"profile")
        app=W.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        if app.platformName()=="offscreen":
            for filename in ("msyh.ttc","msyhbd.ttc","segoeui.ttf"):
                G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+filename)
            app.setFont(G.QFont("Microsoft YaHei UI"))
        report=exercise(args.app_root.resolve(),folder,args.cycles,args.images)
        output=json.dumps(report,ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(output+"\n",encoding="utf8")
        print(output)
