"""实际 Qt 分组、选时、导出 CSV，兼容缺力的旧记录。"""
import csv
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6 import QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from plot_pixels import check_curves, configure_font
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_contacts import DEMO


def run(temp):
    owner=MainWindow(Project.open(ROOT/"examples/bench").save_as(temp/"project"))
    owner.show()
    lab=owner.show_tool("runs")
    lab.findChild(G.QAction,"runContactForces").trigger()
    window=lab.contact_window
    next(b for b in window.findChildren(W.QPushButton) if b.text()=="R2 双指夹运").click()
    await_condition(lambda:window.report is not None,"未载入真实 R2 接触组")
    assert (window.target.currentText(),window.left.currentText(),window.right.currentText())==("cube","left_pad","right_pad")
    index=min(range(len(window.report.points)),key=lambda i:abs(window.report.points[i]["t"]-4.396))
    window.slider.setValue(index)
    text=window.summary.text()
    assert "两组均有正压力" in text and "4.396 s" in text and "25.605" in text
    window.raise_()
    QTest.qWait(75)
    check_curves(window.plot,2)
    assert window.grab().save(str(ROOT/"evidence/contact-force-window.png"))
    window.field.setCurrentText("本次接触滑移估计")
    csv_file=temp/"force.csv"
    with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(csv_file),"CSV (*.csv)")):
        window.save.click()
    with csv_file.open(encoding="utf-8-sig",newline="") as f:
        rows=list(csv.DictReader(f))
    assert len(rows)==290
    window.pose.click()
    replay=owner.workbenches["replay"]
    await_condition(lambda:replay.replay is not None and abs(replay.time_s-4.396)<1e-7,"三维未定位同一采样")
    replay.close()
    window.left.setCurrentText("left_pad, table")
    window.apply.click()
    await_condition(lambda:window.report is not None,"多几何分组未完成")
    assert window.report.groups[0]==("left_pad","table")
    window.load(DEMO.with_name("transfer.jsonl"))
    await_condition(lambda:window.report is not None,"旧记录未完成")
    window.slider.setValue(index)
    assert "接触力字段" in window.status.text() and "法向 —" in window.summary.text()
    window.resize(570,440)
    QTest.qWait(40)
    assert window.plot.width()>=280
    window.close()
    owner.close()
    QTest.qWait(50)
    return dict(sample_time_s=4.396,csv_rows=len(rows),multi_geom_group=True,replay_at_original_time=True,
                legacy_force_shown_missing=True,small_window=True)


if __name__=="__main__":
    app=W.QApplication([])
    configure_font(app)
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as folder:
        report=run(Path(folder))
    text=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/contact-force-window.json").write_text(text+"\n",encoding="utf8")
    print(text)
