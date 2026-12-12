"""用真实 MuJoCo 后台结果检验切换工程、复位及窗口销毁的三个交界时刻。"""
import argparse
import json
import os
from pathlib import Path
from random import Random
import sys
from tempfile import TemporaryDirectory
from threading import Event, enumerate as threads
from time import monotonic
import traceback
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
SEEDS=(41,207,1600)  # Each of the four visible actions meets all three worker boundaries.


class Jobs:
    """只在实际计算的取消查询或真实结果返回边界设置同步点。"""
    def __init__(self,dock,stage):
        self.stage=stage
        self.release=Event()
        self.ready=[]
        self.tasks=[]
        self.cancel=[]
        submit=dock.pool.submit

        def gated(fn,*args,**kw):
            ready=Event()
            self.ready.append(ready)
            flag=kw["cancelled"]
            check=flag if callable(flag) else flag.is_set
            self.cancel.append(check)
            def run():
                calls=0
                def stopped():
                    nonlocal calls
                    calls+=1
                    if calls==12 and stage=="computing":
                        ready.set()
                        assert self.release.wait(6),"取消未放行"
                    return check()
                data=fn(*args,**{**kw,"cancelled":stopped})
                if stage!="computing":
                    ready.set()
                    assert self.release.wait(6),"结果未放行"
                return data
            future=submit(run)
            self.tasks.append(future)
            return future

        with patch.object(dock.pool,"submit",gated):
            dock.map_btn.click()
            dock.comparison.start_action.trigger()
        assert len(self.ready)==2

    def before(self):
        from checks.desktop import await_condition
        await_condition(lambda:all(e.is_set() for e in self.ready),"计算未到同步点",6)

    def return_before_switch(self):
        if self.stage=="returned":
            self.release.set()
            for job in self.tasks:
                job.result(2)  # Two completed futures; no intervening Qt delivery.

    def after(self):
        self.release.set()
        reports=[f.result(3) for f in self.tasks]
        assert all(check() for check in self.cancel)
        if self.stage=="computing":
            assert not reports[0]["complete"] and reports[1]["joint"]["cancelled"]
        else:
            assert reports[0]["complete"] and not reports[1]["joint"]["cancelled"]


