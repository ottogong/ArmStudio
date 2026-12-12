"""Verify the ordinary paired-gamepad viewer and audit published CSV against native receiver logs."""
import argparse
import csv
from hashlib import sha256
import json
from math import degrees,isclose
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest.mock import patch

from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.example_workspace import copy_template
from studio.paired_gamepad import COLUMNS,JOINTS,METRICS,SIDES
from studio import workbench_paired_gamepad as vw
from studio.ui import MainWindow


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def wait(condition,timeout=8):
    end=monotonic()+timeout
    while not condition():
        QTest.qWait(5)
        assert monotonic()<end,"等待回看窗口超时"


def csv_rows(path):
    with path.open(encoding="utf-8-sig",newline="") as stream:
        return list(csv.DictReader(stream))


def check_raw(folder,evidence):
    paired=folder/"paired.csv"
    data=csv_rows(paired)
    tables=[]
    units={}
    pids=[]
    for side,unit in (("2d","deg"),("3d","rad")):
        file=folder/(side+".jsonl")
        rows=[json.loads(line) for line in file.read_text("utf8").splitlines() if line]
        assert rows[0]["unit"]==unit and rows[-1]["event"]=="closed"
        pids.append(rows[0]["pid"])
        native={}
        for row in rows[1:-1]:
            src=row["source"]
            if src:
                native.setdefault((src["session"],src["seq"],src["mono_ns"]),row)
        units[side]=unit
        tables.append(native)
    left,right=tables
    joint_error=0.
    matched=set()
    for row in data:
        key=row["session"],int(row["frame"]),int(row["source_ns"])
        assert key not in matched
        matched.add(key)
        assert left[key]["source"]==right[key]["source"]
        source=left[key]["source"]
        assert source["enable"]==(row["enable"]=="True")
        for axis in ("LX","LY"):
            assert source["axes"].get(axis,0.)==float(row[axis])
        for side,native in zip(SIDES,tables):
            rec=native[key]
            assert row[f"{side}_phase"]==rec["phase"] and float(row[f"{side}_sim_s"])==rec["sim_s"]
            assert isclose(float(row[f"{side}_observed_age_ms"]),(rec["mono_ns"]-key[2])/1e6,abs_tol=1e-9)
            for joint in JOINTS:
                for i,metric in enumerate(METRICS):
                    value=rec["joints"][joint][i]
                    expected=degrees(value) if side=="3d" else value
                    joint_error=max(joint_error,abs(float(row[f"{side}_{joint}_{metric}_deg"])-expected))
    assert matched=={k for k in left.keys()&right.keys() if left[k]["source"]==right[k]["source"]}
    assert matched and joint_error<1e-10 and pids[0]!=pids[1]
    summary=json.loads((folder/"summary.json").read_bytes())
    assert summary["common_frames"]==len(matched)
    example=max(data,key=lambda row:abs(float(row["3d_J1_feedback_deg"])))
    key=example["session"],int(example["frame"]),int(example["source_ns"])
    evidence["raw_jsonl"]={"units":units,"matched_frames":len(matched),"joint_values_verified":len(matched)*8,
                          "max_abs_error_deg":joint_error,"paired_csv_sha256":digest(paired),
                          "same_as_packaged_csv":digest(paired)==digest(vw.DEMO),
                          "example":{"frame":key[1],"J1_2d_feedback_deg":left[key]["joints"]["J1"][1],
                                     "J1_3d_feedback_rad":right[key]["joints"]["J1"][1],
                                     "J1_3d_csv_feedback_deg":float(example["3d_J1_feedback_deg"])},
                          "sha256":{side:digest(folder/(side+".jsonl")) for side in SIDES}}


def make_fixture(path):
    first="a"*32
    second="b"*32
    rows=[]
    # Reverse file order across sessions deliberately. Source absolute clock is beyond float integer precision.
    origin=10**17
    for sid,base,items in ((second,origin+2_000_000_000,[(0,0)]),
                           (first,origin,[(9,0),(10,60_000_000),(14,760_000_000),(15,880_000_000)])):
        for i,(frame,ns) in enumerate(items):
            row=dict(session=sid,frame=frame,source_ns=base+ns,LX=.1*i,LY=-.1*i,enable=bool(i))
            for side,n in (("2d",0),("3d",1)):
                row.update({side+"_phase":"active" if i else "ready",side+"_observed_age_ms":.75+i,
                            side+"_sim_s":80*i+n+1})
                for j,joint in enumerate(JOINTS):
                    for k,metric in enumerate(METRICS):
                        row[f"{side}_{joint}_{metric}_deg"]=i*12+n*4+j*2+k
            rows.append(row)
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("w",encoding="utf-8-sig",newline="") as stream:
        out=csv.DictWriter(stream,COLUMNS)
        out.writeheader()
        out.writerows(rows)
    return first,second


