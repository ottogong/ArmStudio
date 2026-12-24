"""Exercise the real Tools action, V2 MuJoCo viewport and pySerial software I/O. No hardware."""
import json
from math import degrees, isclose, radians
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest.mock import patch

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest
import serial

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.control import Session
from studio.encoder_live_widgets import CalibrationDialog, PortChoice
from studio.encoder_pose import calibration_model, load_profile
from studio.experiment_movie import _film_font
from studio.project import Project
from studio.ui import MainWindow


def wait(condition):
    end = monotonic()+12
    while not condition():
        QTest.qWait(5)
        if monotonic()>end:
            raise TimeoutError("等待 UI、软件串口或三维渲染超时")


def modal(button,dialog_type,fn):
    errors = []
    def inspect():
        dlg = W.QApplication.activeModalWidget()
        try:
            assert isinstance(dlg,dialog_type),dlg
            fn(dlg)
        except BaseException as exc:
            errors.append(exc)
            if dlg:
                dlg.reject()
    C.QTimer.singleShot(5,inspect)
    button.click()
    if errors:
        raise errors[0]


def image_data(image):
    image = image.convertToFormat(G.QImage.Format.Format_RGB32)
    return np.frombuffer(image.constBits(),dtype=np.uint32).copy()


def wire(ms,j1=16380,j2=8000,**bad):
    def axis(raw):
        return dict(ok=True,raw=raw,i2c_status=0,deg=round(raw*360/16384,4))
    return json.dumps(dict(source="r2_mt6701",ms=ms,J1=axis(j1),J2=dict(axis(j2),**bad)))


class RxOnly:
    """In-process fault injector for the device branch. Never calls the OS serial API."""
    def __init__(self):
        self.fail,self.closed = Event(),Event()
        self.writes = 0
        self.rx = (wire(20)+"\n").encode("ascii")

    def open(self):
        assert self.dtr is self.rts is False

    @property
    def in_waiting(self):
        return len(self.rx)

    def read(self,n):
        if not self.rx and self.fail.wait(.02):
            raise OSError("fixture disconnect")
        out,self.rx = self.rx[:n],self.rx[n:]
        return out

    def write(self,data):
        self.writes += 1
        raise AssertionError("只读连接不能发送字节")

    def close(self):
        self.closed.set()


