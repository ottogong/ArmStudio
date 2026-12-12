"""两个 Python 运行时的手柄联调，无实物设备。Windows 在 ArmStudio 目录执行

    .venv/Scripts/python.exe -B -X utf8 checks/gamepad_cross_runtime.py --old ../状态机/block_sandbox --report evidence/gamepad-cross-runtime.json

Qt 离屏录制键鼠，触发实际联调按钮。旧二维用其自带测试驱动向虚拟 SDL 投递
一次软件焦点事件。真实使用时应保持二维窗口在前台，此检查不验证 Windows 前台切换。
所有录制、快照、原始日志和个人工程均写入临时目录，检查结束仅保留指定的报告。
"""
import argparse
import csv
from hashlib import sha256
import json
from math import degrees, isclose
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import get_clock_info, perf_counter_ns
from unittest.mock import patch

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.gamepad_exchange import MAX_AGE_NS, snapshot_time_ns
from studio.gamepad_tape import read_take
from studio.project import Project
from studio.ui import MainWindow
from tools.compare_gamepads import records
from pair_launch_ui import ended, receiver_headers, wait


# The inactive SDL dummy desktop has no keyboard focus by design. Reuse the original
# application's regression harness to post a single focus event after its first flip.
FOCUS_FIXTURE = """
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent/'app'/'checks'))
from gamepad_three import run_loop, pygame
def focus(state):
    assert state['scene']=='three' and state['vision_process'] is None
    pygame.event.post(pygame.event.Event(pygame.WINDOWFOCUSGAINED))
    yield
run_loop(sys.argv[1:],focus)
"""

EXTERNAL = """
import json,sys,time
sys.path.insert(0,sys.argv[1])
from gamepad_exchange import Publisher,snapshot_time_ns
out=Publisher(sys.argv[2])
start=time.perf_counter()
delays=[]
while True:
    t=time.perf_counter()-start
    last=t>=float(sys.argv[3])
    sign=1 if int(t)%2==0 else -1
    enabled=last or t>=.6 and t%1.0<.76
    axes={'LX':.5*sign,'LY':-.45*sign} if enabled else {}
    stamp=time.monotonic_ns()
    time.sleep(.006)
    frame=out.publish(axes,enabled,sampled_ns=stamp)
    delays.append((snapshot_time_ns()-frame.mono_ns)/1e6)
    if last: break
    time.sleep(.025)
print(json.dumps(dict(version=sys.version.split()[0],clock=time.get_clock_info('monotonic').implementation,
                      qpc_minus_wire_ms=(time.perf_counter_ns()-snapshot_time_ns())/1e6,
                      n=out.seq,last_enabled=frame.enable,queued_ms=[min(delays),max(delays)])))
"""

EDGES = """
import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import gamepad_exchange as ex
file=Path(sys.argv[2])
base=ex.snapshot_time_ns()
pkt=dict(schema=ex.SCHEMA,session='a'*32,seq=1,mono_ns=base,enable=True,axes={'LX':.5})
def read(age):
    file.write_text(json.dumps(pkt),encoding='utf8')
    ex.snapshot_time_ns=lambda:base+age
    try: return ex.SnapshotReader(file).read().enable
    except ValueError: return False
ages=[-1,0,249999999,250000000,250000001]
results=list(map(read,ages))
assert results==[False,True,True,True,False]
def gap(ns):
    ex.snapshot_time_ns=lambda:base
    file.write_text(json.dumps(pkt),encoding='utf8')
    r=ex.SnapshotReader(file)
    r.read()
    ex.snapshot_time_ns=lambda:base+ns
    file.write_text(json.dumps(dict(pkt,seq=2,mono_ns=base+ns)),encoding='utf8')
    try: return r.read().enable
    except ValueError: return False
assert gap(250000000) and not gap(250000001)
print(json.dumps(dict(runtime=sys.version.split()[0],accepted_by_age_ns=dict(zip(ages,results)),
                      heartbeat_250ms_accepted=True,heartbeat_plus_1ns_rejected=True)))
"""


