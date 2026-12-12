"""Exercise the real desktop's live configuration-space dock and 3D preview."""
import argparse
import csv
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from time import monotonic,sleep
from math import radians,dist
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.scene import make_object
from studio.ui import MainWindow
from studio.configuration_space import ConfigurationSpace


def check(folder,image):
    app=W.QApplication.instance()
    p=Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"V2 零附加载荷")
    wall=make_object("wall","obstacle")
    wall.update(size=[.03,.03,.22],pos=[.145,-.005,.11])
    p.data["scene"].append(wall)
    p.save()
    host=MainWindow(p)
    host.resize(1330,805)
    host.show()
    host.workspace.select("observe")
    host.physics_timer.stop()
    session=host.session
    pad=host.show_tool("gamepad",dock=True)
    app.processEvents()
    menu=host.findChild(G.QAction,"action_configuration_space")
    opening_width=host.width()
    menu.trigger()
    dock=host.configuration_dock
    view=dock.view
    events=[]
    original=sys.excepthook
    sys.excepthook=lambda typ,exc,tb:events.append(str(exc))
    def until(test):
        end=monotonic()+12
        while not test():
            app.processEvents()
            sleep(.006)
            assert monotonic()<end and not events,(dock.message.text(),events)
    def pulse():
        app.processEvents()
        host._display()
        assert not host._render_failed and not events,events
    def live():
        e=session.engine
        return (session.clock,e.data.qpos.tobytes(),e.data.qvel.tobytes(),e.data.ctrl.tobytes(),
                session.command_timestamp,session.status)
    try:
        pulse()
        until(lambda:dock.exposed)
        side_by_side=host.dockWidgetArea(dock)!=host.dockWidgetArea(host.gamepad_dock)
        assert side_by_side==(opening_width>=1260),(opening_width,side_by_side)
        if side_by_side:
            assert not host.gamepad_dock.visibleRegion().isEmpty()
        else:
            assert host.gamepad_dock in host.tabifiedDockWidgets(dock)
        assert pad.isVisible() and host.viewport.isVisible() and not dock.visibleRegion().isEmpty()
        current=live()
        dock.demo.click()
        frames=dock.line
        assert len(frames)==81 and live()==current
        assert all(s["q"][1]==frames[0]["q"][1] for s in frames)
        arc=sum(dist(a["xyz"],b["xyz"]) for a,b in zip(frames,frames[1:]))
        chord=dist(frames[0]["xyz"],frames[-1]["xyz"])
        assert arc-chord>.03 and dock.overlay()
        dock.map_btn.click()
        until(lambda: dock.future is None)
        grid=dock.grid
        assert grid["complete"] and grid["checked"]==3721
        blocked=sum(x>0 for row in grid["values"] for x in row)
        assert 0<blocked<3721
        dock.slider.setValue(37)
        pulse()
        assert view.cursor==tuple(frames[37]["q"])
        assert np.linalg.norm(session.engine.forward(dict(zip(dock.names,view.cursor)))["pos"]-np.asarray(frames[37]["xyz"]))<1e-10
        if image:
            until(lambda:host.viewport.tools.phase.state()!=C.QAbstractAnimation.Running)
            pulse()
            assert host.grab().save(str(image))
        dock.hit_action.trigger()
        assert dock.frame["blocked"] and dock.slider.value()==dock.first_blocked
        dock.slider.setValue(37)
        dock.replay.click()
        until(lambda:dock.slider.value()>=44)
        dock.replay.click()
        assert dock.play_started is None and live()==current
        # Pick on the plot with the actual mouse and fix J2.
        view.constraint.setCurrentIndex(view.constraint.findData(1))
        xy=view.canvas.pixel((radians(8),radians(75))).toPoint()
        QTest.mouseClick(view.canvas,C.Qt.LeftButton,pos=xy)
        until(lambda:dock.label=="点选构型")
        assert abs(dock.frame["q"][1]-frames[0]["q"][1])<1e-10
        assert live()==current
        # Switch from a preview to the command knots in the user's waypoint table.
        w=host.show_tool("waypoints",draft=True)
        q=dict(zip(dock.names,frames[0]["q"]))
        for v in (35,47,29):
            w.append_targets({**q,"J1":radians(v)})
        dock.waypoints.click()
        assert dock.label=="路点指令折线" and len(dock.knots)==4 and live()==current
        out=folder/"核对轨迹.json"
        table=folder/"核对轨迹.csv"
        dock.export_to(out)
        dock.export_to(table)
        exported=json.loads(out.read_bytes())
        assert exported["grid"]==grid and exported["line"]["samples"]==dock.line
        saved=list(csv.DictReader(table.read_text("utf-8-sig").splitlines()))
        assert len(saved)==len(dock.line) and float(saved[-1]["J1_rad"])==radians(29)
        initial_bytes=out.read_bytes()
        try:
            dock.export_to(out)
        except FileExistsError:
            pass
        else:
            raise AssertionError("export overwrote a file without permission")
        assert out.read_bytes()==initial_bytes
        # The native dock is still 'visible' behind another tab. Its overlays and sampling must stop.
        host.tabifyDockWidget(dock,host.gamepad_dock)
        host.gamepad_dock.raise_()
        until(lambda:not dock.exposed)
        assert not dock.timer.isActive() and not dock.overlay()
        dock.raise_()
        until(lambda:dock.exposed)
        dock.replay.click()
        host.showMinimized()
        until(lambda:host.isMinimized())
        for _ in range(8):
            app.processEvents()
            sleep(.01)
        assert not dock.overlay()
        host.showNormal()
        pulse()
        dock.clear_line()
        session.set_target("J1",radians(39))
        session.start()
        for _ in range(12):
            session.step()
            pulse()
        assert abs(view.feedback[0]-session.joints()["J1"]["value"])<1e-12
        assert view.target[0]==radians(39) and len(view.trace)>2
        host._transport("reset")
        pulse()
        assert dock.grid is None and len(view.trace)<3 and not dock.frame
        host.resize(800,540)
        app.processEvents()
        assert dock.map_btn.isVisible() and dock.view.canvas.height()>58
        dock.make_grid()
        draft_state=dict(retained=w.retained,visible=w.isVisible(),hidden=w.isHidden())
        assert w.retained and not w.isVisible()
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Discard) as prompt:
            assert host.close() and prompt.call_count==1 and not dock.timer.isActive() and not events
        assert w.drafts.store.lock is None and not w.drafts.store.path.exists()
        return dict(software_only=True,platform=app.platformName(),scale=host.devicePixelRatioF(),
                    configuration_segment_points=81,arc_mm=arc*1000,chord_mm=chord*1000,
                    sampled_cells=3721,blocked_cells=blocked,ui_export_rows=len(saved),
                    opening_width=opening_width,dual_docks=side_by_side,tabbed_on_narrow_width=not side_by_side,
                    tab_hidden_suspends_overlay=True,preview_leaves_live_unchanged=True,
                    real_feedback_updated=True,reset_clears_grid=True,closed_during_grid=True,
                    viewport_draft_before_close=draft_state,discarded_viewport_draft_lock_released=True)
    finally:
        sys.excepthook=original
        if host.isVisible():
            with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Discard):
                assert host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="构型窗口验收 ") as td:
        folder=Path(td)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"设置")
        app=W.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        data=json.dumps(check(folder,args.image),ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(data+"\n","utf8")
        print(data)