def open_file(dialog,path):
    button=next(b for b in dialog.findChildren(W.QPushButton) if b.text()=="打开联调记录…")
    with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(path),"")):
        button.click()
    wait(lambda:dialog.task is None)


def assert_gap(plot):
    plot.grab()
    image=plot.background.toImage()
    scale=plot.background.devicePixelRatio()
    rect=plot.plot_rect()
    curves=[G.QColor(c).getRgb()[:3] for c in plot.colors[:2]]
    def colored(t):
        x=round(plot._x(t)*scale)
        for y in range(int(rect.top()*scale)+2,int(rect.bottom()*scale)-1):
            color=image.pixelColor(x,y).getRgb()[:3]
            if any(max(abs(a-b) for a,b in zip(color,rgb))<50 for rgb in curves):
                return True
        return False
    assert colored(.03) and colored(.82),"有数据的区间应绘制彩色曲线"
    assert not any(colored(t) for t in (.2,.4,.6)),"缺少配对帧的时间段被画成连续曲线"


def exercise(tmp,fixtures_only):
    project=copy_template(ROOT/"examples/V1_B125",tmp/"一代 我的工程")
    fixture=tmp/"有间断.csv"
    a,b=make_fixture(fixture)
    if fixtures_only:
        dest=project.root/"runs/pad-compare/pad-001/paired.csv"
        dest.parent.mkdir(parents=True)
        dest.write_bytes(fixture.read_bytes())
    host=MainWindow(project)
    host.show()
    try:
        host.findChild(G.QAction,"action_gamepad").trigger()
        pad=host.workbenches["gamepad"]
        next(x for x in pad.findChildren(W.QPushButton) if x.text()=="回看双沙盒手柄记录…").click()
        view=pad.pair_records
        wait(lambda:view.task is None and view.rows)
        result={}
        if not fixtures_only:
            assert Path(view.source.toolTip())==vw.DEMO
            summary=json.loads(vw.DEMO.with_name("summary.json").read_bytes())
            assert sum(map(len,view.groups.values()))==summary["common_frames"]
            assert summary["receivers"]["2d"]["header"]["unit"]=="deg" and summary["receivers"]["3d"]["header"]["unit"]=="rad"
            active=next((i for i,row in reversed(list(enumerate(view.rows))) if row["2d_phase"]==row["3d_phase"]=="active"),None)
            assert active is not None
            view.slider.setValue(active)
            view.resize(890,570)
            QTest.qWait(40)
            assert view.grab().save(str(ROOT/"evidence/paired-gamepad-view.png"))
            result.update(packaged_csv_sha256=digest(vw.DEMO),common_frames=summary["common_frames"],
                          sample_sessions=len(view.groups),screenshot_frame=view.rows[active]["frame"])
        open_file(view,fixture)
        assert list(view.groups)==[a,b] and view.sessions.currentText()==a
        assert view.plot.times==[0,.06,.76,.88] and [r["break_before"] for r in view.rows]==[False,False,True,False]
        assert "3 个序号" in view.status.text()
        assert_gap(view.plot)
        view.metric_choice.setCurrentIndex(1)
        assert_gap(view.plot)
        view.joint.setCurrentText("J2")
        rect=view.plot.plot_rect()
        QTest.mouseClick(view.plot,C.Qt.LeftButton,pos=C.QPoint(round(view.plot._x(.75)),round(rect.center().y())))
        assert view.slider.value()==view.plot.index==2 and "#14" in view.position.text()
        assert [view.table.item(i,3).text() for i in range(2)]==["26.000","30.000"]
        assert [view.table.item(i,4).text() for i in range(2)]==["27.000","31.000"]
        QTest.keyClick(view.plot,C.Qt.Key_Right)
        assert view.slider.value()==3 and "#15" in view.position.text()
        # Exact playback at source boundaries, independent of receiver simulation clocks.
        clock=[8.]
        with patch.object(vw,"monotonic",side_effect=lambda:clock[0]):
            view.play.click()
            assert view.slider.value()==0
            for delay,index in ((.055,0),(.061,1),(.60,1),(.762,2),(.89,3)):
                clock[0]=8.+delay
                view.advance()
                assert view.slider.value()==index
        assert not view.clock.isActive()
        # Exercise the actual QTimer and elapsed wall time from a nonzero source position.
        view.slider.setValue(2)
        before=monotonic()
        view.play.click()
        wait(lambda:not view.clock.isActive(),3)
        elapsed=monotonic()-before
        assert .109<elapsed<2. and view.slider.value()==3
        view.sessions.setCurrentText(b)
        assert view.slider.maximum()==0 and view.slider.value()==0 and not view.play.isEnabled()
        assert view.plot.times==[0.] and view.table.item(0,3).text()=="2.000"
        view.sessions.setCurrentText(a)
        view.slider.setValue(2)
        contents=fixture.read_text("utf-8-sig").splitlines()
        for label,lines in (("坏表头",["session,frame","a,1"]),("帧倒退",contents[:-2]+[contents[-1],contents[-2]]),
                            ("重复帧",contents+[contents[-1]]),("多余列",contents[:-1]+[contents[-1]+",garbage"])):
            invalid=tmp/(label+".csv")
            invalid.write_text("\n".join(lines)+"\n",encoding="utf8")
            open_file(view,invalid)
            assert "无法打开" in view.status.text() and view.sessions.currentText()==a and view.slider.value()==2
            assert Path(view.source.toolTip())==fixture and view.table.item(0,3).text()=="26.000"
        if not fixtures_only:
            next(b for b in view.findChildren(W.QPushButton) if b.text()=="查看随包示例").click()
            wait(lambda:view.task is None)
            assert Path(view.source.toolTip())==vw.DEMO and len(view.rows)>1
        # Be inside the worker when the ordinary dialog is closed.
        entered=Event()
        def await_cancel(path,cancel):
            entered.set()
            assert cancel.wait(3)
            raise InterruptedError()
        with patch.object(vw,"read_pairs",side_effect=await_cancel):
            view.load(fixture)
            wait(entered.is_set)
            assert view.close()
            wait(lambda:view.task is None)
        assert not view.isVisible() and not view.clock.isActive()
        assert pad.open_pair_records() is view and view.isVisible()
        view.slider.setValue(0)
        view.play.click()
        assert view.clock.isActive()
        QTest.keyClick(view,C.Qt.Key_Escape)
        wait(lambda:not view.isVisible())
        assert not view.clock.isActive()
        assert pad.jog.phase=="off" and not host.runner.active
        return dict(**result,fixture_sessions=2,common_gap_sequence_numbers=3,drawn_gap_checked=True,
                    source_time_fixture_s=[0,.06,.76,.88],real_timer_last_interval_s=round(elapsed,3),
                    selected_frame=14,selected_J2_target_deg=[26,30],single_frame_and_bad_files=True,
                    cancel_close_reopen=True,escape_stops_playback=True,qt_platform=W.QApplication.platformName(),
                    device_pixel_ratio=view.devicePixelRatioF())
    finally:
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--original-dir",type=Path,help="原始双端记录目录，默认核对随包同一次联调的四个文件")
    parser.add_argument("--audit-only",action="store_true",help="对原始双端日志逐帧补验，沿用之前的实窗验收")
    parser.add_argument("--fixtures-only",action="store_true",help="只检查构造边界，不生成随包实测证据")
    args=parser.parse_args()
    evidence=ROOT/"evidence/paired-gamepad-view.json"
    if args.audit_only:
        if not args.original_dir or args.fixtures_only:
            parser.error("--audit-only 需要 --original-dir")
        report=json.loads(evidence.read_bytes())
        assert report["packaged_csv_sha256"]==digest(vw.DEMO),"随包样例已经更新，须重新复验回看窗口"
    else:
        with TemporaryDirectory() as temp:
            os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(Path(temp)/"settings")
            app=W.QApplication([])
            report=exercise(Path(temp),args.fixtures_only)
    if not args.fixtures_only:
        check_raw(args.original_dir or vw.DEMO.parent,report)
    out=json.dumps(report,ensure_ascii=False,indent=2)
    if not args.fixtures_only:
        evidence.write_text(out+"\n",encoding="utf8")
    print(out)
