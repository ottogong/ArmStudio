"""Exercise real V2 physics, Qt inputs and an external writer. XInput DLL calls use a fixture."""
import argparse
from collections import Counter
import ctypes as ct
import json
from math import degrees, isfinite, radians
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import get_clock_info, monotonic, monotonic_ns
from unittest.mock import patch

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.control import Session
from studio.gamepad import Binding, Jog, PadState, XInput, _State
from studio.project import Project, atomic_write
from studio.ui import MainWindow
from gamepad_exchange import publisher_process


class VirtualDLL:
    """Fill the same ctypes packet as XInputGetState, including LB and unconnected slots."""
    def __init__(self):
        self.slot = 1
        self.connected = True
        self.packet = self.calls = 0
        self.set()

    def set(self,x=0,y=0,enable=False):
        self.packet += 1
        self.x,self.y = x,y
        self.buttons = 0x100 if enable else 0

    def XInputGetCapabilities(self,index,flags,ptr):
        return 0 if self.connected and index==self.slot else 1167

    def XInputGetState(self,index,ptr):
        self.calls += 1
        if not self.connected or index!=self.slot:
            return 1167
        data = ct.cast(ptr,ct.POINTER(_State)).contents
        data.packet = self.packet
        data.pad.buttons = self.buttons
        data.pad.lx,data.pad.ly = self.x,self.y
        return 0


def command_order(project):
    clock = get_clock_info("time")
    with Session(project) as s:
        # Same wall-clock tick for two user commands, a trajectory and an old controller release.
        with patch("studio.control.time",return_value=1_780_000_000.0):
            for i in range(80):
                jog = Jog(s)
                jog.arm([Binding("LX","J1",.8)],.15)
                jog.poll(PadState())
                s.advance(3)
                jog.poll(PadState({"LX":.65},True))
                first = jog.stamp
                assert jog.moving
                if i%2:
                    s.reset()
                    assert s.command_timestamp is None
                    s.start()
                s.set_target("J1",radians(45))
                second = s.command_timestamp
                assert first<second<=s.state()["received_at"]
                s.advance(2)
                if i%4<2:
                    jog.poll(PadState({"LX":.65},True))
                else:
                    jog.release()
                assert jog.phase=="off" and s.joints()["J1"]["target"]==radians(45)
                assert s.command_timestamp==second
                s.schedule([(.02,{"J1":radians(34)})])
                third = s.command_timestamp
                assert third>second
                s.schedule([(.02,{"J1":radians(30)})])
                fourth = s.command_timestamp
                s.advance(11)
                assert fourth>third and s.command_timestamp==fourth and not s.trajectory_active
                assert s.joints()["J1"]["target"]==radians(30)
            with s.fork() as shadow:
                shadow.set_target("J2",radians(90))
                assert shadow.command_timestamp>fourth and s.command_timestamp==fourth
        return dict(wall_clock=clock.implementation,resolution_s=clock.resolution,constant_time_cycles=80,
                    direct_takeovers=40,reset_takeovers=40,replaced_trajectories=80,overwritten_targets=0)


def targets(s):
    return tuple(j["target"] for j in s.joints().values())