def copy_sandbox(old,folder):
    app=folder/"app"
    (app/"checks").mkdir(parents=True)
    for f in old.glob("*.py"):
        shutil.copyfile(f,app/f.name)
    shutil.copytree(old/"scenes",app/"scenes")
    shutil.copyfile(old/"checks/gamepad_three.py",app/"checks/gamepad_three.py")
    shutil.copyfile(old/"gamepad_trace.py",folder/"gamepad_trace.py")
    (folder/"main.py").write_text(FOCUS_FIXTURE,"utf8")
    digests={}
    for name in ("main.py","gamepad_exchange.py","gamepad_trace.py","pad_comparison.py","sandbox_pad.py"):
        data=(old/name).read_bytes()
        assert (app/name).read_bytes()==data
        if name in ("gamepad_exchange.py","gamepad_trace.py"):
            assert (ROOT/"studio"/name).read_text("utf8")==data.decode("utf8").replace("\r\n","\n")
        digests[name]=sha256(data).hexdigest()
    return digests


def capture(host,pad,cycles):
    pad.monitor_toggle.setChecked(True)
    pad.keyboard.setFocus()
    tape=pad.monitor.tape
    wait(lambda:tape.record.isEnabled())
    tape.record.click()
    assert tape.recorder
    center,r=pad.keyboard.geometry_for(0)
    pos=center.toPoint()
    drag=pos+C.QPoint(round(-r*.65),round(-r*.50))
    for _ in range(cycles):
        QTest.qWait(185)
        for k in (C.Qt.Key_Space,C.Qt.Key_D,C.Qt.Key_S):
            QTest.keyPress(pad.keyboard,k)
        QTest.qWait(265)
        for k in (C.Qt.Key_Space,C.Qt.Key_D,C.Qt.Key_S):
            QTest.keyRelease(pad.keyboard,k)
        QTest.qWait(175)
        QTest.mousePress(pad.keyboard,C.Qt.LeftButton,pos=pos)
        QTest.mouseMove(pad.keyboard,drag)
        QTest.qWait(390)
        QTest.mouseRelease(pad.keyboard,C.Qt.LeftButton,pos=drag)
        assert tape.recorder, tape.note.text()
    QTest.qWait(185)
    tape.record.click()
    doc=read_take(tape.last_path)
    assert host.session.clock==0 and host.session.command_timestamp is None
    assert doc["source"]["kind"]=="screen"
    mouse=sum(on and axes[0]<-.4 and axes[1]>.3 for _,axes,on in doc["frames"])
    keyboard=sum(on and axes[:2]==[1.,-1.] for _,axes,on in doc["frames"])
    assert min(mouse,keyboard)>cycles*3,(mouse,keyboard)
    pad.monitor_toggle.setChecked(False)
    return tape.last_path, dict(duration_s=doc["frames"][-1][0]/1e9,samples=len(doc["frames"]),
                                mouse_active=mouse,keys_active=keyboard,live_sim_s=host.session.clock)