def exercise(folder):
    from PySide6 import QtCore as C,QtWidgets as W
    from PySide6.QtTest import QTest
    from shiboken6 import isValid
    import numpy as np
    from checks.desktop import await_condition
    from studio.control import Session
    from studio.example_workspace import copy_template
    from studio.gamepad import XInput
    from studio.ui import MainWindow
    from studio.v2_layout import Layout,save_variant
    from studio.v2_practice import detour_post
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    errors=[]
    notices=[]
    sys.excepthook=lambda *info:errors.append("".join(traceback.format_exception(*info)))
    C.qInstallMessageHandler(lambda kind,context,message:notices.append(message))
    v2=copy_template(ROOT/"examples/V2_J1_J2",folder/"原布局",prepare=detour_post)
    moved=save_variant(v2,Layout(320,(95,-110,65)),folder/"320 mm 高底座")
    bench=copy_template(ROOT/"examples/bench",folder/"教学台架")
    expected={}
    for p in (v2,moved,bench):
        with Session(p) as sample:
            expected[p.root]=(sample.engine.data.qpos.tobytes(),sample.engine.data.ctrl.tobytes(),
                              sample.pose()["pos"])
    assert np.linalg.norm(np.subtract(expected[moved.root][2],expected[v2.root][2]))>.05
    out=[]
    bursts=[]

    def fresh(host):
        s=host.session
        actual=(s.engine.data.qpos.tobytes(),s.engine.data.ctrl.tobytes(),s.pose()["pos"])
        assert actual==expected[s.project.root] and not s.trajectory_active and s.clock==0.
        assert not host.tip_drag.dragging and not host.tip_drag.preview
        assert not errors,errors

    def drag(host):
        tip,view=host.tip_drag,host.viewport
        tip.fit_reach()
        host._display()
        def pixel(point):
            x,y=view.tools.frame.project(point)
            return C.QPoint(round(x*view.width()),round(y*view.height()))
        start=pixel(host.session.pose()["pos"])
        end=pixel(tip.arm.point(tip.arm.reference+[.13,-.09]))
        QTest.mousePress(view,C.Qt.LeftButton,pos=start)
        QTest.mouseMove(view,end)
        assert tip.dragging and tip.preview is not None
        return end

    with patch.object(XInput,"__init__",lambda self:setattr(self,"dll",None)):
        for seed in SEEDS:
            rng=Random(seed)
            stages=["computing","returning","returned"]
            rng.shuffle(stages)
            stages.append(("computing","returning","returned")[SEEDS.index(seed)])
            host=MainWindow(v2)
            host.resize(1250,730)
            host.show()
            host.activateWindow()
            host.physics_timer.stop()
            dock=host.show_tool("cspace")
            QTest.qWait(24)
            try:
                for index,(stage,action) in enumerate(zip(stages,("new_v2","reset","bench","destroy"))):
                    dock=host.show_tool("cspace")
                    dock.example()
                    assert dock.line and dock.view.planned
                    if index==0:
                        sp=dock.snapshot()
                        deg=np.radians([65.,80.])
                        dock.show_segments(sp,[sp.start,deg],"已知立柱")
                        assert dock.first_blocked is not None
                    jobs=Jobs(dock,stage)
                    try:
                        jobs.before()
                        pad=None
                        end=None
                        if index in (0,3):
                            end=drag(host)
                        else:
                            pad=host.show_tool("gamepad",dock=True)
                            pad.start_button.click()
                            center,r=pad.keyboard.geometry_for(0)
                            dest=(center+C.QPointF(.9*r,0)).toPoint()
                            QTest.mousePress(pad.keyboard,C.Qt.LeftButton,pos=center.toPoint())
                            QTest.mouseMove(pad.keyboard,dest)
                            host.session.advance(14)
                            pad.poll()
                            assert pad.jog.phase=="active",pad.status.text()
                            assert any(pad.jog.axes.values())
                        # The selected canvas point is intentionally waiting for its throttle timer.
                        jobs.return_before_switch()
                        assert dock.future is jobs.tasks[0] and dock.comparison.future is jobs.tasks[1]
                        dock.queue_selection(*[v+.015 for v in dock.space.start])
                        C.QTimer.singleShot(0,dock,dock.tick)
                        started=monotonic()
                        if action=="destroy":
                            assert host.close()
                            host.deleteLater()
                            C.QCoreApplication.sendPostedEvents(None,C.QEvent.DeferredDelete)
                            assert not isValid(host) and not isValid(dock)
                        elif action=="reset":
                            host._transport("reset")
                            # Give a queued result and canvas timer precedence over the first new frame.
                            dock.tick()
                            host._display()
                        else:
                            dest=moved if action=="new_v2" else bench
                            assert host.open_project(dest.root/"project.json")
                            host._display()
                        switch_ms=1000*(monotonic()-started)
                        assert switch_ms<4000,(action,switch_ms)
                        if action!="destroy":
                            if end:
                                QTest.mouseRelease(host.viewport,C.Qt.LeftButton,pos=end)
                            if pad and isValid(pad):
                                QTest.mouseRelease(pad.keyboard,C.Qt.LeftButton,pos=center.toPoint())
                            fresh(host)
                            assert not dock.frame and not dock.grid and not dock.view.planned
                            assert not dock.view.blocked_samples and not dock.view.alternate
                            assert not dock.store_btn.isEnabled() and not dock.throttle.isActive()
                            dock.example()
                            backlog=None
                            if action=="bench" and stage!="returned":
                                # The previous pair is still occupying both worker threads.
                                # A third project arrives before either queued job can start.
                                dock.map_btn.click()
                                dock.comparison.start_action.trigger()
                                backlog=(dock.future,dock.comparison.future)
                                assert all(f and not f.running() for f in backlog)
                                assert host.open_project(moved.root/"project.json")
                                assert host.open_project(bench.root/"project.json")
                                host._display()
                                if pad and isValid(pad):
                                    assert pad.jog.phase=="off"
                                new_pad=host.show_tool("gamepad",dock=True)
                                QTest.mouseRelease(new_pad.keyboard,C.Qt.LeftButton,pos=new_pad.keyboard.rect().center())
                                assert new_pad.jog.phase=="off"
                                fresh(host)
                                dock.example()
                            current=dock.frame["xyz"].copy()
                            controls=host.session.joints()
                            q={n:v["target"] for n,v in controls.items() if v["target"] is not None}
                            q.update(zip(dock.names,dock.frame["q"]))
                            assert np.allclose(current,host.session.engine.forward(q)["pos"],atol=1e-10)
                        jobs.after()
                        if action=="bench" and backlog:
                            status=[("cancelled" if f.cancelled() else f.result(2)["checked"]) for f in backlog]
                            assert status==["cancelled","cancelled"],("旧项目排队任务仍进入计算，实际采样数",status)
                            bursts.append(dict(seed=seed,projects=["bench","320 mm","bench"],
                                               queued_jobs_not_started=len(backlog)))
                        QTest.qWait(85)  # Deliver any old deferred deletion, release, selection and result poll.
                        if action!="destroy":
                            assert not dock.grid and not dock.comparison.result and dock.frame["xyz"]==current
                            assert dock.contacts is not None and not host._render_failed
                            fresh(host)
                            if pad:
                                assert (not isValid(pad) if action=="bench" else pad.jog.phase=="off")
                        else:
                            await_condition(lambda:not any(t.name.startswith("ArmStudio C-space") for t in threads()),
                                            "关闭后构型线程仍存活",3)
                        out.append(dict(seed=seed,phase=stage,action=action,wall_ms=round(switch_ms,2)))
                    finally:
                        jobs.release.set()
            finally:
                if isValid(host):
                    host.close()
                    host.deleteLater()
                    C.QCoreApplication.sendPostedEvents(None,C.QEvent.DeferredDelete)
    bad=[m for m in notices if any(v in m.lower() for v in
                                   ("already deleted","destroyed while","different thread","another thread"))]
    assert not errors and not bad,(errors,bad)
    return dict(qt=app.platformName(),device_pixel_ratio=app.primaryScreen().devicePixelRatio(),
                seeds=SEEDS,physical_devices=False,
                initial_tcp_mm={p.name:[round(x*1000,4) for x in v[2]] for p,v in expected.items()},
                transitions=out,jobs_verified=2*len(out),slot_errors=errors,qt_lifecycle_warnings=bad,
                rapid_switches=bursts,
                cspace_threads_alive_after_close=[t.name for t in threads() if t.name.startswith("ArmStudio C-space")])


