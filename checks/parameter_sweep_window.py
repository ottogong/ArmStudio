"""真实窗口启动参数扫描、查看两种复位结构、打开 A/B、取消并重开实验。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.parameter_sweep_ui import DEMO
from studio.project import Project
from studio.ui import MainWindow


def choose_pair(w):
    w.table.clearSelection()
    for row in (0,1):
        w.table.selectionModel().select(w.table.model().index(row,0),
            C.QItemSelectionModel.SelectionFlag.Select|C.QItemSelectionModel.SelectionFlag.Rows)
    assert w.pair.isEnabled()
    w.pair.click()
    comp=w.parent().comparison
    targets=tuple((w.path.parent/w.result["trials"][i]["log"]).resolve() for i in (0,1))
    await_condition(lambda:comp.result is not None and comp.result.paths==targets,"未载入指定两次试验")
    assert comp.result.signal=="joint:"+w.result["metric"]
    assert comp.result.segments==tuple(w.result["trials"][i]["metrics"]["segment"] for i in (0,1))
    return comp


def run(folder):
    p=Project.open(ROOT/"examples/bench").save_as(folder/"project")
    extra="scripts/drive_camera.py"
    (p.root/extra).write_text(
        "arm.set_target('shoulder',.12)\narm.wait(.15)\n"
        "image=arm.capture('overhead')['bgr']\narm.show_image('frame',image)\n",encoding="utf8")
    owner=MainWindow(p)
    owner.show()
    live_q=owner.session.engine.data.qpos.copy()
    lab=owner.show_tool("runs")
    lab.findChild(G.QAction,"runParameterSweep").trigger()
    w=lab.sweep
    assert w is not None
    w.demo.click()
    assert w.path==DEMO and len(w.result["trials"])==3
    comp=choose_pair(w)
    assert comp.result.segments==(1,1)
    comp.close()
    w.raise_()
    assert w.script.findData(extra)<0
    with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(p.root/extra),"Python (*.py)")):
        w.pick_script.click()
    assert w.script.currentData()==extra
    w.parameter.setCurrentIndex(w.parameter.findData("kp:shoulder"))
    w.values.setText("18, 4")
    w.start.click()
    await_condition(lambda:w.task is None,"窗口未完成两次独立试跑",40)
    assert w.result["status"]=="completed",w.description.text()
    assert all((w.path.parent/"images"/f"trial-{i:03d}"/"last-preview.png").is_file() for i in (1,2))
    comp=choose_pair(w)
    assert comp.result.segments==(0,0)
    comp.open_demo()
    await_condition(lambda:comp.result is not None and comp.result.paths[0].name=="bench-kp18.jsonl",
                    "旧增益样例未正常载入")
    assert comp.result.signal=="joint:shoulder" and comp.result.segments==(0,0)
    comp.close()
    w.script.setCurrentIndex(w.script.findData("scripts/03_push.py"))
    w.values.setText("18, 4, 9")
    w.show_result(DEMO)
    w.raise_()
    w.table.clearSelection()
    for i in (0,1):
        w.table.selectionModel().select(w.table.model().index(i,0),
            C.QItemSelectionModel.SelectionFlag.Select|C.QItemSelectionModel.SelectionFlag.Rows)
    QTest.qWait(100)
    assert w.grab().save(str(ROOT/"evidence/parameter-sweep-window.png"))
    assert owner.session.clock==0 and (owner.session.engine.data.qpos==live_q).all()
    w.resize(620,440)
    QTest.qWait(50)
    assert w.table.isVisible() and w.table.width()>300
    w.start.click()
    assert w.task
    w.stop.click()
    await_condition(lambda:w.task is None,"取消未结束工作线程",20)
    assert owner.session.clock==0
    # 单次启动如果在第一次快照写入前中止，任务会明确报告取消；之后仍可打开已有结果。
    w.demo.click()
    assert w.result["status"]=="completed"
    w.close()
    owner.close()
    QTest.qWait(50)
    return dict(physical_gui=True,reset_segment_selected=1,ordinary_segment_selected=0,
                two_sweep_trials=True,unlisted_project_script=True,captured_image_each_trial=True,
                original_ab_demo_default_shoulder=True,
                cancel_reopen=True,live_state_unchanged=True)


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as temp:
        report=run(Path(temp))
    out=json.dumps(report,indent=2,ensure_ascii=False)
    (ROOT/"evidence/parameter-sweep-window.json").write_text(out+"\n",encoding="utf8")
    print(out)
