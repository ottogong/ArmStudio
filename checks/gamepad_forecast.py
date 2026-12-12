"""Read-only held-input forecasts on temporary V2, R2, B125 and Cartesian examples."""
from contextlib import contextmanager
import json
from math import radians
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.arm_guidance import HORIZON, predict
from studio.collision_planning import FrozenScene
from studio.control import Session
from studio.experiment_movie import _film_font
from studio.gamepad import Binding, Jog, PadState, default_bindings
from studio.gamepad_world import WorldMapping
from studio.planar_motion import PlanarArm
from studio.project import Project
from studio.scene import make_object
from studio.ui import MainWindow


@contextmanager
def unchanged(jog):
    s = jog.session
    d = s.engine.data
    def capture():
        return (s.clock,s.command_timestamp,s.status,jog.phase,jog.clock,jog.stamp,dict(jog.axes),set(jog.moving),
                *(getattr(d,n).tobytes() for n in ("ctrl","qpos","qvel","userdata","geom_xpos","qacc","qfrc_applied")))
    before = capture()
    with patch.object(s,"set_target",side_effect=AssertionError("预测不可下发命令")):
        yield
    assert before==capture()


def active(session,axes,world=None,bindings=None):
    j = Jog(session)
    j.arm(bindings or default_bindings(session.joints()),0.,world=world)
    j.poll(PadState())
    j.poll(PadState(axes,True))
    assert j.phase=="active"
    return j


def benchmark(jog,arm,repeats):
    joints = jog.session.joints()
    samples = []
    with unchanged(jog):
        for _ in range(repeats):
            start = perf_counter_ns()
            result = predict(jog,arm,joints)
            samples.append((perf_counter_ns()-start)/1e6)
    metrics = np.percentile(samples,[50,95,100])
    return result,dict(repeats=repeats,p50_ms=metrics[0],p95_ms=metrics[1],peak_ms=metrics[2])


def geometry(project):
    with Session(project) as s:
        arm = PlanarArm(s.engine)
        j = active(s,{"LX":1.})
        f,stats = benchmark(j,arm,220)
        assert not f.limited and f.contact["pair"]==("forearm_rail","guard")
        scene = FrozenScene(s,arm.names)
        first = None
        for lag in np.arange(401)/1000:
            scene.pose(scene.start+np.array([.8*lag,0.]))
            hits = scene.contacts(scene.data)
            if hits:
                first = hits[0]
                break
        assert first and set(first["pair"])==set(f.contact["pair"])
        assert 0<=f.contact["time"]-lag<=HORIZON/12
        assert np.linalg.norm(np.asarray(first["pos"])-f.contact["pos"])<.03
        for value in np.linspace(-1.,0.,61):
            j.poll(PadState({"LX":float(value)},True))
            reverse = predict(j,arm,s.joints())
            assert reverse.contact is None and not reverse.limited
        j.release()
        assert not predict(j,arm,s.joints()).direction
        j = active(s,{"LX":1.},bindings=[Binding("LX","J1",.8,True)])
        flip = predict(j,arm,s.joints())
        assert not flip.contact and flip.path[-1][0]>flip.target[0]
        j.release()
        j = active(s,{"LX":.9,"LY":.6},world=WorldMapping())
        world,performance = benchmark(j,arm,90)
        expected = j.world.targets(j.axes,.02,s.joints(),j.moving)
        assert np.allclose(world.path[1],s.engine.forward(expected)["pos"],atol=1e-9,rtol=0)
        assert not world.limited and not world.contact
        j.poll(PadState({"RT-LT":1.},True))
        off_plane = predict(j,arm,s.joints())
        assert off_plane.limited and "世界方向" in off_plane.warning() and len(off_plane.path)==1
        j.release()
        j = active(s,{"LX":1.},world=WorldMapping(speed=.15))
        slowed = predict(j,arm,s.joints())
        assert slowed.limited and np.linalg.norm(slowed.path[-1]-slowed.target)<=.040001
        assert np.isclose(np.linalg.norm(slowed.request[-1]-slowed.target),.06)
        j.release()
        return dict(contacts=f.contact,reference_first_s=lag,reference_pos_m=first["pos"],
                    reverse_clear=61,inverse_mapping=True,read_only=True,world_first_step_match=True,
                    world_z_rejected=True,world_request_mm=60.,world_estimate_mm=1000*np.linalg.norm(
                        slowed.path[-1]-slowed.target),joint_timing=stats,world_timing=performance)


def other_models():
    results={}
    for name in ("Arm500_R2","V1_B125","xy_obstacle"):
        with Session.load(ROOT/"examples"/name) as s:
            if name=="xy_obstacle":
                j = active(s,{"LX":1.},bindings=[Binding("LX","x",.15)])
                f,_ = benchmark(j,None,16)
                assert f.contact and "barrier" in f.contact["pair"]
                results[name]=f.contact
                continue
            arm = PlanarArm(s.engine)
            j = active(s,{"LX":.3})
            path,_ = benchmark(j,arm,35)
            assert s.engine.data.ncon and not path.contact
            if name=="V1_B125":
                assert "奇异" in path.warning() and not path.limited
                j.release()
                j = active(s,{"LX":.3},world=WorldMapping())
                blocked,_ = benchmark(j,arm,16)
                assert blocked.limited and "奇异" in blocked.warning() and len(blocked.path)==1
                results[name]=dict(ignored_static=True,singularity=blocked.warning())
            else:
                j.release()
                j = active(s,{"LX":.5,"LY":.4},world=WorldMapping())
                f,_ = benchmark(j,arm,14)
                expected = j.world.targets(j.axes,.02,s.joints(),j.moving)
                assert np.allclose(f.path[1],s.engine.forward(expected)["pos"],atol=1e-9,rtol=0)
                results[name]=dict(ignored_static=True,world_first_step_match=True)
    return results


