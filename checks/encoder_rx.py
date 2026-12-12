"""Read-only dual encoder workflow. No OS serial ports: inject a handle or use pySerial loop://."""
import base64
import json
from math import degrees, isclose
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from encoder_live import (CalibrationDialog, MainWindow, PortChoice, Project, QTest, ROOT, W,
                          _film_font, modal, serial, wait, wire)
from studio.encoder_live import DEMO_AXES
from studio.encoder_pose import read_capture, save_profile
from studio.board_feedback import BoardFeed
from studio.encoder_recording import RxLog


class FakePort:
    """Never opens an OS handle. The threaded application reader still runs."""
    def __init__(self,name):
        self.name = name
        self.writes = 0
        self.incoming = Queue()
        self.closed = Event()
        self.in_waiting = 32768

    def open(self):
        assert self.dtr is self.rts is False
        if self.name=="TEST-BUSY":
            raise OSError("测试端口已占用")

    def read(self,size):
        try:
            chunk = self.incoming.get(timeout=.01)
        except Empty:
            return b""
        if chunk is None:
            raise OSError("测试端口已拔出")
        assert len(chunk)<=size
        return chunk

    def write(self,data):
        self.writes += 1
        raise AssertionError("只读句柄不应发送任何字节")

    def close(self):
        self.closed.set()


def record(win,path):
    with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(path),"")):
        win.record.click()


def packets(path):
    events = [json.loads(line) for line in path.read_text("utf8").splitlines()]
    assert events[0]["event"]=="open" and events[0]["receive_only"] and events[-1]["event"]=="closed"
    assert not any(e["event"]=="tx" for e in events)
    return events


