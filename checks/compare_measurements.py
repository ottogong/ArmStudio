"""生成两次真实脚本运行，按第二次同名标记验证时间、缺测和同步影片。"""
import csv
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
os.environ.setdefault("QT_SCALE_FACTOR","1.5")
import cv2 as cv
import numpy as np
from PySide6 import QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from compare_movie import check_text
from studio.control import Session
from studio.project import Project
from studio.run_compare import export_csv
from studio.script_pump import run_to_end
from studio.scripting import ScriptRunner
from studio.ui import MainWindow
from studio.workbench_compare_export import CompareExportDialog

SCRIPT='''from math import degrees

arm.wait({delay})
arm.mark("给定切换")
arm.set_target("shoulder", {goal})
arm.wait(.062)
arm.mark("给定切换")
for i in range(9):
    state = arm.joints()["shoulder"]
    error = degrees(state["target"]-state["value"])
    if i == 1:
        arm.measure("肩轴位置误差", 999, "°")  # 同时刻随后用正式读数更正
    arm.measure("肩轴位置误差", None if i in {missing} else error, "°")
    arm.measure("次数", i)
    arm.measure("量纲不同", state["value"], "{unit}")
    if i < 8:
        arm.wait(.040)
'''


def run(tmp):
    p=Project.open(ROOT/"examples/bench").save_as(tmp/"测量实验")
    logs=[]
    for sub,delay,target,missing,unit in (("A",.050,.32,"()","rad"),("B",.086,-.18,"(3,4)","°")):
        entry=p.root/"scripts"/(sub+"轴试验.py")
        entry.write_text(SCRIPT.format(delay=delay,goal=target,missing=missing,unit=unit),encoding="utf8")
        messages=[]
        with Session(p) as session:
            runner=ScriptRunner(session,messages.append)
            runner.start(entry,command_clock=True)
            run_to_end(runner)
            assert not runner.last_failure,messages
            named=runner.last_record.with_name(sub+"轴试验.jsonl")
            runner.last_record.rename(named)
            logs.append(named)
    host=MainWindow(p)
    host.show()
    lab=host.show_tool("runs")
    lab.compare_button.click()
    panel=lab.comparison
    def ready():
        await_condition(lambda:panel.result is not None or panel.work is None,"比较未结束",30)
        assert panel.result is not None,panel.notes.text()
        return panel.result
    try:
        panel.open_files(logs,signal="measurement:肩轴位置误差")
        ready()
        assert panel.signal.findData("measurement:量纲不同")<0 and "单位不同" in panel.notes.text()
        panel.alignment.setCurrentIndex(panel.alignment.findData("marker"))
        first=ready()
        assert first.marker_name=="给定切换" and first.marker_occurrence==1 and np.allclose(first.anchors,(.050,.086))
        panel.marker.setCurrentIndex(1)
        r=ready()
        assert r.marker_name=="给定切换" and r.marker_occurrence==2 and np.allclose(r.anchors,(.112,.148))
        assert r.unit=="°" and len(r.points)==9 and all(p["b"]["feedback"]!=999 for p in r.points)
        csvpath=tmp/"原始时刻.csv"
        export_csv(csvpath,r)
        with csvpath.open(encoding="utf-8-sig",newline="") as stream:
            rows=list(csv.DictReader(stream))
        assert rows[3]["b_feedback"]==rows[3]["delta"]=="" and rows[3]["marker_name"]=="给定切换" and rows[3]["marker_occurrence"]=="2"
        for i,ref in enumerate(r.points):
            assert np.allclose([ref["t_a"],ref["t_b"]],np.array(r.anchors)+.04*i)
            assert (ref["delta"] is None)==(i in (3,4))
        panel.pick(3)
        assert "显式缺测" in panel.cursor.text()
        QTest.qWait(60)
        assert panel.grab().save(str(ROOT/"evidence/compare-measurements.png"))
        panel.signal.setCurrentIndex(panel.signal.findData("measurement:次数"))
        unitless=ready()
        assert unitless.unit=="" and "未标单位" in panel.cursor.text() and unitless.points[2]["delta"]==0
        panel.signal.setCurrentIndex(panel.signal.findData(r.signal))
        ready()
        panel.pair_button.click()
        twin=panel.paired
        await_condition(lambda:twin.loader is None and len(twin.pair)==2,"渲染双视图",35)
        dlg=CompareExportDialog(twin)
        dlg.show()
        dlg.fps.setValue(25);dlg.size.setCurrentIndex(1)
        dlg.speed.setCurrentIndex(dlg.speed.findData(.25))
        video=tmp/"肩轴误差.mp4"
        dlg.begin(video)
        await_condition(lambda:dlg.proc is None,"测量影片编码",60)
        assert dlg.published==video,dlg.message.text()
        assert dlg.options().alignment=="按脚本标记 · 给定切换 · 第 2 次"
        capture=cv.VideoCapture(str(video))
        assert round(capture.get(cv.CAP_PROP_FRAME_COUNT))==33 and capture.get(cv.CAP_PROP_FPS)==25
        checks=[]
        try:
            for idx,kind in ((0,"采样"),(1,"插值"),(12,"显式缺测"),(14,"缺采"),(16,"显式缺测"),(20,"采样")):
                capture.set(cv.CAP_PROP_POS_FRAMES,idx)
                okay,frame=capture.read();assert okay
                t=idx*.01
                if kind in ("显式缺测","缺采"):
                    value=None
                elif kind=="采样":
                    value=r.points[round(t/.04)]["b"]["feedback"]
                else:
                    l,u=r.points[:2]
                    value=l["b"]["feedback"]+(u["b"]["feedback"]-l["b"]["feedback"])*t/.04
                rendered="—" if value is None else f"{value:.3f}"
                mae=check_text(frame,(24,643,350,38),f"B    {rendered} °    ·    {kind}",21,True,"#ffd28c","#10212c")
                checks.append(dict(frame=idx,t=t,b=value,status=kind,text_ink_mae=mae))
        finally:
            capture.release()
        dlg.close()
        shutil.copyfile(video,ROOT/"evidence/script-measurement-comparison.mp4")
        package=tmp/"测量记录.zip"
        with ZipFile(package,"w",compression=ZIP_DEFLATED) as archive:
            files=set()
            for runfile in logs:
                with runfile.open(encoding="utf8") as f:
                    first=json.loads(f.readline())
                model=first["motion"]["archive"]
                if model not in files:
                    archive.write(runfile.parent/model,model)
                    files.add(model)
                archive.write(runfile,runfile.name)
            for entry in (p.root/"scripts").glob("*轴试验.py"):
                archive.write(entry,"scripts/"+entry.name)
        shutil.copyfile(package,ROOT/"evidence/script-measurement-runs.zip")
        return dict(anchors_s=r.anchors,marker=r.marker_name,occurrence=r.marker_occurrence,
                    source="checks/compare_measurements.py · 两个独立 Session 执行 SCRIPT",
                    measure_events_degree=[dict(t_a=row["t_a"],t_b=row["t_b"],A=row["a"]["feedback"],
                                                B=row["b"]["feedback"],delta=row["delta"]) for row in r.points],
                    decoded=checks,duplicate_last_wins=True,unit_mismatch_excluded=True,
                    unitless_matched=True,csv_missing_blank=True)
    finally:
        host.close()


if __name__=="__main__":
    app=W.QApplication([]);app.setQuitOnLastWindowClosed(False)
    from studio.experiment_movie import _film_font
    app.setFont(G.QFont(_film_font(app),9))
    with TemporaryDirectory() as folder:
        temp=Path(folder);os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(temp/"配置")
        result=run(temp)
    (ROOT/"evidence/compare-measurements.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(result,ensure_ascii=True))
