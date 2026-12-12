"""A real script process observes one explicitly shared pySerial loop:// connection through F5."""
import json
from math import isclose, radians
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from PySide6 import QtWidgets as W
from PySide6.QtTest import QTest
import serial

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.board_feedback import BoardFeed
from studio.ui import MainWindow


STAGES = ("unbound","waiting","unselected","bad_profile","calibrated","reset","stale","disconnected","reconnect","unshared")
SCRIPT = """from pathlib import Path
import json, os
result = {"pid":os.getpid(), "virtual":arm.sensors()}
for key in %r:
    input(key)
    result[key] = arm.board_encoders(record=True)
    if key == "calibrated":
        result["duplicate"] = arm.board_encoders(record=True)
        result["unlogged"] = arm.board_encoders()
Path(arm.project_dir(), "feedback.json").write_text(json.dumps(result),encoding="utf8")
""" % (STAGES,)


def wait(fn):
    start = monotonic()
    while not fn():
        W.QApplication.processEvents()
        QTest.qWait(3)
        if monotonic()-start > 15:
            raise RuntimeError("等待实际 F5 脚本或串口回环超时")


def verify(folder):
    project = Project.open(ROOT/"examples/Arm500_R2").save_as(folder/"实测 R2")
    rel = "scripts/回环读取.py"
    (project.root/rel).write_text(SCRIPT,encoding="utf8")
    project.data["scripts"].append(rel)
    project.save()
    owner = MainWindow(project)
    owner.display_timer.stop()
    owner.script_clock.setChecked(True)
    monitor = owner.show_tool("arduino").show_monitor()
    panel = monitor.board
    monitor.port.setCurrentIndex(monitor.port.findData("loop://"))
    monitor.baud.setCurrentText("115200")
    owner._populate_scripts(rel)
    editor = owner.show_tool("editor")
    editor.open_path(project.root/rel)
    editor.actions["run"].trigger()
    def stage(label):
        wait(lambda: owner.runner.input_request and owner.runner.input_request[1]==label)
    def reply():
        assert owner.runner.send_input(owner.runner.input_request[0],"ok")
    def connect():
        monitor.connect_btn.click()
        wait(lambda:monitor.opened and panel.share.isEnabled())
    def send(ms,j1=3,bad=False,split=False):
        def value(raw,status):
            return dict(ok=status==0,raw=raw,deg=round(raw*360/16384,4),i2c_status=status)
        wire=json.dumps(dict(source="r2_mt6701",ms=ms,J1=value(j1,0),J2=value(400,2 if bad else 0)))
        if split:
            monitor.endings.setCurrentText("无换行")
            monitor.send_text.setText(wire[:20])
            monitor.send_btn.click()
            QTest.qWait(50)
            assert panel.feed.snapshot()["board_ms"]!=ms
            wire=wire[20:]
        monitor.endings.setCurrentText("LF")
        monitor.send_text.setText(wire)
        monitor.send_btn.click()
        wait(lambda:panel.feed.snapshot()["board_ms"]==ms)
    source_profile=ROOT/"assets/telemetry/clock-alignment/calibration.json"
    try:
        stage("unbound")
        connect()
        reply()
        stage("waiting")
        panel.share.click()
        reply()
        stage("unselected")
        send(200,split=True)
        reply()
        stage("bad_profile")
        panel.assembly.setText("错误装配")
        with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(source_profile),"")):
            panel.profile.click()
        send(250)
        reply()
        stage("calibrated")
        panel.assembly.setText("仅软件台架")
        with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(source_profile),"")):
            panel.profile.click()
        send(300,16383,True)
        reply()
        stage("reset")
        send(0)
        reply()
        stage("stale")
        # Even a repeated complete packet with a frozen device timestamp cannot renew its age.
        for _ in range(4):
            send(0)
            QTest.qWait(48)
        reply()
        stage("disconnected")
        monitor.connect_btn.click()
        wait(lambda:monitor.reader is None)
        reply()
        stage("reconnect")
        connect()
        assert not panel.share.isChecked()
        panel.share.click()
        send(1250)
        reply()
        stage("unshared")
        panel.share.click()
        reply()
        wait(lambda:not owner.runner.active)
        assert owner.runner.last_result=="脚本完成",owner.runner.last_failure
        result=json.loads((project.root/"feedback.json").read_text("utf8"))
        rows=[json.loads(line) for line in owner.runner.last_record.read_text("utf8").splitlines()]
        observed=[r for r in rows if r.get("event")=="board_encoders"]
        assert result["pid"]!=os.getpid() and "J1_MT6701" in result["virtual"]
        states=[result[n]["status"] for n in STAGES]
        assert states==["unbound","waiting","fresh","fresh","partial","fresh","stale","disconnected","fresh","unbound"],states
        first=result["unselected"]
        assert first["source"]=="software_loopback" and first["port"]=="loop://"
        assert first["calibration"]=="unselected" and first["axes"]["J1"]["raw"]==3
        assert first["axes"]["J1"]["valid"] and first["axes"]["J1"]["joint_rad"] is None
        assert result["bad_profile"]["calibration"]=="rejected" and not result["bad_profile"]["axes"]["J1"]["joint_valid"]
        good=result["calibrated"]
        assert good["angle_unit"]=="rad" and good["raw_unit"]=="count"
        assert good["calibration_info"]["axes"]["J1"]==dict(raw_ref=3,joint_ref_deg=32.,direction=-1)
        assert good["axes"]["J1"]["valid"] and not good["axes"]["J2"]["valid"]
        assert good["axes"]["J2"]["i2c_status"]==2 and good["axes"]["J2"]["shaft_rad"] is None
        assert isclose(good["axes"]["J1"]["joint_rad"],radians(32+4*360/16384),abs_tol=1e-12)
        for k in ("duplicate","unlogged"):
            assert (result[k]["seq"],result[k]["arrived_monotonic_s"])==(good["seq"],good["arrived_monotonic_s"])
            assert result[k]["age_s"]>=good["age_s"]
        assert result["reset"]["segment"]==2 and result["reset"]["previous_segment_end_ms"]==300
        assert result["stale"]["seq"]==result["reset"]["seq"] and result["stale"]["age_s"]>.15
        assert not result["stale"]["axes"]["J1"]["valid"] and result["stale"]["axes"]["J1"]["joint_rad"] is None
        assert not result["disconnected"]["connected"] and result["disconnected"]["axes"]["J1"]["raw"] is None
        assert result["reconnect"]["connection_id"]!=good["connection_id"] and result["reconnect"]["calibration"]=="unselected"
        assert len(observed)==len(STAGES) and all(r["t"]==0 for r in observed)
        assert [r["observation"]["status"] for r in observed]==states
        # Switch to another live session with this same port still open. Its calibration never transfers.
        panel.share.click()
        panel.assembly.setText("仅软件台架")
        panel.apply_profile(source_profile)
        assert owner.session.board_encoders()["calibration"]=="selected"
        original=owner.session
        def change_model(candidate):
            candidate.data["timestep"] *= 1.5
        owner._change(change_model)
        assert owner.session is not original and owner.session.board_encoders()["status"]=="unbound"
        panel.refresh()
        assert not panel.share.isChecked() and original.board_encoders()["status"]=="unbound"
        panel.share.click()
        assert owner.session.board_encoders()["calibration"]=="unselected"
        panel.apply_profile(source_profile)
        wrong=owner.session.board_encoders()
        assert wrong["calibration"]=="rejected" and "模型" in wrong["calibration_reason"]
        monitor.connect_btn.click()
        wait(lambda:monitor.reader is None)
        # The same published example in a direct headless process must report the missing source.
        direct=subprocess.run([sys.executable,str(ROOT/"main.py"),str(project.root),"--script","scripts/07_board_feedback.py"],
                               capture_output=True,encoding="utf8",env={**os.environ,"PYTHONUTF8":"1"},check=True)
        assert "unbound" in direct.stdout and "未共享" in direct.stdout,direct.stdout
        return dict(physical_device=False,transport="pySerial loop://",processes="Qt F5 and isolated Python worker",
                    request_count=len(STAGES)+2,recorded_events=len(observed),states=states,command_clock_time_s=0,
                    calibrated_j1_rad=good["axes"]["J1"]["joint_rad"],calibrated_j1_raw=good["axes"]["J1"]["raw"],
                    j2_i2c_error=good["axes"]["J2"]["i2c_status"],stale_age_s=result["stale"]["age_s"],
                    clock_rewind_ms=[300,0],new_connection_detected=True,model_change_rejected=True,
                    headless=direct.stdout.strip())
    finally:
        owner.runner.stop()
        monitor.close()
        owner.close()


