"""GUI feedback trace: native/offscreen Qt, V2 simulated drive, mouse only; no physical board/controller."""
import json
from math import degrees
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns
from unittest.mock import patch

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.experiment_movie import _film_font
from studio.project import Project
from studio.ui import MainWindow

LEFT=C.Qt.MouseButton.LeftButton


def wait(predicate,seconds=5):
    until=monotonic()+seconds
    while not predicate():
        QTest.qWait(15)
        if monotonic()>until:
            raise AssertionError("Qt did not reach the expected state")


class Paints(C.QObject):
    count=0
    def eventFilter(self,obj,event):
        if event.type()==C.QEvent.Type.Paint:
            self.count+=1
        return False


def click(widget):
    assert widget.isEnabled() and widget.isVisible(),widget.objectName()
    QTest.mouseClick(widget,LEFT)


def test(root):
    project=Project.open(ROOT/"examples/V2_J1_J2").save_as(root/"双轴曲线")
    other=Project.open(ROOT/"examples/xy_obstacle").save_as(root/"滑轨曲线")
    host=MainWindow(project)
    host.resize(1250,707)
    host.show()
    host.activateWindow()
    QTest.qWait(90)
    click(host.workspace.pad_button)
    pad=host.workbenches["gamepad"]
    plot=pad.gap
    watch=Paints()
    plot.installEventFilter(watch)
    s=host.session
    def confirm():
        assert plot.points and plot.key==(s,s.engine,s.reset_generation)
        t,row=plot.points[-1]
        frame=host.tip_drag.state
        assert t==frame["time"],(t,frame["time"])
        for n in plot.names:
            target,value,vel,unit=row[n]
            src=frame["joints"][n]
            scale=degrees(1.) if src["kind"]=="hinge" else 1000
            assert np.allclose([target,value,vel],np.array([src[k] for k in ("target","value","velocity")])*scale)
            assert unit==("°" if src["kind"]=="hinge" else " mm")
    def frame():
        host._display()
        pad._sample_trace()
        confirm()
    def pause():
        host._transport("pause")
        wait(lambda:plot.paused)
    def mouse_input():
        click(pad.start_button)
        wait(lambda:pad.jog.phase=="ready")
        center,r=pad.keyboard.geometry_for(0)
        point=(center+C.QPointF(r*.94,r*.35)).toPoint()
        QTest.mousePress(pad.keyboard,LEFT,pos=center.toPoint())
        QTest.mouseMove(pad.keyboard,point)
        wait(lambda:pad.jog.phase=="active" and s.clock>1.0)
        QTest.mouseRelease(pad.keyboard,LEFT,pos=point)
        QTest.qWait(300)
        pause()
        frame()
    try:
        wait(lambda:plot.enough and plot.points and len(pad.meters.rows)==2)
        mouse_input()
        assert plot.names==("J1","J2")
        tracked=[(t,*row["J1"][:3]) for t,row in plot.points]
        peak=max(abs(target-value) for _,target,value,_ in tracked)
        assert peak>2. and len(tracked)>=10 and max(x[3] for x in tracked)>1,(peak,tracked)
        QTest.qWait(90)  # Let the final pause frame finish painting.
        quiet=watch.count
        n=len(plot.points)
        QTest.qWait(250)
        assert len(plot.points)==n and watch.count==quiet,(n,watch.count,quiet)
        assert not host._render_failed
        available = (host.width(),host.height())
        desired = plot.header+47
        if plot.height()>desired+3:
            host.resize(host.width(),host.height()-(plot.height()-desired))
            QTest.qWait(130)
        assert plot.enough and plot.height()<=desired+4,(plot.height(),desired)
        assert host.grab().save(str(ROOT/"evidence/gamepad-trace-panel.png"))
        assert plot.grab().save(str(ROOT/"evidence/gamepad-trace-small.png"))
        compact=[plot.width(),plot.height()]
        # Ask the actual graph for the largest recorded error using a Qt hover event.
        peak_row=max(tracked,key=lambda row:abs(row[1]-row[2]))
        px=round(plot.width()-5+(peak_row[0]-tracked[-1][0])/4*(plot.width()-50))
        pos=C.QPoint(px,plot.height()-6)
        event=G.QHelpEvent(C.QEvent.Type.ToolTip,pos,plot.mapToGlobal(pos))
        W.QApplication.sendEvent(plot,event)
        hover=W.QToolTip.text()
        W.QToolTip.hideText()
        assert "仿真" in hover and "反馈" in hover and "速度" in hover,hover
        host.resize(*available)
        QTest.qWait(95)
        plot.axis.setFocus()
        QTest.keyClick(plot.axis,C.Qt.Key_End)
        assert plot.axis.currentText()=="J2"
        plot.mode.setFocus()
        QTest.keyClick(plot.mode,C.Qt.Key_Down)
        assert plot.mode.currentText()=="跟踪偏差"
        QTest.qWait(65)
        d=plot.grab().toImage()
        QTest.keyClick(plot.mode,C.Qt.Key_End)
        assert plot.mode.currentText()=="反馈速度"
        QTest.qWait(65)
        assert plot.grab().toImage()!=d and len(plot.points)==n
        # Disabled/closed/hidden compact tools do not poll, write simulation state or retain history.
        original_scroll=host.gamepad_dock.scroll.verticalScrollBar().maximum()
        click(plot.enabled)
        wait(lambda:not plot.points)
        assert not plot.axis.isVisible() and not plot.mode.isVisible()
        with patch.object(plot,"observe",side_effect=AssertionError("hidden sampling")):
            QTest.qWait(150)
        click(plot.enabled)
        wait(lambda:len(plot.points)==1)
        host.resize(900,440)
        QTest.qWait(130)
        assert not plot.enough and not plot.enabled.isVisible() and not plot.points
        for w in (pad.keyboard,pad.start_button,pad.stop_button):
            bounds=w.visibleRegion().boundingRect()
            assert bounds.contains(w.rect()),(w.objectName(),bounds,w.rect())
        assert host.gamepad_dock.scroll.horizontalScrollBar().maximum()==0
        with patch.object(plot,"observe",side_effect=AssertionError("collapsed sampling")):
            QTest.qWait(120)
        host.resize(1250,707)
        wait(lambda:plot.enough and plot.points)
        for i in range(4):
            host.showMinimized()
            wait(lambda:host.isMinimized() and not plot.points)
            QTest.qWait(55)
            count=watch.count
            with patch.object(plot,"observe",side_effect=AssertionError("minimized sampling")):
                QTest.qWait(115)
            assert watch.count==count
            host.showNormal()
            wait(lambda:plot.points and len(plot.points)==1)
        click(pad.mapping_button)
        wait(lambda:not plot.isVisible() and not plot.points)
        click(pad.mapping_button)
        wait(lambda:plot.isVisible() and len(plot.points)==1)
        click(pad.dock_button)
        wait(lambda:not pad.embedded and not plot.isVisible())
        assert not plot.points
        click(pad.dock_button)
        wait(lambda:pad.embedded and plot.points)
        # A reset + advance can happen entirely between two GUI frames; time need not decrease.
        host.display_timer.stop()
        host.physics_timer.stop()
        t=plot.points[-1][0]
        generation=s.reset_generation
        s.reset()
        s.start()
        s.advance(round(t/s.dt)+65)
        frame()
        assert s.clock>t and s.reset_generation==generation+1 and len(plot.points)==1
        QTest.qWait(20)
        # Stress the visible readout with 2,400 real simulation/display samples and actual rendering.
        # No second Session.state/joints read for the chart when given the existing GUI state.
        times=[]
        bound=0
        for i in range(2400):
            if i%60==0:
                s.set_target("J1",(.5,.72)[(i//60)%2])
            s.advance(5)
            state=s.state()
            start=perf_counter_ns()
            plot.observe(s,state)
            times.append((perf_counter_ns()-start)/1e6)
            bound=max(bound,len(plot.points))
            if i%160==0:
                plot.mode.setCurrentIndex((i//160)%3)
                plot.axis.setCurrentIndex((i//160)%2)
                plot.grab()
        assert bound<=402 and plot.points[-1][0]-plot.points[0][0]<=4.000001
        last=plot.points[-1][0]
        s.advance(230)
        frame()
        assert plot.points[-1][0]-last>.3
        assert plot.nearest(last+.20) is None
        plot.mode.setCurrentIndex(0)
        plot.axis.setCurrentIndex(0)
        host.resize(*available)
        QTest.qWait(100)
        assert plot.grab().save(str(ROOT/"evidence/gamepad-trace-detail.png"))
        large=[plot.width(),plot.height()]
        redraw=[]
        for _ in range(25):
            t0=perf_counter_ns()
            plot.grab()
            redraw.append((perf_counter_ns()-t0)/1e6)
        # The owner closes the previous tool on project change. Verify a linear joint and units.
        assert host.open_project(other.root/"project.json")
        new=host.show_tool("gamepad",dock=True)
        assert new is not pad
        new.local_feedback()
        host.showNormal()
        host._display()
        QTest.qWait(80)
        new._sample_trace()
        assert new.gap.points and set(new.gap.names)=={"x","y"} and len(new.gap.points)==1
        assert new.gap.points[0][1]["x"][3]==" mm"
        assert new.gap.key[0] is host.session and not host.session.command_timestamp
        return dict(platform=W.QApplication.platformName(),scale=new.devicePixelRatioF(),physical_input=False,
                    axis="J1 / J2 then x / y",compact=compact,expanded=large,real_mouse_samples=len(tracked),
                    observed_s=tracked[-1][0]-tracked[0][0],peak_tracking_error_deg=peak,
                    readings=tracked,qt_hover=hover,paused_unchanged=True,reset_between_display_ticks=True,
                    minimized_cycles=4,minimized_paints=0,controls_unobscured_at=[900,440],
                    scrollbar_when_expanded=original_scroll,stress_steps=2400*5,stress_display_samples=len(times),
                    max_retained=bound,p95_sample_update_ms=float(np.percentile(times,95)),
                    p95_plot_grab_ms=float(np.percentile(redraw,95)),
                    no_hidden_or_collapsed_sampling=True,project_change=True)
    finally:
        host.close()
        QTest.qWait(45)


if __name__=="__main__":
    with TemporaryDirectory() as folder:
        root=Path(folder)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(root/"settings")
        os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
        os.environ.setdefault("QT_SCALE_FACTOR","1.5")
        app=W.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        font = app.font()
        font.setFamily(_film_font(app))
        app.setFont(font)
        report=test(root)
        (ROOT/"evidence/gamepad-trace-plot.json").write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n","utf8")
        print(json.dumps({k:v for k,v in report.items() if k!="readings"}))
