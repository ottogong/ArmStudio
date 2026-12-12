"""Replay real desktop runs into the analysis tool, including legacy and encoder-only JSONL."""
import csv
import json
from math import degrees, isclose, sqrt
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from PySide6 import QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from plot_pixels import configure_font
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_runs import analyze,read_segments


def loopback_capture(win,lab,folder):
    # Generate protocol fixtures and pass them over pySerial's software loop; never select a COM port.
    firmware=win.show_tool("arduino")
    monitor=firmware.show_monitor()
    monitor.port.setCurrentIndex(monitor.port.findData("loop://"))
    monitor.baud.setCurrentIndex(monitor.baud.findData(115200))
    monitor.connect_btn.click()
    wait(lambda:monitor.opened,"软件回环未连接")
    received=bytearray()
    monitor.reader.packet.connect(lambda direction,data:received.extend(data) if direction=="rx" else None)
    def payload(ms,c1,c2):
        def reading(count):
            return dict(ok=count is not None,raw=count,deg=round(count*360/16384,4) if count is not None else None,
                        i2c_status=0 if count is not None else -1)
        return (json.dumps(dict(source="r2_mt6701",ms=ms,J1=reading(c1),J2=reading(c2)))+"\r\n").encode()
    rows=[payload(ms,2000+i*150,None if i==3 else 1000+i*100) for i,ms in enumerate(range(50,550,50))]
    rows.extend([payload(10,2500,900),payload(60,2450,950)])
    wire=b"".join(rows)
    chunks=[wire[:10],wire[10:31],wire[31:140],wire[140:600],wire[600:]]
    total=0
    for data in chunks:
        total+=len(data)
        monitor.reader.pending.put_nowait(data)
        wait(lambda:len(received)>=total,"回环分片未收齐")
    monitor.connect_btn.click()
    wait(lambda:monitor.reader is None,"回环未断开")
    monitor.save_btn.click()
    assert bytes(received)==wire
    saved=monitor.last_log
    shutil.copyfile(saved,ROOT/"evidence/workbench-r2-loopback.jsonl")
    monitor.close()
    firmware.close()
    lab.refresh()
    wait(lambda:lab.loader is None,"未加载串口记录")
    assert lab.path==saved and len(lab.segments)==2
    lab.segment.setCurrentIndex(0)
    lab.joint.setCurrentText("J2")
    a=lab.analysis
    assert a and a.segment.clock=="board_millis" and a.segment.source=="software_loopback"
    assert a.rms is None and a.peak is None and all(p["target"] is None and p["feedback"] is None for p in a.points)
    assert a.points[3]["encoder"] is None and a.points[3]["i2c_status"]==-1
    assert isclose(a.points[0]["encoder"],round(1000*360/16384,4))
    assert len(a.points)==10 and isclose(a.points[-1]["t"],.5)
    assert "软件回环" in lab.metrics.text() and "I²C" in lab.events.toPlainText()
    lab.show()
    lab.raise_()
    QTest.qWait(120)
    assert lab.grab().save(str(ROOT/"evidence/workbench-r2-loopback.png"))
    dest=folder/"board.csv"
    with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(dest),"")):
        lab.export.click()
    with dest.open(encoding="utf-8-sig") as f:
        csv_rows=list(csv.DictReader(f))
    assert all(r["clock"]=="board_millis" and r["source"]=="software_loopback" for r in csv_rows)
    assert csv_rows[0]["raw_count"]=="1000" and not csv_rows[-1]["rms_sample_error"]
    return dict(source="pySerial loop://",payload_origin="synthetic protocol fixtures",rx_chunks=len(chunks),
                received_bytes=len(received),board_clock_segments=2,valid_J2_first_segment=9,
                invalid_J2_first_segment=1,no_tracking_error=True)


def wait(check,note):
    start=monotonic()
    while not check():
        if monotonic()-start>20:
            raise AssertionError(note)
        QTest.qWait(20)