def test_window(root):
    project = Project.open(ROOT/"examples/V2_J1_J2").save_as(root/"双轴监测")
    host = MainWindow(project)
    host.show()
    host.resize(1260,830)
    QTest.qWait(120)
    host.viewport.azimuth,host.viewport.elevation = 337,-53
    host.viewport.center,host.viewport.distance = [.122,.07,.106],.59
    host.viewport.dirty = True
    report = dict(physical_board=False,pyserial="loop://",clock="host monotonic after RX, not wire latency")
    try:
        action = host.findChild(G.QAction,"action_encoder_live")
        action.trigger()
        win = host.workbenches["encoder_live"]
        wait(lambda:win.isVisible() and not host.viewport.image.isNull())
        host._display()
        assert not host._render_failed,host.console.toPlainText()
        baseline = image_data(host.viewport.image)
        session = host.session
        d = session.engine.data
        before = (session.clock,d.qpos.copy(),d.qvel.copy(),d.ctrl.copy())
        win.demo_btn.click()
        wait(lambda:win.source and win.source.seq>19 and host.tip_drag.encoder is not None)
        win._display()
        host._display()
        assert not host._render_failed,host.console.toPlainText()
        assert win.overlay()[1]=="软件回环"
        changed = int(np.count_nonzero(baseline!=image_data(host.viewport.image)))
        assert changed>500,changed
        assert win.grab().save(str(ROOT/"evidence/v2-encoder-live.png"))
        assert host.viewport.image.save(str(ROOT/"evidence/v2-encoder-overlay.png"))
        obs = win.sample
        assert obs["observed_xyz"]
        assert np.allclose(obs["observed_xyz"][-1],session.engine.forward(obs["angles"])["pos"],atol=1e-9)
        report.update(live_board_ms=win.observation.board_ms,host_age_ms=win.observation.age_s*1000,
                      feedback_deg={n:degrees(v) for n,v in obs["simulated"].items()},
                      observed_deg={n:degrees(v) for n,v in obs["angles"].items()},
                      error_deg=obs["delta_deg"],main_changed_pixels=changed,software_tool_xyz_m=obs["observed_xyz"][-1])
        win.gap.click()
        wait(lambda:win.status.text()=="断流" and host.tip_drag.encoder is None)
        assert win.overlay() is None and not win.sample["delta_deg"]
        assert win.observation.age_s>.15
        report["stale_age_ms"] = win.observation.age_s*1000
        report["remaining_changed_pixels"] = int(np.count_nonzero(baseline!=image_data(host.viewport.image)))
        assert report["remaining_changed_pixels"]==0
        win.gap.click()
        wait(lambda:win.overlay() is not None and host.tip_drag.encoder is not None)
        win.clear_btn.click()
        wait(lambda:host.tip_drag.encoder is None)
        assert win.loop is None and not win.pulse.isActive()
        host.display_timer.stop()
        win.resize(620,465)

        # Reuse a user-opened serial monitor. Only this fixture's monitor sends to loop://.
        monitor = host.show_tool("arduino").show_monitor()
        monitor.port.setCurrentIndex(monitor.port.findData("loop://"))
        monitor.baud.setCurrentText("115200")
        def connect():
            monitor.connect_btn.click()
            wait(lambda:monitor.opened)
            def accept(dlg):
                assert dlg.port.currentData() is None and not dlg.baud.isEnabled()
                dlg.accept()
            modal(win.port,PortChoice,accept)
            assert win.source is monitor.reader.feed and not win.axes
        def send(ms,*args,split=False,**kwargs):
            message = wire(ms,*args,**kwargs)
            if split:
                monitor.endings.setCurrentText("无换行")
                monitor.send_text.setText(message[:37])
                monitor.send_btn.click()
                QTest.qWait(80)
                assert win.source.seq==0
                message = message[37:]
            monitor.endings.setCurrentText("LF")
            monitor.send_text.setText(message)
            monitor.send_btn.click()
            wait(lambda:win.source.snapshot()["board_ms"]==ms)
            win._display()
        connect()
        send(1000,split=True)
        assert not win.sample["angles"] and win.observation.readings["J1"][0]==16380
        profile = project.root/"firmware"/"calibration"/"测试装配.json"
        def calibrate(dlg):
            assert dlg.fields["J1"][1].value()==16380
            dlg.identifier.setText("V2 测试原点")
            for name,angle,sign in (("J1",30,1),("J2",95,-1)):
                use,raw,known,direction = dlg.fields[name]
                use.setChecked(True)
                known.setText(str(angle))
                direction.setCurrentIndex(direction.findData(sign))
            with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(profile),"")):
                dlg.save()
        modal(win.calibrate_btn,CalibrationDialog,calibrate)
        assert profile.exists() and session.board_feed is None
        assert monitor.reader.feed.snapshot()["calibration"]=="unselected"
        send(1050,4,8300)
        assert isclose(win.sample["delta_deg"]["J1"],8*360/16384,abs_tol=1e-7)
        assert isclose(win.sample["delta_deg"]["J2"],-300*360/16384,abs_tol=1e-7)
        report["cross_zero_delta_deg"] = win.sample["delta_deg"]
        for ms,params,reason in ((1100,{"i2c_status":4},"I²C"),
                                 (1150,{"saturated":True},"饱和"),
                                 (1200,{"deg":0},"不一致"),
                                 (1250,{"j2":200},"限位")):
            send(ms,**params)
            assert set(win.sample["angles"])=={"J1"} and reason in win.sample["reasons"]["J2"]
            assert win.overlay() is None and win.sample["observed_xyz"] is None
        send(1300)
        prior = win.source.arrived
        send(1300,5)
        wait(lambda:"冲突" in win.source.snapshot()["axes"]["J1"]["reason"])
        assert win.source.arrived==prior
        wait(lambda:win.overlay() is None and win.source.snapshot()["status"]=="stale")
        send(1800)
        assert win.overlay()
        send(0)
        assert win.observation.segment==2
        monitor.connect_btn.click()
        wait(lambda:monitor.reader is None)
        assert win.overlay() is None
        monitor.save_btn.click()
        log = monitor.last_log
        assert log and log.exists()
        connect()
        send(210)
        assert win.overlay() is None
        monitor.board.share.click()
        monitor.board.assembly.setText("V2 测试原点")
        monitor.board.apply_profile(profile)
        send(260)
        assert win.overlay() and win.shared
        monitor.board.clear_profile()
        assert win.overlay() is None
        win.clear_btn.click()
        assert monitor.opened and session.board_feed is monitor.reader.feed
        monitor.connect_btn.click()
        wait(lambda:monitor.reader is None)
        report["monitor"] = ["fragmented RX","per-axis I2C, saturation, angle, limit rejection",
                            "duplicate conflict does not renew age","recovery","board reset",
                            "reconnect clears calibration","follow and clear F5 calibration"]

        with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(log),"")):
            win.history.click()
        wait(lambda:len(win.sections)==2)
        def load(dlg):
            dlg.identifier.setText("V2 测试原点")
            with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(profile),"")):
                dlg.load()
            dlg.apply()
        modal(win.calibrate_btn,CalibrationDialog,load)
        win.slider.setValue(50)
        assert win.overlay()[1]=="历史 软件回环"
        assert win.sample["delta_deg"]==report["cross_zero_delta_deg"]
        win.slider.setValue(300)
        assert "冲突" in win.sample["reasons"]["J1"]
        win.slider.setValue(525)
        assert win.status.text()=="断流" and win.overlay() is None
        win.play.click()
        wait(lambda:not win.elapsed.isValid())
        assert win.overlay() and win.observation.board_ms==1800
        report["historical_samples"] = [len(s.times) for s in win.sections]
        assert all(np.array_equal(a,b) for a,b in zip(before,(session.clock,d.qpos,d.qvel,d.ctrl)))
        report["state_unchanged"] = ["session.clock","qpos","qvel","ctrl"]
        # Real MuJoCo motion. The simulation reference must follow qpos, not target or initial pose.
        session.set_target("J1",radians(47))
        session.start()
        session.advance(112)
        session.pause()
        win._display()
        actual = session.joints()["J1"]["value"]
        assert abs(degrees(actual)-30)>0.05
        assert isclose(win.sample["delta_deg"]["J1"],30-degrees(actual),abs_tol=1e-8)
        report["moving_sim"] = dict(time=session.clock,J1_deg=degrees(actual),difference=win.sample["delta_deg"]["J1"])
        win.segments.setCurrentIndex(1)
        assert not win.axes and not win.overlay()
        report["small_window_dip"] = [win.width(),win.height()]
        report["device_pixel_ratio"] = win.devicePixelRatioF()
        assert win.slider.isVisible() and win.view.height()>=175 and win.width()<=655

        # Test the exact receive-only Reader using a software handle, never a real device.
        ports = []
        def fake_port(port,*args,**kwargs):
            assert port=="DUMMY-RX" and kwargs["do_not_open"]
            ports.append(RxOnly())
            return ports[-1]
        with patch.object(serial,"serial_for_url",side_effect=fake_port):
            win.listen("DUMMY-RX",115200)
            wait(lambda:len(ports)==1 and win.source.snapshot()["status"]=="fresh")
            assert win.reader.pending is None and not win.axes
            try:
                load_profile(profile,win.comparison.calibration,win.source,"V2 测试原点")
            except ValueError:
                pass
            else:
                raise AssertionError("软件标定不应传到设备来源")
            ports[-1].fail.set()
            wait(lambda:ports[-1].closed.is_set())
            assert win.overlay() is None
            win.listen("DUMMY-RX",115200)
            wait(lambda:len(ports)==2 and win.source.connected)
            win.clear_btn.click()
            assert all(p.closed.is_set() and p.writes==0 for p in ports)
        report["device_branch"] = dict(injected_fake_handles=len(ports),writes=sum(p.writes for p in ports))
        win.demo_btn.click()
        wait(lambda:win.overlay() is not None)
        former = win.source
        host._change(lambda p:p.data.update(timestep=.003))
        assert win.overlay() is None
        wait(lambda:win.session is host.session)
        assert not win.axes and not former.connected
        try:
            load_profile(profile,calibration_model(host.session.engine),former,"V2 测试原点")
        except ValueError:
            pass
        else:
            raise AssertionError("模型重建后不应接受旧标定")
        with Session.load(ROOT/"examples/Arm500_R2") as r2:
            assert calibration_model(r2.engine).sha256!=win.comparison.calibration.sha256
        win.load(log)
        win.close()
        assert win.loader is None and not win.timer.isActive()
        report["checks"] = ["V2 menu action","main overlay disappears on loss","fresh pose after resume",
                            "saved JSONL playback and segment isolation","model and source isolation","close during load"]
        return report
    finally:
        host.close()
        QTest.qWait(50)


def main():
    original = serial.serial_for_url
    ports = []
    def guarded(port,*args,**kwargs):
        assert port=="loop://",port
        ports.append(port)
        return original(port,*args,**kwargs)
    with TemporaryDirectory() as folder,patch.object(serial,"serial_for_url",side_effect=guarded):
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(Path(folder)/"设置")
        os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
        os.environ.setdefault("QT_SCALE_FACTOR","1.5")
        app = W.QApplication([])
        if C.__version__ == "6.12.1" and app.platformName() == "offscreen":
            # This fixture can crash in lazy QtWidgets enum creation as the first
            # modal callback unwinds. Resolve wrappers before the nested event loop.
            from inspect import getmembers
            getmembers(W)
        font = app.font()
        font.setFamily(_film_font(app))
        app.setFont(font)
        report = test_window(Path(folder))
        report["pyserial_opens"] = ports
        (ROOT/"evidence/v2-encoder-live.json").write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n","utf8")
        print(json.dumps(report,ensure_ascii=True))


if __name__=="__main__":
    main()
