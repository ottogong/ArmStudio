"""Hand-calculated clocks, then actual pySerial loop:// RX against an independently executed MuJoCo run."""
import base64
import csv
import json
from math import degrees, radians, sqrt
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

import numpy as np
from PySide6 import QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.encoder_compare import compare
from studio.encoder_pose import AxisCalibration,Capture,COUNTS,PoseModel,read_capture,save_profile
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_runs import Segment,read_segments


def rejected(fn,word):
    try:
        fn()
    except ValueError as exc:
        assert word in str(exc),str(exc)
        return
    raise AssertionError(word)


def analytic():
    # One count = 360/16384 deg. Falling raw across zero in the configured negative direction.
    count_deg=360/COUNTS
    times=np.array([1.,1.05,1.10,1.15,1.2,1.4,1.45,1.50,1.55])
    cal=AxisCalibration(1,10.,-1)
    b=Segment(clock="board_millis",source="software_loopback",port="loop://")
    s=Segment()
    for i,t in enumerate(times):
        raw=(1-i*128)%COUNTS
        b.samples.append(dict(time=float(t),encoders={"J1_mt6701":dict(raw=raw,value=radians(raw*count_deg),
                            i2c_status=4 if i==2 else 0,saturated=(i==3))}))
    for i in range(12):
        # Board t=1 maps to sim=5. Each independent 0.05 board s maps to 0.10 sim s.
        s.samples.append(dict(time=5+i*.1,joints={"J":dict(kind="hinge",value=radians(8+i*128*count_deg))},encoders={}))
    c=Capture(b)
    pair=[(1.,5.),(1.5,6.)]
    r=compare(c,s,"J1","J",cal,(-90,90),pair)
    # First five chronological samples represent their index i; the missing three samples
    # after 1.2 s introduce a deliberate 3*128-count residual in the later measurements.
    expected=[2,2,2,*([2-3*128*count_deg]*3)]
    np.testing.assert_allclose([o.error_deg for o in r.rows if o.error_deg is not None],expected,atol=1e-12)
    assert r.valid==6 and r.outside==1 and r.board_gaps==1 and r.scale==2
    assert abs(r.rms_deg-sqrt(sum(e*e for e in expected)/len(expected)))<1e-12
    assert any("饱和" in o.reason for o in r.rows) and any("I²C" in o.reason for o in r.rows)
    rejected(lambda:compare(c,s,"J1","J",None,(-90,90),pair),"标定")
    rejected(lambda:compare(c,s,"J1","J",cal,(-360,360),pair),"圈数")
    s.samples[0]["joints"]["J"].update(minimum=-radians(180),maximum=radians(180))
    rejected(lambda:compare(c,s,"J1","J",cal,(-90,90),pair),"圈数")
    s.samples[0]["joints"]["J"].pop("minimum")
    s.samples[0]["joints"]["J"].pop("maximum")
    rejected(lambda:compare(c,s,"J1","J",cal,(-90,90),[(1.1,5.)]),"无效")
    rejected(lambda:compare(c,s,"J1","J",cal,(-90,90),[(.95,5.)]),"实际")
    rejected(lambda:compare(c,s,"J1","J",cal,(-90,90),[(1.,4.)]),"段外")
    rejected(lambda:compare(c,s,"J1","J",cal,(-90,90),list(reversed(pair))),"晚于")
    # Single offset, valid interpolation, then a skipped simulator interval.
    s.samples.pop(1)
    r1=compare(c,s,"J1","J",cal,(-90,90),[(1.,5.)],.12)
    assert r1.scale==1 and any("仿真采样缺口" in x.reason for x in r1.rows)
    return dict(scale=r.scale,valid=r.valid,expected_errors_deg=expected,rms_deg=r.rms_deg,board_gaps=r.board_gaps)


def wait(fn):
    end=monotonic()+15
    while monotonic()<end:
        W.QApplication.processEvents()
        if fn():
            return
        QTest.qWait(8)
    raise AssertionError("等待工作台任务超时")