def private(folder):
    import ctypes
    from ctypes.wintypes import DWORD
    from portable_gui_launcher import PrivateDesktop
    with PrivateDesktop() as desktop:
        env=dict(os.environ,ARMSTUDIO_SETTINGS_DIR=str(folder/"临时设置"),QT_QPA_PLATFORM="windows",
                 QT_SCALE_FACTOR="1.5",PYTHONDONTWRITEBYTECODE="1")
        desktop.start(Path(sys.executable).with_name("pythonw.exe"),["-B","-X","utf8",Path(__file__).resolve(),
                      "--worker",folder],folder,env)
        until=monotonic()+75
        while desktop.kernel.WaitForSingleObject(desktop.proc,50)!=0:
            if monotonic()>until:
                raise TimeoutError("私有桌面未能在 75 秒内退出")
        if (folder/"error.txt").is_file():
            raise RuntimeError((folder/"error.txt").read_text("utf8"))
        code=DWORD()
        assert desktop.kernel.GetExitCodeProcess(desktop.proc,ctypes.byref(code)) and code.value==0,code.value
        result=json.loads((folder/"result.json").read_bytes())
        result["private_desktop_process_exit"]=code.value
        return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--offscreen",action="store_true")
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    if args.worker:
        try:
            result=exercise(args.worker)
            (args.worker/"result.json").write_text(json.dumps(result,ensure_ascii=False),"utf8")
        except BaseException:
            (args.worker/"error.txt").write_text(traceback.format_exc(),"utf8")
            raise
    else:
        with TemporaryDirectory(prefix="ArmStudio 跨工程时序 ") as tmp:
            folder=Path(tmp)
            if args.offscreen:
                os.environ.update(ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"),QT_QPA_PLATFORM="offscreen")
                try:
                    result=exercise(folder)
                except BaseException:
                    traceback.print_exc()
                    raise
            else:
                result=private(folder)
            if args.report:
                args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n","utf8")
            print(json.dumps(result,ensure_ascii=True))
