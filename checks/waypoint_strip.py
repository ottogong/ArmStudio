"""Store multiple drags without leaving 3D, revise one and preserve the hidden draft."""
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
from studio.project import Project
from studio.scene import make_object
from studio.ui import MainWindow


def exercise(folder, image):
    project = Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"四点")
    wall = project.save_as(folder/"中间立柱")
    post = make_object("bridge_post","obstacle")
    post.update(size=[.028,.028,.18],pos=[.08686,.26352,.09])
    wall.data["scene"].append(post)
    wall.save()
    app = W.QApplication.instance()
    host = MainWindow(project)
    host.physics_timer.stop()
    host.display_timer.stop()
    host.resize(1320,830)
    host.show()
    host.workspace.select("observe")
    host.show_tool("gamepad",dock=True)
    host.activateWindow()
    QTest.qWait(50)
    tip,view = host.tip_drag,host.viewport
    strip = tip.strip
    left = C.Qt.MouseButton.LeftButton
    stats = dict(platform=app.platformName(),scale=host.devicePixelRatioF(),physical_device=False)
    errors = []
    old_hook = sys.excepthook
    sys.excepthook = lambda *exc: errors.append(str(exc[1]))

    def display():
        for _ in range(3):
            app.processEvents()
        host._display()
        assert not host._render_failed and not errors,(errors,host.console.toPlainText()[-350:])

    def click(b):
        assert b.isVisible() and b.isEnabled(),b.objectName()
        QTest.mouseClick(b,left)
        display()

    def drag(j1,j2):
        display()
        def pixel(xyz):
            x,y = view.tools.frame.project(xyz)
            q = C.QPoint(round(x*view.width()),round(y*view.height()))
            assert view.rect().contains(q),q
            return q
        size = view.size()
        source = pixel(host.session.pose()["pos"])
        target = pixel(tip.arm.point(np.radians([j1,j2])))
        QTest.mousePress(view,left,pos=source)
        assert tip.dragging
        QTest.mouseMove(view,(source+target)/2)
        QTest.mouseRelease(view,left,pos=target)
        display()
        assert tip.preview and tip.preview.valid and view.size()==size,(tip.preview,size,view.size())
        return tip.preview.targets.copy()

    try:
        expected = []
        for i,pair in enumerate([(10,75),(50,90),(65,115),(28,140)]):
            expected.append(drag(*pair))
            if i==2:
                tip.duration.setValue(1.75)
            click(tip.save)
            table = host.workbenches["waypoints"]
            assert strip.isVisible() and strip.table is table
            assert table.retained and not table.isVisible()
            assert table.table.rowCount()==i+1 and table.dirty,host.statusBar().currentMessage()
        before = table.plan().points
        assert [q for _,q in before]==expected
        assert abs(before[1][0]-before[0][0]-1.25)<.08
        assert abs(before[2][0]-before[1][0]-1.75)<1e-9
        stats["arrival_s"]=[round(t,4) for t,_ in before]
        strip.pick.setCurrentIndex(1)
        strip.pick.activated.emit(1)
        update = drag(50,76)
        if image:
            assert host.grab().save(str(image))
        click(strip.replace)
        revised = table.plan().points
        assert revised[1]==(before[1][0],update)
        assert revised[:1]+revised[2:]==before[:1]+before[2:]
        assert strip.undo.isEnabled()
        strip.undo.trigger()
        assert table.plan().points==before and not strip.undo.isEnabled()
        click(strip.run)
        assert not strip.isVisible() and tip.trial.active
        deadline = monotonic()+15
        while tip.trial.future:
            app.processEvents()
            sleep(.005)
            assert monotonic()<deadline and not errors,errors
        display()
        r = tip.trial.result
        assert r and r.complete and abs(r.duration-before[-1][0])<1e-9,tip.trial.summary.toolTip()
        assert host.session.clock==0 and host.session.command_timestamp is None
        stats["whole_trial"] = dict(code=r.code,duration=r.duration,steps=r.steps)
        click(tip.trial.leave)
        assert strip.isVisible() and not table.isVisible() and table.plan().points==before
        click(strip.open)
        assert table.isVisible() and table.retained
        click(table.fold_btn)
        assert not table.isVisible() and table.retained
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Cancel) as ask:
            assert not host.open_project(wall.root/"project.json")
            assert not host.close()
            assert table.dirty and table.plan().points==before and ask.call_count==2
        out = host.project.root/"motions/拖动四点.waypoints.json"
        with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(out),"")):
            click(strip.save)
        assert out.exists() and not table.dirty and not strip.undo.isEnabled()
        strip.export.trigger()
        assert table.last_export.is_file()
        compile(table.last_export.read_text("utf8"),str(table.last_export),"exec")
        stats.update(exported=True,replace_keeps_timing=True,undo=True,cancel_project_and_quit=True)
        for i in range(8):
            click(strip.open)
            assert table.isVisible()
            click(table.fold_btn)
            assert not table.isVisible() and strip.table is table
        host.activateWindow()
        QTest.qWait(35)
        drag(45,90)
        click(tip.save)
        assert table.dirty and len(table.plan().points)==5
        strip.undo.trigger()
        assert not table.dirty and table.plan().points==before
        strip.dismiss()
        assert not strip.isVisible() and not table.retained and strip.table is None
        restored = host.show_tool("waypoints")
        assert restored is not table and restored.open_path(out)
        assert restored.plan().points==before
        click(restored.fold_btn)
        assert host.open_project(wall.root/"project.json")
        host.activateWindow()
        QTest.qWait(45)
        display()
        assert not strip.isVisible()
        drag(10,75)
        click(tip.save)
        table = strip.table
        assert len(table.plan().points)==1
        drag(75,85)
        assert tip.go.isEnabled() and tip.save.isEnabled()
        click(tip.save)
        assert "bridge_post" in host.view_help.toolTip(),host.view_help.toolTip()
        assert len(table.plan().points)==1 and host.session.command_timestamp is None
        stats["blocked_between_two_individually_clear_points"]=host.view_help.toolTip()
        click(tip.cancel)
        stats["compact_sizes"]=[]
        for w,h in [(938,540),(810,478),(756,435)]:
            host.resize(w,h)
            display()
            assert not view.geometry().intersects(strip.geometry())
            visible=[strip.pick,strip.open,strip.run,strip.more,strip.save]
            assert all(b.isVisible() and strip.rect().contains(b.geometry()) for b in visible)
            stats["compact_sizes"].append([host.width(),host.height(),view.width(),view.height()])
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Cancel) as ask:
            assert not host.close() and ask.call_count==1
        assert table.dirty and strip.table is table and table.drafts.store.lock.isLocked()
        stats["cancel_with_never_expanded_second_table"]=True
        stats.update(fold_reopen_cycles=8,slot_errors=errors)
        return stats
    finally:
        sys.excepthook = old_hook
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Discard):
            assert host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as work:
        folder=Path(work)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"settings")
        app=W.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        if app.platformName()=="offscreen":
            for f in ("msyh.ttc","msyhbd.ttc","segoeui.ttf"):
                G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+f)
            app.setFont(G.QFont("Microsoft YaHei UI"))
        result = json.dumps(exercise(folder,args.image),ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(result+"\n",encoding="utf8")
        print(result)
