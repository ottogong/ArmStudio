"""Windows / offscreen 真正按按钮和拖动。独立工程，禁止串口或实物。"""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from motion_trial import fixture, state
from studio.motion_trial import trial
from studio.project import Project
from studio.ui import MainWindow


def exercise(folder, image):
    p = Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"带载")
    points = fixture(p)
    p.save()
    app = W.QApplication.instance()
    h = MainWindow(p)
    h.physics_timer.stop()
    h.display_timer.stop()
    h.resize(1300,820)
    h.show()
    h.activateWindow()
    QTest.qWait(50)
    s,t,v = h.session,h.tip_drag,h.viewport
    panel = t.trial
    left = C.Qt.MouseButton.LeftButton
    stats = dict(platform=app.platformName(),scale=h.devicePixelRatioF(),physical_device=False)
    errors = []
    old_hook = sys.excepthook
    sys.excepthook = lambda *exc: errors.append(str(exc[1]))

    def display():
        app.processEvents()
        h._display()
        assert not h._render_failed and not errors,(errors,h.console.toPlainText()[-400:])

    def wait(done, seconds=8):
        deadline = monotonic()+seconds
        loops = 0
        while not done():
            assert monotonic()<deadline and not errors,(errors,panel.summary.toolTip())
            app.processEvents()
            sleep(.003)
            loops += 1
        return loops

    def done():
        wait(lambda: panel.future is None)
        assert panel.result and not panel.failed,panel.summary.toolTip()
        display()
        return panel.result

    def drag(values=(10,75)):
        display()
        def at(point):
            x,y = v.tools.frame.project(point)
            pos = C.QPoint(round(x*v.width()),round(y*v.height()))
            assert v.rect().contains(pos)
            return pos
        QTest.mousePress(v,left,pos=at(h.session.pose()["pos"]))
        end = at(t.arm.point(np.radians(values)))
        QTest.mouseMove(v,end)
        QTest.mouseRelease(v,left,pos=end)
        assert t.preview and t.preview.valid and t.test.isEnabled()
        t.duration.setValue(.8)
        display()

    def click(button):
        assert button.isEnabled() and button.isVisible(),button.objectName()
        QTest.mouseClick(button,left)
        app.processEvents()

    try:
        display()
        before = state(s)
        table = h.show_tool("waypoints")
        table.append_targets(points[0][1],interval=points[0][0])
        click(table.trial_btn)
        assert table.isMinimized() and panel.active
        r = done()
        assert r.code == "collision" and r.first_hit["step"] == 472,r
        assert panel.sample.step==472 and abs(panel.sample.time-.944)<1e-9
        assert "trial_post" in panel.summary.toolTip()
        if image:
            assert h.grab().save(str(image))
        panel.slider.setValue(0)
        click(panel.play)
        wait(lambda: panel.slider.value()>5)
        h.showMinimized()
        wait(lambda: panel.play_origin is None)
        h.showNormal()
        h.activateWindow()
        display()
        click(panel.event_button)
        assert panel.sample.step==472
        click(panel.leave)
        assert not table.isMinimized() and table.dirty and table.plan().points==points
        click(table.execute_btn)
        assert not table.run and "碰撞" in table.status.text(),table.status.text()
        assert before==state(s)
        stats.update(first_contact=r.first_hit,contact_after_command_ms=round((r.first_hit["time"]-r.duration)*1000),
                     original_unmodified=True, draft_kept=True, blocked_after_return=True)
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Discard):
            assert table.close()
        h.activateWindow()
        QTest.qWait(40)
        drag()
        click(t.test)
        assert not t.go.isEnabled() and not t.save.isEnabled()
        r = done()
        assert r.first_hit and not t.go.isEnabled()
        click(panel.leave)
        assert not t.go.isEnabled() and not t.save.isEnabled()
        t.execute()
        t.add_waypoint()
        assert before==state(s)
        stats.update(pixel_contact_s=r.first_hit["time"],blocked_after_collapse=True)
        t.duration.setValue(1.2)
        assert t.go.isEnabled()
        t.duration.setValue(.8)
        assert not t.go.isEnabled()
        # A partial path has no final error. Force a short budget to cover the UI branch.
        t.duration.setValue(1.05)
        with patch("studio.motion_trial.trial",lambda *a,**k: trial(*a,max_steps=23,**k)):
            click(t.test)
            r = done()
            assert r.code=="budget" and "未走完" in panel.summary.toolTip()
            assert not t.go.isEnabled()
        t.duration.setValue(2.)
        assert not panel.active and t.go.isEnabled()
        with patch("studio.motion_trial.trial",side_effect=RuntimeError("受控试走异常")):
            click(t.test)
            wait(lambda: panel.failed)
            assert "受控试走异常" in panel.summary.toolTip() and not t.go.isEnabled()
        click(panel.leave)
        # Rapid edits leave only the last worker, including when interrupted externally.
        futures = []
        for i in range(20):
            t.duration.setValue(8.+i)
            t.test.click()
            futures.append(panel.future)
            assert panel.future is not None
        h._transport("reset")
        assert not t.preview and not panel.active
        wait(lambda: all(f.done() for f in futures))
        assert all(f.result().code=="cancelled" for f in futures)
        stats["cancelled_requests"]=len(futures)
        assert before==state(s)
        drag((45,80))
        h._transport("start")
        click(t.test)
        assert s.status=="paused"
        s.set_target("J1",.2)
        wait(lambda: not panel.active)
        display()
        assert not t.preview
        h._transport("reset")
        drag((45,80))
        t.duration.setValue(1.64)
        click(t.test)
        r = done()
        assert r.ok and t.go.isEnabled(),r.message
        assert before==state(s)
        # Compare the actual session after UI submission to sampled ghost poses.
        click(t.go)
        assert s.trajectory_active and s.status=="running"
        largest = 0.
        last = 0
        for sample in r.samples:
            for i in range(sample.step-last):
                s.step()
            last=sample.step
            largest = max(largest,float(np.max(abs(s.engine.data.qpos-sample.qpos))))
        assert largest<1e-12,largest
        stats.update(compared_samples=len(r.samples),max_qpos_difference=largest,steps=r.steps)
        h._transport("reset")
        drag()
        t.duration.setValue(40.)
        t.test.click()
        old = panel.future
        next_project = Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"重开")
        assert h.open_project(next_project.root/"project.json")
        display()
        wait(old.done)
        assert not panel.active and not t.preview and old.result().code=="cancelled"
        drag()
        t.duration.setValue(30.)
        t.test.click()
        last_task = panel.future
        h.close()
        wait(last_task.done)
        assert last_task.result().code=="cancelled" and not errors,errors
        stats.update(budget_warning=True,worker_error_recovered=True,minimize_pause=True,
                     cancelled_on_project_change=True,cancelled_on_close=True,slot_errors=errors)
        return stats
    finally:
        sys.excepthook = old_hook
        if h.isVisible():
            with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Discard):
                assert h.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path)
    opt=parser.parse_args()
    with TemporaryDirectory() as work:
        folder = Path(work)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"settings")
        app = W.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        if app.platformName()=="offscreen":
            for f in ("msyh.ttc","msyhbd.ttc","segoeui.ttf"):
                G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+f)
            app.setFont(G.QFont("Microsoft YaHei UI"))
        out = json.dumps(exercise(folder,opt.image),ensure_ascii=False,indent=2)
        if opt.report:
            opt.report.write_text(out+"\n",encoding="utf8")
        print(out)