def audit(folder,kind,cycles):
    summary=json.loads((folder/"summary.json").read_bytes())
    assert summary["conflicting_frames"]==0 and len(summary["source_sessions"])==1
    counts={}
    first={}
    for side,unit in (("2d","deg"),("3d","rad")):
        header,rows,dropped=records(folder/f"{side}.jsonl")
        assert not dropped and header["unit"]==unit
        assert ended(header["pid"])
        first[side]={}
        for row in rows:
            source=row["source"]
            if source:
                previous=first[side].setdefault(source["seq"],row)
                assert previous["source"]==source
        seen=list(first[side].values())
        assert seen and all(r["source"]["mono_ns"]<t["source"]["mono_ns"] for r,t in zip(seen,seen[1:]))
        off=next(r for r in rows if r["phase"]=="off")
        assert "过期" in off["reason"],off
        age=(off["mono_ns"]-seen[-1]["source"]["mono_ns"])/1e6
        assert age>MAX_AGE_NS/1e6 and age<600,age
        assert seen[-1]["source"]["enable"]==(kind=="input")
        if kind=="input":
            assert seen[-1]["phase"]=="active"
        assert any(r["phase"]=="active" for r in rows)
        ranges={}
        for n in ("J1","J2"):
            feedback=[r["joints"][n][1] for r in rows]
            assert max(feedback)-min(feedback)>(1 if unit=="deg" else .015)
            ranges[n]=[min(feedback),max(feedback)]
        counts[side]=dict(observed=len(rows),distinct=len(seen),unit=unit,first_expired_age_ms=age,
                         feedback_range=ranges,
                         mapping={k:(v["joint"],v["inverse"]) for k,v in header["mapping"].items()})
    common=set(first["2d"])&set(first["3d"])
    with (folder/"paired.csv").open(encoding="utf-8-sig") as stream:
        table=list(csv.DictReader(stream))
    assert len(table)==summary["common_frames"]==len(common) and common=={int(r["frame"]) for r in table}
    active=[]
    for row in table:
        key=int(row["frame"])
        a,b=first["2d"][key],first["3d"][key]
        assert a["source"]==b["source"]
        source=a["source"]
        assert (source["session"],source["mono_ns"],source["enable"])==(row["session"],int(row["source_ns"]),row["enable"]=="True")
        for side,raw in (("2d",a),("3d",b)):
            assert raw["phase"]==row[side+"_phase"]
            age=(raw["mono_ns"]-source["mono_ns"])/1e6
            assert 0<=age<300 and age==float(row[side+"_observed_age_ms"])
            for n in ("J1","J2"):
                for value,channel in zip(raw["joints"][n],("target","feedback")):
                    expected=degrees(value) if side=="3d" else value
                    assert isclose(expected,float(row[f"{side}_{n}_{channel}_deg"]),abs_tol=1e-10)
        if a["phase"]==b["phase"]=="active":
            active.append(source["axes"])
    positive=sum(x["LX"]>.4 and x["LY"]<-.3 for x in active)
    negative=sum(x["LX"]<-.4 and x["LY"]>.3 for x in active)
    assert min(positive,negative)>cycles,summary
    assert len(active)==summary["common_active_frames"]
    if kind=="take":
        assert any(x["LX"]==1 and x["LY"]==-1 for x in active)
        assert any(-.8<x["LX"]<-.4 and x["LY"]>.3 for x in active)
    return dict(common=len(common),active=len(active),positive_lx=positive,negative_lx=negative,
                common_span_s=(int(table[-1]["source_ns"])-int(table[0]["source_ns"]))/1e9,
                peak_first_read_skew_ms=summary["peak_same_frame_observation_skew_ms"],
                conflict=0,dropped_log_rows=0,per_receiver=counts,auto_opened=True)


