"""从真实夹运状态按 F5，测量方块位移，再从测量表定位原三维记录。"""
import argparse
import csv
import json
from math import dist, isclose
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_checkpoint import restore_path


SCRIPT='''
from math import dist
start = arm.state()["objects"]["cube"]
arm.mark("开始夹运")
arm.measure("位移", 0, "mm")
arm.wait(.10)
center = arm.state()["objects"]["cube"]
arm.measure("位移", 1000 * dist(start, center), "mm")
arm.mark("夹运中点")
arm.measure("位移", None, "mm")
arm.measure("位移", 1000 * dist(start, center), "mm")
for value, unit in [(True, "mm"), (float("nan"), "mm"), (1, "m"), (10**400, "mm")]:
    try:
        arm.measure("位移", value, unit)
    except ValueError:
        pass
    else:
        raise AssertionError("无效测量未拦截")
arm.wait(.10)
arm.measure("位移", 1000 * dist(start, arm.state()["objects"]["cube"]), "mm")
arm.mark("结束夹运")
arm.reset()
arm.mark("仅标记的一段")
arm.reset()
arm.measure("位移", 0, "m")
arm.wait(.04)
'''


def check(folder, screenshot):
    app=W.QApplication.instance() or W.QApplication([])
    project=Project.open(ROOT/"examples/Arm500_R2").save_as(folder/"中文测量")
    script=project.root/"scripts/测量.py"
    script.write_text(SCRIPT,encoding="utf8")
    host=MainWindow(project)
    host.show()
    try:
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.StandardButton.Yes):
            assert restore_path(host,project.root/"checkpoints/双指夹运.armstate")
        host.script_clock.setChecked(True)
        editor=host.show_tool("editor")
        editor.open_path(script)
        editor.code.setFocus()
        editor.activateWindow()
        QTest.qWait(100)
        QTest.keyClick(editor.code,C.Qt.Key.Key_F5)
        assert host.runner.active
        await_condition(lambda:not host.runner.active,"F5 未完成")
        assert host.runner.last_result=="脚本完成",host.console.toPlainText()
        log=host.runner.last_record
        rows=[json.loads(s) for s in log.read_text(encoding="utf8").splitlines()]
        analysis=host.show_tool("runs")
        analysis.load(log)
        await_condition(lambda:not analysis.loader and analysis.path==log,"分析窗口未完成")
        assert analysis.signal_action.isEnabled()
        analysis.signal_action.trigger()
        window=analysis.signals_window
        sections=analysis.segments
        assert len(sections)==3 and window.section.count()==3
        first=sections[0]
        samples=first.measurements["位移"]["samples"]
        assert [v is None for _,v,_ in samples]==[False,False,True,False,False]
        assert samples[1][0]==samples[2][0]==samples[3][0] and samples[1][1]==samples[3][1]
        poses=[s for s in rows if s["event"]=="sample" and s["t"]>=4.038]
        expected=1000*dist(poses[0]["objects"]["cube"],poses[-1]["objects"]["cube"])
        assert isclose(samples[-1][1],expected,abs_tol=1e-8) and 7<expected<11,(samples,expected)
        mid=next(i for i,r in enumerate(window.model.rows) if r[3]=="夹运中点")
        window.table.selectRow(mid)
        QTest.qWait(50)
        if screenshot:
            assert window.grab().save(str(screenshot))
        assert window.replay.isEnabled()
        window.replay.click()
        replay=host.show_tool("replay")
        await_condition(lambda:replay.replay and abs(replay.time_s-samples[1][0])<1e-6,"三维未定位中点")
        assert replay.segment==0
        window.section.setCurrentIndex(1)
        assert window.replay.isEnabled() and window.channel.currentText()=="事件标记"
        window.section.setCurrentIndex(2)
        assert window.model.unit=="m"
        dest=folder/"跨段原始测量.csv"
        with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(dest),"CSV")):
            window.choose_csv()
        records=list(csv.DictReader(dest.read_text(encoding="utf-8-sig").splitlines()))
        original=[r for r in rows if r["event"] in ("marker","measurement")]
        assert [(r["event"],r["name"],float(r["sim_time_s"])) for r in records]==[(r["event"],r["name"],r["t"]) for r in original]
        assert records[4]["available"]=="False" and records[4]["value"]==""
        return dict(segments=len(sections),csv_events=len(records),midpoint_s=replay.time_s,
                    final_displacement_mm=samples[-1][1],physics_displacement_mm=expected,
                    missing_samples=1,same_stamp_records=4,rejected_invalid_values_and_units=4,
                    marker_only_segment=True,unit_changed_after_reset=True)
    finally:
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--screenshot",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as tmp:
        result=check(Path(tmp),args.screenshot)
    data=json.dumps(result,ensure_ascii=False,indent=2)+"\n"
    print(data,end="")
    if args.report:
        args.report.write_text(data,encoding="utf8")