def loopback(folder):
    project=Project.open(ROOT/"examples/Arm500_R2").save_as(folder/"编码器 验证")
    script=project.root/"scripts"/"clock_fixture.py"
    script.write_text("arm.set_target('J1',.66)\narm.wait(.45)\narm.set_target('J1',.45)\narm.wait(.45)\n",encoding="utf8")
    subprocess.run([sys.executable,str(ROOT/"main.py"),str(project.root),"--script","scripts/clock_fixture.py","--record"],
                   env={**os.environ,"PYTHONUTF8":"1"},capture_output=True,check=True)
    sim_path=max((project.root/"runs").glob("*.jsonl"),key=lambda p:p.stat().st_mtime_ns)
    sim=read_segments(sim_path)[0]
    t=np.array([r["time"] for r in sim.samples])
    q=np.array([degrees(r["joints"]["J1"]["value"]) for r in sim.samples])
    # The synthetic encoder uses its own timestamps and -1 direction. Add a known +1.25° error.
    cal=AxisCalibration(3,32.,-1)
    board_ms=np.arange(21500,22351,50)
    sim_zero,sim_end=t[1],t[-2]
    mapped=sim_zero+(board_ms-board_ms[0])/(board_ms[-1]-board_ms[0])*(sim_end-sim_zero)
    expected=np.interp(mapped,t,q)
    def line(ms,raw,idx):
        item=dict(ok=idx!=5,raw=raw,deg=round(raw*360/COUNTS,4),i2c_status=0 if idx!=5 else 4)
        if idx==7:
            item["saturated"]=True
        return (json.dumps(dict(source="r2_mt6701",ms=int(ms),J1=item,J2=item))+"\r\n").encode()
    raw=[round(cal.raw+(v+1.25-cal.joint_deg)*COUNTS/(360*cal.direction))%COUNTS for v in expected]
    frames=[line(b,r,i) for i,(b,r) in enumerate(zip(board_ms,raw))]+[line(0,3,0)]
    wire=b"".join(frames)
    host=MainWindow(project)
    host.physics_timer.stop()
    host.display_timer.stop()
    board_ui=host.show_tool("arduino")
    monitor=board_ui.show_monitor()
    monitor.port.setCurrentIndex(monitor.port.findData("loop://"))
    monitor.baud.setCurrentText("115200")
    monitor.connect_btn.click()
    wait(lambda:monitor.reader is not None and monitor.reader.isRunning())
    received=bytearray()
    monitor.reader.packet.connect(lambda direction,d:received.extend(d) if direction=="rx" else None)
    for at in range(0,len(wire),270):
        monitor.reader.pending.put_nowait(wire[at:at+270])
        wait(lambda:len(received)>=min(at+270,len(wire)))
    monitor.connect_btn.click()
    wait(lambda:monitor.reader is None)
    monitor.save_btn.click()
    board_path=monitor.last_log
    assert received==wire
    sections=read_capture(board_path)
    assert len(sections)==2 and sections[0].source=="software_loopback"
    # A device error between two frames also starts a new segment and discards a partial RX line.
    boundary_log=folder/"串口边界.jsonl"
    def rx(data):
        return dict(event="rx",base64=base64.b64encode(data).decode("ascii"))
    events=[dict(event="open",port="loop://"),rx(frames[0]+b'{"ms"'),dict(event="error"),
            rx(frames[1]),dict(event="closed"),dict(event="open",port="loop://"),rx(frames[2])]
    boundary_log.write_text("".join(json.dumps(e)+"\n" for e in events),encoding="utf8")
    assert [len(section.rows) for section in read_capture(boundary_log)]==[1,1,1]
    profile=folder/"标定.json"
    model=PoseModel(project)
    save_profile(profile,model,sections[0],"仅软件台架",{"J1":cal})
    model.close()
    lab=host.show_tool("runs")
    lab.findChild(G.QAction,"runEncoderCompare").trigger()
    ui=lab.encoder_comparison
    ui.load_file("board",board_path)
    ui.load_file("sim",sim_path)
    wait(lambda:not ui.jobs)
    ui.fields["board"][1].setCurrentIndex(1)
    ui.fields["sim"][1].setCurrentIndex(1)
    ui.axis.setCurrentIndex(ui.axis.findData("J1"))
    ui.joint.setCurrentIndex(ui.joint.findData("J1"))
    ui.second.setChecked(True)
    for pair,(idx_board,idx_sim) in zip(ui.anchor_controls,((1,2),(len(board_ms),len(t)-1))):
        pair[0][0].setValue(idx_board)
        pair[1][0].setValue(idx_sim)
    ui.go.click()
    assert ui.result is None and "未标定" in ui.status.text()
    ui.set_profile(profile)
    ui.assembly.setText("不同装配")
    ui.go.click()
    assert ui.result is None and "标定" in ui.status.text()
    ui.assembly.setText("仅软件台架")
    ui.go.click()
    assert ui.result and ui.result.valid==len(board_ms)-2,ui.status.text()
    err=[r.error_deg for r in ui.result.rows if r.error_deg is not None]
    assert max(abs(e-1.25) for e in err) <= 180/COUNTS+1e-9
    assert max(raw)-min(raw)>16000
    output=folder/"校时.csv"
    with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(output),"")):
        ui.save.click()
    with output.open(encoding="utf-8-sig") as f:
        csv_rows=list(csv.DictReader(f))
    assert len(csv_rows)==len(board_ms) and all(r["source"]=="software_loopback" for r in csv_rows)
    assert csv_rows[5]["error_deg"]=="" and "饱和" in csv_rows[7]["reason"]
    ui.display()
    W.QApplication.processEvents()
    assert ui.grab().save(str(ROOT/"evidence/encoder-compare-window.png"))
    result=dict(port=sections[0].port,physical_board=False,detected_board_segments=2,
                board_anchor_ms=[int(board_ms[0]),int(board_ms[-1])],sim_anchor_s=[sim_zero,sim_end],
                scale=ui.result.scale,samples=ui.result.valid,invalid=len(board_ms)-ui.result.valid,
                injected_error_deg=1.25,rms_error_deg=ui.result.rms_deg,max_residual_from_fixture_deg=max(abs(e-1.25) for e in err),
                csv_rows=len(csv_rows),unmatched_calibration_rejected=True,wrap_raw_range=[min(raw),max(raw)])
    ui.fields["board"][1].setCurrentIndex(2)
    assert not ui.result and not ui.save.isEnabled()
    if "--write-example" in sys.argv:
        dest=ROOT/"assets/telemetry/clock-alignment"
        dest.mkdir(exist_ok=True,parents=True)
        shutil.copyfile(board_path,dest/"r2-loopback.jsonl")
        shutil.copyfile(profile,dest/"calibration.json")
        with (dest/"r2-joints.jsonl").open("w",encoding="utf8") as out:
            for row in sim.samples:
                out.write(json.dumps(dict(event="sample",t=row["time"],joints={"J1":row["joints"]["J1"]}),
                                     allow_nan=False)+"\n")
    ui.load_example()
    wait(lambda:not ui.jobs)
    ui.go.click()
    assert ui.result and ui.result.valid==16,ui.status.text()
    monitor.close()
    host.close()
    return result


if __name__=="__main__":
    app=W.QApplication([])
    if os.environ.get("QT_QPA_PLATFORM")=="offscreen" and Path("C:/Windows/Fonts/msyh.ttc").is_file():
        G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")
        app.setFont(G.QFont("Microsoft YaHei",9))
    with TemporaryDirectory() as tmp:
        result=dict(analytic=analytic(),real_loopback=loopback(Path(tmp)))
    (ROOT/"evidence/encoder-compare.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(result)