def device_branch(win,folder,opened):
    device = SimpleNamespace(device="TEST-BUSY",description="测试夹具")
    def choose(dlg):
        assert dlg.port.currentData()=="TEST-BUSY"
        dlg.baud.setCurrentText("38400")
        dlg.confirm.click()
    with patch("studio.encoder_live_widgets.comports",return_value=[device]):
        modal(win.port,PortChoice,choose)
    wait(lambda:not win.reader.isRunning() and "已占用" in win.clock.text())
    assert opened[0].closed.is_set() and not win.overlay() and not win.record.isEnabled()

    device.device = "TEST-RX"
    def refresh(dlg):
        assert not dlg.confirm.isEnabled() and not dlg.port.count()
        with patch("studio.encoder_live_widgets.comports",return_value=[device]):
            dlg.refresh_btn.click()
        assert not dlg.confirm.isEnabled() and dlg.port.currentIndex()==-1
        dlg.port.setCurrentIndex(0)
        assert dlg.baud.currentText()=="38400"
        dlg.confirm.click()
    with patch("studio.encoder_live_widgets.comports",return_value=[]):
        modal(win.port,PortChoice,refresh)
    wait(lambda:win.source.connected and win.record.isEnabled())
    port = opened[-1]
    assert port.name=="TEST-RX" and win.reader.pending is None
    noise = b"wrong baud\n\xff\n"*80+b"x"*16385+b"\nunfinished"
    port.incoming.put(noise)
    wait(lambda:"波特率" in win.quality.text())
    prior = win.source.quality()
    assert prior==(len(noise),0,161,0)
    path = folder/"测试只收.jsonl"
    keep = folder/"不可覆盖.jsonl"
    keep.write_bytes(b"protected")
    record(win,keep)
    assert not win.recording and keep.read_bytes()==b"protected"
    record(win,path)
    assert win.recording
    expected = bytearray()

    def send(ms,**change):
        data = json.loads(wire(ms))
        data.update(change)
        chunk = (json.dumps(data)+"\n").encode()
        expected.extend(chunk)
        port.incoming.put(chunk[:25])
        port.incoming.put(chunk[25:])
        wait(lambda:win.observation.board_ms==ms and win.observation.status in ("fresh","partial"))
    port.incoming.put(b" prior partial line\n")
    send(50)
    cfg = folder/"对照.json"
    ident = "测试装配"
    calibration = win.comparison.calibration
    save_profile(cfg,calibration,win.source,ident,DEMO_AXES)
    damaged = folder/"歧义.json"
    damaged.write_text(cfg.read_text("utf8").replace('"direction": 1','"direction": -1, "direction": 1'),"utf8")
    def apply(dlg):
        assert not hasattr(dlg,"demo")
        dlg.identifier.setText(ident)
        with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(damaged),"")):
            dlg.safe(dlg.load)
        assert "重复" in dlg.status.text() and not dlg.fields["J1"][0].isChecked()
        with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(cfg),"")):
            dlg.load()
        dlg.apply()
    modal(win.calibrate_btn,CalibrationDialog,apply)
    send(100)
    assert win.overlay()
    send(150,J2=None)
    assert not win.overlay() and set(win.sample["angles"])=={"J1"}
    assert "缺少" in win.sample["reasons"]["J2"]
    send(200,J1=None)
    assert not win.overlay() and set(win.sample["angles"])=={"J2"}
    axis = json.loads(wire(250))["J2"]
    send(250,J2=dict(axis,ms=200))
    assert not win.overlay() and "时刻" in win.sample["reasons"]["J2"]
    send(300,J2=dict(axis,saturated="true"))
    assert not win.overlay() and "布尔值" in win.sample["reasons"]["J2"]
    ambiguous = (wire(350).replace('"raw": 8000','"raw": 7, "raw": 8000')+"\n").encode()
    expected.extend(ambiguous)
    port.incoming.put(ambiguous)
    # The pre-existing partial line and the duplicate-key line both count as invalid.
    wait(lambda:win.source.quality()[2]==prior[2]+2 and win.observation.status=="stale")
    assert win.observation.board_ms==300
    send(600)
    assert win.overlay()
    def reset(dlg):
        send(0)
        dlg.safe(dlg.apply)
        assert "已变更" in dlg.status.text()
        dlg.reject()
    modal(win.calibrate_btn,CalibrationDialog,reset)
    assert win.observation.segment==2
    port.incoming.put(None)
    wait(lambda:port.closed.is_set() and win.recording is None and "已拔出" in win.clock.text())
    assert win.overlay() is None
    events = packets(path)
    assert events[0]["baud"]==38400
    assert any(e["event"]=="error" and "已拔出" in e["message"] for e in events)
    actual = b"".join(base64.b64decode(e["base64"]) for e in events if e["event"]=="rx")
    assert actual==expected
    sections = read_capture(path)
    assert [len(s.rows) for s in sections]==[7,1]
    assert .35 not in sections[0].times
    prior_link = win.source.connection_id
    def reopen(dlg):
        assert dlg.port.currentData()=="TEST-RX" and dlg.baud.currentText()=="38400"
        dlg.confirm.click()
    with patch("studio.encoder_live_widgets.comports",return_value=[device]):
        modal(win.port,PortChoice,reopen)
    wait(lambda:win.source.connected)
    assert prior_link!=win.source.connection_id and not win.axes
    opened[-1].incoming.put((wire(1000)+"\n").encode())
    wait(lambda:win.observation.board_ms==1000)
    assert not win.overlay()
    win.clear_btn.click()
    assert all(p.closed.is_set() and not p.writes for p in opened)
    return dict(software_handles=len(opened),writes=0,port_lock_and_unplug_recovered=True,
                malformed_before_valid=prior[2],incomplete_first_line_skipped=True,
                exact_recorded_rx_bytes=len(actual),exclusive_create=True,reconnect_calibration_cleared=True,
                rejected=["duplicate raw","ambiguous direction","wrong axis time","mistyped saturation",
                          "missing J1 or J2","calibration across board clock reset"])