def desktop(project):
    host=MainWindow(project)
    host.resize(1250,748)
    host.physics_timer.stop()
    host.display_timer.stop()
    host.show()
    host.activateWindow()
    QTest.qWait(80)
    pad = host.show_tool("gamepad",dock=True)
    session = host.session
    view = host.viewport
    def settle():
        view.dirty=True
        host._display()
        pad.local_feedback()
        QTest.qWait(12)
        assert not host._render_failed,host.console.toPlainText()[-400:]
    def hold(x,y):
        pad.start_button.click()
        assert pad.jog.phase=="ready",pad.status.text()
        center,r=pad.keyboard.geometry_for(0)
        drag = (center+C.QPointF(x*r,-y*r)).toPoint()
        QTest.mousePress(pad.keyboard,C.Qt.LeftButton,pos=center.toPoint())
        QTest.mouseMove(pad.keyboard,drag)
        session.advance(8)
        pad.poll()
        assert pad.jog.phase=="active"
        with unchanged(pad.jog):
            settle()
        result=predict(pad.jog,host.tip_drag.arm,session.joints())
        assert pad.forecast_hint.toolTip()==result.warning()
        assert not pad.forecast_hint.visibleRegion().isEmpty()
        return drag,result
    def release(drag):
        QTest.mouseRelease(pad.keyboard,C.Qt.LeftButton,pos=drag)
        pad.stop_button.click()
        settle()
        assert not pad.forecast_hint.text() and pad.jog.phase=="off"
    def frame_cost():
        timings = {}
        for flag in (False,True):
            pad.guides.setChecked(flag)
            samples = []
            with unchanged(pad.jog):
                for _ in range(27):
                    view.dirty=True
                    start=perf_counter_ns()
                    host._display()
                    samples.append((perf_counter_ns()-start)/1e6)
                    assert not host._render_failed
            timings["with_guides" if flag else "baseline"] = dict(
                p50_ms=float(np.median(samples[2:])),p95_ms=float(np.percentile(samples[2:],95)))
        return timings
    try:
        QTest.qWait(60)
        assert pad.embedded
        view.azimuth,view.elevation=320,-63
        view.distance,view.center=.64,[.12,.041,.095]
        point,hit=hold(1,0)
        assert hit.contact and "guard" in hit.warning()
        assert host.grab().save(str(ROOT/"evidence/gamepad-forecast-dock.png"))
        msg=pad.forecast_hint.text()
        shown=view.image.copy()
        pad.guides.click()
        with unchanged(pad.jog):
            settle()
        assert shown!=view.image and not pad.forecast_hint.text()
        pad.guides.click()
        elapsed = frame_cost()
        size_px = [view.image.width(),view.image.height()]
        release(point)
        pad.dock_button.click()
        QTest.qWait(55)
        assert pad.isWindow() and not pad.embedded
        pad.resize(675,580)
        pad.view_button.click()
        session.set_target("J2",radians(154))
        session.start()
        session.advance(1450)
        session.pause()
        view.azimuth,view.elevation=90,-80
        view.distance,view.center=.45,[.11,-.06,.15]
        settle()
        point,limited=hold(.67,.73)
        assert limited.limited and "J2" in limited.warning() and not limited.contact
        assert np.linalg.norm(limited.path[-1]-limited.request[-1])>.01
        assert pad.scene_view.frame.image==view.image and pad.scene_view.isVisible()
        assert pad.grab().save(str(ROOT/"evidence/gamepad-forecast-window.png"))
        result=dict(scale=pad.devicePixelRatioF(),panel=[host.width(),host.height()],floating=[pad.width(),pad.height()],
                    full_frame_25_samples=elapsed,render_size_px=size_px,
                    dock_warning=msg,warning_full=hit.warning(),floating_hint=pad.forecast_hint.text(),
                    held_input=limited.direction,request_mm=(limited.request[-1]*1000).tolist(),
                    limited_mm=(limited.path[-1]*1000).tolist())
        release(point)
        return result
    finally:
        host.close()
        QTest.qWait(40)


if __name__=="__main__":
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(root/"设置")
        os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
        os.environ.setdefault("QT_SCALE_FACTOR","1.5")
        app = W.QApplication([])
        font = app.font()
        font.setFamily(_film_font(app))
        app.setFont(font)
        project = Project.open(ROOT/"examples/V2_J1_J2").save_as(root/"预测夹具")
        box=make_object("guard","obstacle")
        box.update(pos=[.040,.215,.07],size=[.028,.032,.14],rgba=[.9,.26,.16,1])
        project.data["scene"].append(box)
        project.save()
        report=dict(software_only=True,platform=app.platformName(),obstacle=box,
                    geometry=geometry(project),other=other_models(),desktop=desktop(project))
        (ROOT/"evidence/gamepad-forecast.json").write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n","utf8")
        print(json.dumps(report))
