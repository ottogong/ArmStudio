"""Verify the real Tools menu, goal input, cancellation, execution and same-project rebuild."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.control import Session
from studio.project import Project
from studio.ui import MainWindow


def wait(test,note,limit=30):
    start=monotonic()
    while not test():
        if monotonic()-start>limit:raise AssertionError(note)
        QTest.qWait(10)
        sleep(.002)


def exercise(folder):
    p=Project.open(ROOT/"examples/xy_obstacle").save_as(folder/"xy")
    host=MainWindow(p)
    host.show()
    host.findChild(G.QAction,"action_planning").trigger()
    w=host.workbenches["planning"]
    wait(w.isVisible,"找不到规划窗口")
    assert w.targets()==dict(x=.15,y=0.)
    goal_x=w.table.cellWidget(0,2)
    goal_x.setValue(160)
    w.line_button.click()
    wait(lambda:w.worker is None,"超限检查未完成")
    assert w.result.code=="limit" and "150" in w.detail.text() and not w.execute.isEnabled()
    goal_x.setValue(150)
    QTest.mouseClick(w.line_button,C.Qt.MouseButton.LeftButton)
    wait(lambda:w.worker is None,"直线检查未完成")
    assert w.result.code=="blocked" and "barrier" in w.contacts.text() and not w.execute.isEnabled()
    assert w.grab().save(str(ROOT/"evidence/planning-line-blocked.png"))
    # With Y fixed no path can pass the wall. Exercise real cancel and an explicit budget.
    y=w.table.item(1,0)
    y.setCheckState(C.Qt.CheckState.Unchecked)
    w.budget.setValue(190000)
    w.search_button.click()
    w.abort.click()
    wait(lambda:w.worker is None,"取消未完成")
    assert w.result.code=="cancelled"
    w.budget.setValue(700)
    w.search_button.click()
    wait(lambda:w.worker is None,"次数检验未结束")
    assert w.result.code=="budget" and not w.execute.isEnabled()
    y.setCheckState(C.Qt.CheckState.Checked)
    w.budget.setValue(18000)
    w.search_button.click()
    wait(lambda:w.worker is None,"绕行搜索未结束")
    assert w.result.code=="detour" and w.execute.isEnabled()
    # Simulated source changes after planning must be visible to a normal user.
    host.session.set_target("x",.025)
    w.execute.click()
    assert w.execution is None and "命令已变化" in w.detail.text()
    host.session.reset()
    w.search_button.click()
    wait(lambda:w.worker is None,"未重新生成路径")
    assert w.grab().save(str(ROOT/"evidence/planning-detour.png"))
    w.execute.click()
    assert w.execution and not w.execution.done
    wait(lambda:w.execution.done,"显式仿真执行未结束",40)
    assert not w.execution.contacts and "实际物理步" in w.detail.text()
    assert w.grab().save(str(ROOT/"evidence/planning-executed.png"))
    steps=w.execution.steps
    host.session.reset()
    w.refresh.click()
    w.search_button.click()
    wait(lambda:w.worker is None,"替换测试未生成路径")
    previous=w.scene
    host._switch(p,Session(p))
    if w.isVisible():
        wait(lambda:w.bound is host.session,"规划窗口仍持有旧场景")
        assert w.scene is None and not w.execute.isEnabled()
    assert previous.stale(host.session)
    host.close()
    return dict(tool_menu=True,direct_collision_visible=True,detour=True,user_cancel=True,budget_visible=True,
                stale_command_visible=True,explicit_execution_and_monitoring=True,actual_steps=steps,
                invalidated_on_same_project_rebuild=True)


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp:
        report=exercise(Path(tmp))
    data=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/planning-window.json").write_text(data+"\n",encoding="utf8")
    print(data)