if __name__ == "__main__":
    app=W.QApplication([])
    # Decoder-only exercise of per-axis conflicting duplicates and resynchronization after a long line.
    decoder=BoardFeed("COM-candidate")
    decoder.open()
    assert decoder.source=="serial_device"  # Constructing the decoder performs no operating-system I/O.
    def bytes_for(j1):
        def sample(raw):
            return dict(ok=True,raw=raw,deg=round(raw*360/16384,4),i2c_status=0)
        return (json.dumps(dict(source="r2_mt6701",ms=25,J1=sample(j1),J2=sample(2)))+"\n").encode()
    decoder.receive(b"x"*20000+b"\n"+bytes_for(1),monotonic())
    first=decoder.snapshot()
    decoder.receive(bytes_for(5),monotonic())
    changed=decoder.snapshot()
    assert changed["arrived_monotonic_s"]==first["arrived_monotonic_s"] and changed["seq"]==1
    assert "冲突" in changed["axes"]["J1"]["reason"] and changed["axes"]["J2"]["valid"]
    with TemporaryDirectory() as folder, patch.object(serial,"serial_for_url",wraps=serial.serial_for_url) as opened:
        report=verify(Path(folder))
        ports=[c.args[0] for c in opened.call_args_list]
        assert ports==["loop://","loop://"],ports
        report["opened_ports"]=ports
    (ROOT/"evidence/board-feedback.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(report,ensure_ascii=False))
