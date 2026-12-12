"""Watch both completed trials on one elapsed-time scale and verify the exported observations."""
import argparse
import csv
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep
from unittest.mock import patch

import numpy as np
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.ui import MainWindow
from studio.v2_practice import load_tables
from studio.trial_comparison import interpolate


def exercise(folder,image):
    p=Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"对照")
    load_tables(p)
    p.save()
    host=MainWindow(p)
    host.physics_timer.stop()
    host.display_timer.stop()
    host.show()
    host.workspace.select("observe")
    app=W.QApplication.instance()
    app.processEvents()
    host._display()
    t=host.tip_drag
    panel=t.trial
    host.show_tool("waypoints",draft=True)
    def take(name):
        assert t.strip.load_plan(p.root/"motions"/(name+".waypoints.json"))
        t.strip.run.click()
        stop=monotonic()+15
        while panel.future:
            app.processEvents()
            sleep(.003)
            assert monotonic()<stop
        assert panel.result,panel.summary.toolTip()
        return panel.take
    try:
        q=host.session.engine.data.qpos.copy()
        fast=take("01 原速")
        assert fast.result.first_hit and not panel.show_comparison.isEnabled()
        panel.pin_action.trigger()
        assert panel.pinned is fast and not panel.show_comparison.isEnabled()
        panel.leave.click()
        slow=take("02 限速")
        assert slow.result.ok and panel.pinned is fast and panel.show_comparison.isEnabled()
        panel.show_comparison.trigger()
        dialog=panel.comparison
        assert dialog.isVisible()
        app.processEvents()
        dlg=dialog
        assert "forearm_rail" in dlg.table.item(1,1).text()
        assert "未采到" in dlg.table.item(1,2).text()
        count=0
        for n in range(dlg.measure_select.count()):
            dlg.measure_select.setCurrentIndex(n)
            for sec in (0.,.05,.402,.944,1.15,1.40,2.445):
                dlg.seek(sec)
                sample_t=dlg.graph.time
                for i,record in enumerate((fast,slow)):
                    x,y=zip(*dlg.graph.lines[i])
                    val=interpolate(dlg.graph.lines[i],sample_t)
                    if sample_t>x[-1]:
                        assert val is None and "已结束" in dlg.readout.text()
                    else:
                        assert abs(val-np.interp(sample_t,x,y))<1e-9
                count+=1
        dlg.measure_select.setCurrentIndex(0)
        dlg.seek(.944)
        app.processEvents()
        assert abs(panel.sample.time-.944)<=host.session.dt*3
        if image:
            assert dlg.grab().save(str(image))
        dest=folder/"轨迹对照.csv"
        with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(dest),"")):
            dlg.out.click()
        with dest.open(encoding="utf-8-sig",newline="") as stream:
            rows=list(csv.DictReader(stream))
        assert len(rows)==sum(len(take.result.samples) for take in (fast,slow))
        for key,record in (("reference",fast),("current",slow)):
            part=[r for r in rows if r["run"]==key]
            assert len(part)==len(record.result.samples)
            for row,s in zip(part,record.result.samples):
                assert float(row["t_s"])==s.time and int(row["step"])==s.step
                assert abs(float(row["J1_actual_deg"])-np.degrees(s.feedback["J1"]))<1e-12
            hits=[r for r in part if r["first_contact"]]
            assert len(hits)==(1 if key=="reference" else 0)
        assert np.array_equal(q,host.session.engine.data.qpos) and host.session.command_timestamp is None
        dlg.resize(490,340)
        app.processEvents()
        assert dlg.graph.height()>=100 and dlg.out.isVisible()
        dlg.close()
        app.processEvents()
        assert panel.comparison is None
        panel.show_comparison.trigger()
        assert panel.comparison.isVisible()
        panel.leave.click()
        assert panel.comparison is None
        # Reset and compare a different payload in the same personal project.
        host.session.transmission({"payload_kg":0.})
        host._display()
        empty=take("01 原速")
        assert empty.result.ok and empty.compatible(fast) and panel.pinned is fast
        assert empty.drive!=fast.drive
        panel.show_comparison.trigger()
        assert "0 g" in panel.comparison.table.item(0,2).text()
        panel.leave.click()
        other=Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"另一个 V2")
        load_tables(other)
        other.save()
        assert host.open_project(other.root)
        host.show_tool("waypoints",draft=True)
        p=other
        take("01 原速")
        assert not panel.pinned and not panel.show_comparison.isEnabled()
        return dict(software_only=True,platform=app.platformName(),scale=host.devicePixelRatioF(),
                    peak_mm=[fast.result.peak_tip_error*1000,slow.result.peak_tip_error*1000],
                    peak_mm_s=[fast.result.peak_speed*1000,slow.result.peak_speed*1000],
                    checked_metrics=count//7,
                    compared_cursors=count,export_rows=len(rows),real_drives_unchanged=True,
                    no_extrapolation=True,load_changed_in_place=True,other_project_invalidated=True)
    finally:
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as work:
        folder=Path(work)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"settings")
        app=W.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        if app.platformName()=="offscreen":
            for f in ("msyh.ttc","msyhbd.ttc","segoeui.ttf"):
                G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+f)
            app.setFont(G.QFont("Microsoft YaHei UI"))
        report=json.dumps(exercise(folder,args.image),ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(report+"\n",encoding="utf8")
        print(report)