class Exercise:
    def __init__(self,host,dll):
        self.host,self.dll = host,dll
        self.s = host.session
        host.physics_timer.stop()
        host.display_timer.stop()
        host.show()
        host.findChild(G.QAction,"action_gamepad").trigger()
        self.pad = host.workbenches["gamepad"]
        self.pad.activateWindow()
        QTest.qWait(80)
        self.stick = self.pad.keyboard
        self.pad.feedback_timer.stop()
        self.counts = Counter()
        self.polls = 0

    def select(self,value):
        self.pad.release_control()
        self.pad.source.setCurrentIndex(self.pad.source.findData(value))
        assert self.pad.source.currentData()==value

    def arm(self,phase="ready"):
        assert self.pad.jog.phase=="off"
        self.pad.start_button.click()
        self.pad.frequency.stop()
        assert self.pad.jog.phase==phase,(self.pad.status.text(),self.pad.source.currentText())

    def step(self,count=1):
        for _ in range(count):
            self.s.advance(10)
            self.pad.poll()
            self.polls += 1
        assert self.s.status=="running",self.s.state()["error"]
        for j in self.s.joints().values():
            assert isfinite(j["value"]) and j["minimum"]<=j["target"]<=j["maximum"]

    def check_hold(self):
        assert not self.pad.jog.moving
        held = targets(self.s)
        for j in self.s.joints().values():
            clipped = min(j["maximum"],max(j["minimum"],j["value"]))
            assert abs(j["target"]-clipped)<1e-9,j
        self.step(2)
        assert held==targets(self.s)

    def pointer(self,mode,sign,steps):
        self.select("sim")
        self.arm()
        center,r = self.stick.geometry_for(0)
        pos = center.toPoint()
        dest = pos + C.QPoint(round(r*.83*sign),round(r*.57*sign))
        QTest.mousePress(self.stick,C.Qt.LeftButton,pos=pos)
        QTest.mouseMove(self.stick,dest)
        self.step(steps)
        assert self.pad.jog.moving=={"J1","J2"}
        if mode=="capture_loss":
            W.QApplication.sendEvent(self.stick,C.QEvent(C.QEvent.Type.UngrabMouse))
        elif mode=="escape":
            QTest.keyClick(self.stick,C.Qt.Key_Escape)
        elif mode=="deactivate":
            W.QApplication.sendEvent(self.pad,C.QEvent(C.QEvent.Type.WindowDeactivate))
        QTest.mouseRelease(self.stick,C.Qt.LeftButton,pos=dest)
        assert self.stick.drag is None and not self.stick.state().enable
        self.check_hold()
        self.counts[mode]+=1

    def keys(self,sign,steps):
        self.select("sim")
        self.arm()
        keys = [C.Qt.Key_Space,C.Qt.Key_A if sign==1 else C.Qt.Key_D,C.Qt.Key_W if sign==1 else C.Qt.Key_S]
        for key in keys:
            QTest.keyPress(self.stick,key)
        self.step(steps)
        assert self.pad.jog.moving=={"J1","J2"}
        W.QApplication.sendEvent(self.stick,G.QFocusEvent(C.QEvent.Type.FocusOut))
        self.check_hold()
        for key in keys:
            QTest.keyRelease(self.stick,key)
        assert not self.stick.pressed
        self.counts["keyboard_focus_loss"]+=1

    def xinput(self,sign,steps):
        d = self.dll
        d.set()
        self.select(d.slot)
        self.arm()
        d.set(22937*sign,-16384*sign,True)
        self.step(steps)
        assert self.pad.jog.moving=={"J1","J2"}
        old = self.pad.monitor.identity
        d.connected=False
        self.step()
        assert self.pad.jog.phase=="off" and self.pad.monitor.identity is None
        assert "断开" in self.pad.status.text()
        self.check_hold()
        d.connected=True
        held = targets(self.s)
        self.step()
        self.arm("neutral")
        self.step(2)
        assert targets(self.s)==held and self.pad.monitor.identity!=old
        d.set()
        self.step()
        assert self.pad.jog.phase=="ready"
        d.set(-32768,32767,True)
        self.step(2)
        assert self.pad.jog.axes=={"LX":-1.,"LY":1.}
        d.set()
        self.step()
        self.check_hold()
        self.counts["xinput_disconnect_reconnect"]+=1

    def soak(self,seconds):
        started = monotonic()
        start,initial = self.s.clock,self.polls
        step = 0
        while self.s.clock-start<seconds:
            sign = 1 if step%2==0 else -1
            self.pointer(("mouse_release","capture_loss","escape","deactivate")[step%4],sign,47)
            self.xinput(-sign,46)
            self.keys(-sign,43)
            self.xinput(sign,45)
            step += 1
            W.QApplication.processEvents()
        self.pad.release_control()
        return dict(sim_s=self.s.clock-start,wall_s=monotonic()-started,
                    physical_steps=round((self.s.clock-start)/self.s.dt),polls=self.polls-initial,
                    cycles=step,events=dict(self.counts),xinput_reads=self.dll.calls,
                    final_angles_deg={n:degrees(j["value"]) for n,j in self.s.joints().items()})

    def external(self,path):
        self.select("snapshot")
        self.pad.set_input_file(path)
        with publisher_process(ROOT/"studio",path) as send:
            send()
            self.arm()
            sent = monotonic_ns()
            send({"LX":.8,"LY":-.6},True)
            self.step()
            # Leave the last enabled packet frozen. Use the actual Qt input timer, no fake time.
            self.pad.frequency.start()
            while self.pad.jog.phase!="off":
                QTest.qWait(4)
                assert monotonic_ns()-sent<2_000_000_000
            wall_timeout_ms = (monotonic_ns()-sent)/1e6
            assert "过期" in self.pad.status.text() and wall_timeout_ms>=250
            self.check_hold()
            cases = ("missing","partial","oversize","invalid_utf8","duplicate_key","schema","new_session",
                     "old_seq","change_same_seq","ahead","stale","decreasing_stamp","bad_enable","nan","infinite",
                     "string_axis","large_axis","unknown_axis","bool_axis","unknown_field")
            for case in cases:
                send({"LX":.8,"LY":-.6},True)
                held = targets(self.s)
                self.step()
                self.arm("neutral")
                self.step(2)
                assert held==targets(self.s)
                send()
                self.step()
                assert self.pad.jog.phase=="ready"
                send({"LX":-.7,"LY":.5},True)
                self.step(3)
                assert self.pad.jog.moving=={"J1","J2"}
                saved = json.loads(path.read_bytes())
                if case=="missing":
                    path.unlink()
                elif case=="new_session":
                    send({"LX":1.},True,True)
                else:
                    raw = {"partial":b'{"axes":',"oversize":b'x'*4097,"invalid_utf8":b'\xff',
                           "duplicate_key":b'{"axes":{"LX":1,"LX":0}}'}.get(case)
                    if raw is None:
                        changes = dict(schema=dict(schema="unknown"),old_seq=dict(seq=1),
                            change_same_seq=dict(enable=False),ahead=dict(mono_ns=saved["mono_ns"]+2_000_000_000),
                            stale=dict(mono_ns=saved["mono_ns"]-500_000_000),
                            decreasing_stamp=dict(mono_ns=saved["mono_ns"]-1,seq=saved["seq"]+1),
                            bad_enable=dict(enable=1),unknown_field=dict(extra=1),
                            nan=dict(axes={"LX":float("nan")}),infinite=dict(axes={"LX":float("inf")}),
                            string_axis=dict(axes={"LX":"0.5"}),large_axis=dict(axes={"LX":1.2}),
                            unknown_axis=dict(axes={"NOPE":.3}),bool_axis=dict(axes={"LX":True}))
                        raw = json.dumps(dict(saved,**changes[case])).encode()
                    atomic_write(path,raw)
                self.step()
                assert self.pad.jog.phase=="off" and self.pad.monitor.raw is None,case
                self.check_hold()
            send()
            self.arm()
            send({"LX":.7,"LY":-.6},True)
            self.step(3)
            assert self.pad.jog.moving=={"J1","J2"}
            self.pad.stop_button.click()
            self.check_hold()
            return dict(timeout_ms=wall_timeout_ms,invalid=cases,manual_recoveries=len(cases)+1,
                        publisher="separate stdlib Python process -I -S")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--seconds",default=600.,type=float,help="minimum simulation seconds")
    args=parser.parse_args()
    assert isfinite(args.seconds) and args.seconds>0
    os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
    os.environ.setdefault("QT_SCALE_FACTOR","1.5")
    with TemporaryDirectory(prefix="armstudio-gamepad-stress-") as tmp:
        root = Path(tmp)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(root/"设置")
        app=W.QApplication([])
        project=Project.open(ROOT/"examples/V2_J1_J2").save_as(root/"压力试车")
        report=dict(physical_device=False,xinput="injected ctypes XInput DLL fixture",qpa=app.platformName(),
                    order=command_order(project),step_s=project.data["timestep"])
        dll=VirtualDLL()
        with patch.object(XInput,"__init__",lambda this:setattr(this,"dll",dll)):
            host=MainWindow(project)
            try:
                trial=Exercise(host,dll)
                report["external"]=trial.external(root/"外部快照.json")
                report["soak"]=trial.soak(args.seconds)
            finally:
                host.close()
                QTest.qWait(30)
        if args.seconds>=600.:
            (ROOT/"evidence/gamepad-stress.json").write_text(json.dumps(report,indent=2)+"\n","utf8")
        print(json.dumps(report))


if __name__=="__main__":
    main()
