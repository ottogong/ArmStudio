"""Real isolated trials via CLI and ordinary Qt, including script resets, missing observations and units."""
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

from PySide6 import QtCore as C,QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.parameter_sweep import read_experiment
from studio.parameter_sweep_ui import DEMO
from studio.project import Project
from studio.sweep_measurements import summarize
from studio.ui import MainWindow


def wait(fn):
    start=monotonic()
    while not fn():
        W.QApplication.processEvents()
        QTest.qWait(7)
        if monotonic()-start>35:
            raise AssertionError("扫描或 A/B 对照未完成")


def exercise(folder):
    only_missing=summarize([SimpleNamespace(measurements={"x":{"unit":"V","samples":[(0.,None,0),(0.,None,1)]}})],"x")[0]
    assert (only_missing["unit"],only_missing["valid"],only_missing["missing"])==("V",0,2)
    assert only_missing["last"] is only_missing["peak_abs"] is only_missing["mean"] is None
    p=Project.open(ROOT/"examples/bench").save_as(folder/"台架")
    csv_script="scripts/05_csv_experiment.py"
    command=[sys.executable,"-m","studio.parameter_sweep",str(p.root),"--script",csv_script,
             "--parameter","kp:shoulder","--values","3","18","--measure","结束时肩轴实际角"]
    proc=subprocess.run(command,cwd=ROOT,capture_output=True,encoding="utf8",check=True,timeout=40,
                        env={**os.environ,"PYTHONUTF8":"1"})
    cli=Path(proc.stdout.strip())
    experiment=read_experiment(cli)
    end=[]
    for trial in experiment["trials"]:
        m,=trial["measurement_segments"]
        assert m["unit"]=="deg" and m["valid"]==1 and m["missing"]==0 and m["last"]==m["mean"]
        assert abs(m["last"])==m["peak_abs"]
        end.append(m["last"])
    assert abs(end[1]-end[0])>4
    # The script reports four calls at one time: mean of [-2, 4, 4] is 2, then reports explicit missing.
    # Reset allows a new unit. The third segment has only another channel; the fourth varies by trial.
    rel="scripts/分段.py"
    script='''arm.wait(.05)
for value in (-2, 4, 4, None):
    arm.measure("读数", value, "mm")
try:
    arm.measure("读数", 5, "m")
except ValueError as error:
    print(error)
arm.reset()
arm.wait(.05)
arm.measure("读数", .5, "m")
arm.wait(.05)
arm.measure("读数", 1.5, "m")
arm.reset()
arm.wait(.03)
arm.measure("另一通道", 5, "V")
arm.reset()
from pathlib import Path
import json
from xml.etree import ElementTree
root=Path(arm.project_dir())
xml=ElementTree.parse(root/json.loads((root/"project.json").read_bytes())["robot"])
kp=float(xml.find("actuator/position").get("kp"))
arm.measure("读数", 1., "mm" if kp<10 else "m")
'''
    (p.root/rel).write_text(script,encoding="utf8")
    p.data["scripts"].append(rel)
    p.save()
    host=MainWindow(p)
    host.display_timer.stop()
    try:
        lab=host.show_tool("runs")
        sweep=lab.show_sweep()
        if sweep is None:
            sweep=lab.sweep
        sweep.script.setCurrentIndex(sweep.script.findData(rel))
        sweep.parameter.setCurrentIndex(sweep.parameter.findData("kp:shoulder"))
        sweep.values.setText("3 18")
        sweep.use_measure.setChecked(True)
        assert sweep.channel.findText("读数")>=0
        sweep.channel.setCurrentText("读数")
        sweep.start.click()
        wait(lambda:sweep.task is None and sweep.result and sweep.result["status"]=="completed")
        manifest=sweep.path
        for trial in sweep.result["trials"]:
            a,b,c,d=trial["measurement_segments"]
            assert (a["unit"],a["total"],a["valid"],a["missing"],a["last"],a["peak_abs"],a["mean"],a["duplicate_times"])==("mm",4,3,1,None,4,2,3)
            assert (b["unit"],b["total"],b["last"],b["peak_abs"],b["mean"])==("m",2,1.5,1.5,1)
            assert c["unit"] is None and c["total"]==0 and c["mean"] is None
            assert d["unit"]==("mm" if trial["value"]<10 else "m")
        def two_rows():
            for i in (0,1):
                sweep.table.selectionModel().select(sweep.table.model().index(i,0),C.QItemSelectionModel.SelectionFlag.Select|C.QItemSelectionModel.SelectionFlag.Rows)
        two_rows()
        assert not sweep.pair.isEnabled() and "同单位" in sweep.details.toPlainText()
        sweep.segment_choice.setCurrentIndex(sweep.segment_choice.findData(2))
        assert not sweep.pair.isEnabled() and sweep.table.item(0,7).text()=="—"
        sweep.segment_choice.setCurrentIndex(sweep.segment_choice.findData(1))
        assert sweep.table.item(0,3).text()=="m" and sweep.pair.isEnabled()
        sweep.pair.click()
        pair=lab.comparison
        wait(lambda:pair.result is not None and pair.result.signal=="measurement:读数")
        assert pair.result.segments==(1,1) and pair.result.unit=="m"
        sweep.segment_choice.setCurrentIndex(sweep.segment_choice.findData(0))
        assert sweep.table.item(0,5).text()=="—" and sweep.table.item(0,7).text()=="2"
        file=folder/"指标汇总.csv"
        with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(file),"")):
            sweep.csv_button.click()
        assert file.read_bytes()==(manifest.parent/"measurements.csv").read_bytes()
        with file.open(encoding="utf-8-sig") as stream:
            exported=list(csv.DictReader(stream))
        assert len(exported)==8 and exported[0]["last"]=="" and exported[2]["mean"]==""
        sweep.result_kind.setCurrentIndex(sweep.result_kind.findData("joint"))
        assert sweep.table.horizontalHeaderItem(4).text()=="RMS" and sweep.pair.isEnabled()
        sweep.show_result(DEMO)
        two_rows()
        assert not sweep.segment_bar.isVisible() and sweep.table.horizontalHeaderItem(4).text()=="RMS" and sweep.pair.isEnabled()
        sweep.pair.click()
        wait(lambda:pair.result is not None and pair.result.signal=="joint:shoulder")
        sweep.show_result(cli)
        two_rows()
        sweep.pair.click()
        wait(lambda:pair.result is not None and pair.result.signal=="measurement:结束时肩轴实际角")
        return dict(cli_kp=[3,18],csv_experiment_end_deg=end,gui_trials=2,units_by_segment=["mm","m",None,"mm or m"],
                    duplicated_times=3,first_segment_samples=4,first_segment_mean=2,first_segment_peak_abs=4,
                    first_segment_last=None,per_segment_csv_rows=len(exported),same_unit_AB=True,legacy_joint_AB=True,
                    csv_trial_AB=True,missing_not_zero=True,different_unit_AB_disabled=True)
    finally:
        host.close()


if __name__=="__main__":
    app=W.QApplication([])
    with TemporaryDirectory() as temp:
        report=exercise(Path(temp))
    text=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/sweep-measurements.json").write_text(text+"\n",encoding="utf8")
    print(text)