def exercise(folder):
    p=Project.open(ROOT/"examples/bench").save_as(folder/"bench")
    win=MainWindow(p)
    win.show()
    QTest.qWait(200)
    win.run_script(p.root/"scripts/03_push.py")
    wait(lambda:not win.runner.active,"动力学示例未完成")
    log=win.runner.last_record
    assert "脚本完成" in win.console.toPlainText()
    proof=ROOT/"evidence/workbench-analysis-run.jsonl"
    shutil.copyfile(log,proof)

    win.findChild(G.QAction,"action_runs").trigger()
    lab=win.workbenches["runs"]
    wait(lambda:lab.loader is None,"分析未载入")
    lab.segment.setCurrentIndex(lab.segment.count()-1)
    lab.joint.setCurrentText("shoulder")
    a=lab.analysis
    assert a and a.encoder and a.rms is not None
    raw=[json.loads(l) for l in proof.read_text(encoding="utf8").splitlines()]
    times={}
    last=None
    for row in raw:
        if last is not None and row["t"] < last-1e-8:
            times.clear()
        last=row["t"]
        if row["event"]=="sample":
            times[last]=row
    delta=[degrees(r["joints"]["shoulder"]["target"]-r["joints"]["shoulder"]["value"]) for r in times.values()]
    assert isclose(a.rms,sqrt(sum(x*x for x in delta)/len(delta)),abs_tol=1e-12)
    assert isclose(a.peak,max(abs(x) for x in delta),abs_tol=1e-12)
    assert ("cube","paddle") in a.spans
    assert lab.contact.findText("cube ↔ paddle")>=0
    lab.contact.setCurrentText("cube ↔ paddle")
    QTest.qWait(100)
    assert lab.grab().save(str(ROOT/"evidence/workbench-analysis.png"))
    csv_file=folder/"tracking.csv"
    with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(csv_file),"")):
        lab.export.click()
    with csv_file.open(encoding="utf-8-sig") as f:
        exported=list(csv.DictReader(f))
    assert any(row["record"]=="contact" and row["contact_or_event"]=="cube ↔ paddle" for row in exported)
    assert sum(row["record"]=="sample" for row in exported)==len(delta)
    assert isclose(float(exported[-1]["rms_sample_error"]),a.rms,abs_tol=1e-12)

    # Keep the legacy test independent of the version of desktop.py that last refreshed desktop-push.jsonl.
    legacy=folder/"legacy.jsonl"
    legacy_rows=[{k:v for k,v in r.items() if k!="sensors"} for r in raw]
    legacy.write_text("\n".join(json.dumps(r) for r in legacy_rows),encoding="utf8")
    lab.load(legacy)
    wait(lambda:lab.loader is None,"旧记录未载入")
    lab.segment.setCurrentIndex(lab.segment.count()-1)
    assert not lab.analysis.encoder and isclose(lab.analysis.rms,a.rms)
    # A real legacy frame index has encoder data and no target or feedback channels.
    index=folder/"frames.jsonl"
    frames=[json.loads(l) for l in (ROOT/"evidence/vision-push-index.jsonl").read_text(encoding="utf8").splitlines()]
    index.write_text("\n".join(json.dumps({k:v for k,v in f.items() if k not in ("joints","contacts","error")})
                               for f in frames),encoding="utf8")
    lab.load(index)
    wait(lambda:lab.loader is None,"旧录像索引未载入")
    assert lab.analysis.encoder and lab.analysis.rms is None
    # Verify the extended frame format directly from the physical backend.
    new_index=folder/"current_frames.jsonl"
    frame=win.session.capture("overhead")
    frame={k:v for k,v in frame.items() if k not in ("depth","bgr")}
    frame["frame"]=0
    new_index.write_text(json.dumps(frame),encoding="utf8")
    frame_analysis=analyze(read_segments(new_index)[0],"shoulder","shoulder_position")
    assert frame_analysis.rms is not None and frame_analysis.points[0]["encoder"] is not None

    reset=p.root/"scripts/reset_and_fail.py"
    reset.write_text("arm.reset()\narm.wait(.3)\narm.reset()\narm.wait(.25)\nraise RuntimeError('reset probe')\n",encoding="utf8")
    win.run_script(reset)
    wait(lambda:not win.runner.active,"重置测试未退出")
    lab.load(win.runner.last_record)
    wait(lambda:lab.loader is None,"时间段未载入")
    assert len(lab.segments)>=2
    lab.segment.setCurrentIndex(lab.segment.count()-1)
    assert "reset probe" in lab.events.toPlainText()
    reset_segments=len(lab.segments)

    empty=folder/"empty.jsonl"
    empty.write_bytes(b"")
    lab.load(empty)
    wait(lambda:lab.loader is None,"空记录未返回")
    assert lab.analysis is None and not lab.export.isEnabled()
    # Known synthetic linear-joint trace verifies metric display and signed error units.
    slide=folder/"slide.jsonl"
    slide.write_text(json.dumps(dict(t=.1,event="sample",joints=dict(x=dict(kind="slide",target=.024,value=.02)))),encoding="utf8")
    assert isclose(analyze(read_segments(slide)[0],"x").rms,4)
    serial_report=loopback_capture(win,lab,folder)
    lab.close()
    win.findChild(G.QAction,"action_runs").trigger()
    assert win.workbenches["runs"].isVisible()
    win.close()
    return dict(joint="shoulder",unit="degree",actual_sample_count=len(delta),peak_deg=a.peak,
                rms_deg=a.rms,push_contact_intervals_s=a.spans[("cube","paddle")],reset_segments=reset_segments,
                empty_file=True,legacy_log=True,encoder_only_video=True,new_video_tracking=True,
                exact_csv_summary=True,linear_units_mm=True,menu_reopened=True,r2_serial=serial_report)


if __name__=="__main__":
    app=W.QApplication([])
    configure_font(app)
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as directory:
        report=exercise(Path(directory))
    data=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/workbench-analysis.json").write_text(data+"\n",encoding="utf8")
    print(data)