def exercise(root,old,cycles):
    exe=old/".venv/Scripts/python.exe"
    folder=root/"二维夹具"
    source=root/"实时输入.json"
    hashes=copy_sandbox(old,folder)
    report={"old_sha256":hashes,"physical_controller":False,
            "cycles":cycles,"project":"examples/V1_B125 (temporary copy)",
            "entry":"手柄 → 回看双沙盒手柄记录… → 启动双沙盒… → 启动联调",
            "inputs":{"take":"只读输入监视、逐轴校准与录像 → Space+D+S 和屏幕左摇杆点拖 → 自己的手柄录制",
                      "input":"旧二维 Python 独立进程 → 实时输入.json → 外部程序 · 实时 JSON 快照（使能中断流）"},
            "focus":"SDL dummy + existing gamepad_three.run_loop + one WINDOWFOCUSGAINED event",
            "current_version":sys.version.split()[0],"current_clock":get_clock_info("monotonic").implementation,
            "qpc_minus_wire_ms":(perf_counter_ns()-snapshot_time_ns())/1e6,"injected_boundaries":[]}
    for py,code in ((sys.executable,ROOT/"studio"),(exe,folder/"app")):
        args=[str(py),"-I","-S","-c",EDGES,str(code),str(root/"边界.json")]
        report["injected_boundaries"].append(json.loads(subprocess.check_output(args,timeout=8)))
    project=Project.open(ROOT/"examples/V1_B125").save_as(root/"一代试车")
    host=MainWindow(project)
    host.show()
    try:
        host.findChild(G.QAction,"action_gamepad").trigger()
        pad=host.workbenches["gamepad"]
        pad.activateWindow()
        QTest.qWait(100)
        take,report["recording"]=capture(host,pad,cycles)
        next(b for b in pad.findChildren(W.QPushButton) if b.text()=="回看双沙盒手柄记录…").click()
        viewer=pad.pair_records
        wait(lambda:viewer.task is None)
        for kind in ("take","input"):
            if kind=="input":
                pad.select_replay(source)
            viewer.findChild(W.QPushButton,"pairLaunch").click()
            launch=viewer.launcher
            assert launch.use_current
            launch.custom.setChecked(True)
            launch.sandbox.setText(str(folder))
            launch.python.setText(str(exe))
            launch.mode.setCurrentIndex(launch.mode.findData(kind))
            launch.seconds.setValue(2*cycles+18)
            if kind=="take":
                with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(take),"")):
                    launch.browse.click()
                assert Path(launch.path.text())==take
            else:
                assert Path(launch.path.text())==source
            out=project.root/"runs/pad-compare"
            before=set(out.glob("pad-*"))
            launch.start_button.click()
            assert launch.process is not None,launch.status.text()
            child=int(wait(launch.process.processId))
            result=wait(lambda:next((d for d in out.glob("pad-*") if d not in before),None))
            wait(lambda:receiver_headers(result))
            if kind=="input":
                args=[str(exe),"-I","-S","-c",EXTERNAL,str(folder/"app"),str(source),str(cycles+.68)]
                with subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
                    wait(lambda:proc.poll() is not None,cycles+14)
                    data,err=proc.communicate()
                    assert proc.returncode==0,err
                    report["external_publisher"]=json.loads(data)
            wait(lambda:launch.process is None,2*cycles+25)
            assert launch.last_record==result/"paired.csv",launch.status.text()
            wait(lambda:viewer.task is None and Path(viewer.source.toolTip())==launch.last_record)
            assert ended(child)
            report[kind]=audit(result,kind,cycles)
            report[kind]["file"] = ((take if kind=="take" else source).relative_to(root).as_posix())
            assert sum(map(len,viewer.groups.values()))==report[kind]["common"]
            assert host.session.clock==0 and host.session.command_timestamp is None
            print(kind,report[kind]["common"],report[kind]["active"],flush=True)
    finally:
        host.close()
        QTest.qWait(100)
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--old",type=Path,default=ROOT.parent/"状态机/block_sandbox")
    parser.add_argument("--cycles",type=int,default=18)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    if not 2<=args.cycles<=90:
        parser.error("--cycles should be between 2 and 90")
    with TemporaryDirectory(prefix="arm-paired-clocks-") as tmp:
        root=Path(tmp)
        os.environ.update(ARMSTUDIO_SETTINGS_DIR=str(root/"settings"),PYTHONDONTWRITEBYTECODE="1",
                          QT_QPA_PLATFORM="offscreen",SDL_VIDEODRIVER="dummy",SDL_AUDIODRIVER="dummy")
        app=W.QApplication([])
        report=exercise(root,args.old.resolve(),args.cycles)
        text=json.dumps(report,ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(text+"\n","utf8")
        print(text)