def demo(win,folder):
    path = folder/"回环原始接收.jsonl"
    win.demo_btn.click()
    wait(lambda:win.overlay() and win.record.isEnabled())
    record(win,path)
    wait(lambda:win.recording and win.recording.received>1300)
    win.gap.click()
    wait(lambda:win.status.text()=="断流")
    QTest.qWait(230)
    assert win.overlay() is None
    win.gap.click()
    wait(lambda:win.overlay() and win.recording.received>3000)
    win.record.click()
    events = packets(path)
    assert events[0]["source"]=="software_loopback" and events[0]["port"]=="loop://"
    observed = [e for e in events if e["event"]=="encoder_observation"]
    assert any(e["status"]=="stale" and not e["delta_deg"] for e in observed)
    assert observed[-1]["status"]=="fresh"
    with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(path),"")) as picker:
        win.history.click()
        assert picker.call_args.args[2]==str(path)
    wait(lambda:win.sections and win.observation.board_ms is not None)
    assert not win.axes and not win.overlay() and not win.rx_row.isVisible()
    modal(win.calibrate_btn,CalibrationDialog,lambda dlg:(dlg.demo.click(),dlg.apply()))
    assert win.overlay()[1]=="历史 软件回环"
    start = round(win.source.times[0]*1000)
    gap = next(a for a,b in zip(win.source.times,win.source.times[1:]) if b-a>.2)
    win.slider.setValue(round(gap*1000)+180-start)
    assert not win.overlay() and win.observation.status=="stale"
    end = observed[-1]
    win.slider.setValue(end["board_ms"]-start)
    assert win.overlay()[1]=="历史 软件回环"
    for n,value in end["observed_deg"].items():
        assert isclose(degrees(win.sample["angles"][n]),value,abs_tol=1e-9)
    assert win.width()<=655 and win.view.height()>=175
    QTest.qWait(40)
    assert win.grab().save(str(ROOT/"evidence/v2-encoder-rx.png"))
    shutil.copyfile(path,ROOT/"evidence/v2-encoder-demo.jsonl")
    return dict(source=events[0]["source"],port=events[0]["port"],rx_frames=len(win.source.rows),
                host_observations=len(observed),gap_visible=True,verified_ms=end["board_ms"],
                verified_angles_deg=end["observed_deg"],screen_scale=win.devicePixelRatioF(),
                replay_size=[win.width(),win.height()])


def overflow(folder):
    feed = BoardFeed("TEST-QUEUE")
    feed.open()
    log = RxLog(folder/"积压.jsonl",feed,"test",115200)
    for i in range(514):
        feed.receive(b"\n",log.origin)
    try:
        log.close()
    except ValueError as exc:
        assert "缓冲已满" in str(exc)
    else:
        raise AssertionError("不应静默丢失数据")
    assert packets(log.path)[-2]["event"]=="error" and feed.recorder is None


if __name__=="__main__":
    original = serial.serial_for_url
    opened = []
    def guard(port,*args,**kw):
        if port=="loop://":
            return original(port,*args,**kw)
        assert port in ("TEST-BUSY","TEST-RX") and kw["do_not_open"]
        opened.append(FakePort(port))
        return opened[-1]
    with TemporaryDirectory() as tmp,patch.object(serial,"serial_for_url",side_effect=guard):
        folder = Path(tmp)
        os.environ.update(ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"),QT_QPA_PLATFORM="offscreen",QT_SCALE_FACTOR="1.5")
        app = W.QApplication([])
        font = app.font()
        font.setFamily(_film_font(app))
        app.setFont(font)
        host = MainWindow(Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"临时双轴"))
        host.show()
        try:
            win = host.show_tool("encoder_live")
            win.resize(620,465)
            report = {"hardware":False,"injected":device_branch(win,folder,opened),"demonstration":demo(win,folder)}
            overflow(folder)
            report["overflow_recorded"] = True
            assert host.session.clock==0 and host.session.command_timestamp is None
        finally:
            host.close()
            QTest.qWait(40)
        (ROOT/"evidence/v2-encoder-rx.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n","utf8")
        print(json.dumps(report))
