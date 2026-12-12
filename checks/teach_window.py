"""用工作台的菜单、示教按钮和手柄键盘模式录制动作，再用生成的 Python 重跑。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from desktop import await_condition
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_teach import TeachExportDialog


def exercise(root):
    project = Project.open(APP / "examples/Arm500_R2").save_as(root/"R2")
    window = MainWindow(project)
    window.show()
    W.QApplication.processEvents()
    window.physics_timer.stop()
    session = window.session

    def action(name):
        window.findChild(G.QAction, "action_"+name).trigger()

    action("teach")
    assert session.teach.active
    action("gamepad")
    pad = window.workbenches["gamepad"]
    pad.start_button.click()
    pad.frequency.stop()
    pad.keyboard.setFocus()
    keys = C.Qt.Key
    for key in (keys.Key_Space, keys.Key_D, keys.Key_Down):
        QTest.keyPress(pad.keyboard, key)
    for _ in range(18):
        session.advance(10)
        pad.poll()
    QTest.keyRelease(pad.keyboard, keys.Key_Space)
    session.advance(10)
    pad.poll()
    for key in (keys.Key_D, keys.Key_Down):
        QTest.keyRelease(pad.keyboard, key)
    pad.close()
    session.advance(25)
    action("teach")
    data = session.engine.data
    expected = [np.copy(v) for v in (data.qpos, data.qvel, data.ctrl)]
    stamp = session.clock
    assert session.teach.last_record.is_file() and not session.teach.active
    result = {}
    errors = []

    def generate():
        d = W.QApplication.activeModalWidget()
        try:
            assert isinstance(d, TeachExportDialog)
            await_condition(lambda:d.save.isEnabled(), "未读到示教记录")
            assert d.sections[0]["reproducible"] and d.sections[0]["changes"] > 15
            result["record"] = d.sections[0]
            d.name.setText("gamepad_take")
            assert d.grab().save(str(APP/"evidence/teach-export.png"))
            d.save.click()
            await_condition(lambda:not d.isVisible() or d.save.isEnabled(), "导出未完成")
            assert not d.isVisible(), d.message.text()
        except BaseException as exc:
            errors.append(exc)
            if d:
                d.reject()

    C.QTimer.singleShot(80, generate)
    action("export_teach")
    if errors:
        raise errors[0]
    rel = window.scripts.currentData()
    assert rel == "scripts/gamepad_take.py" and rel in Project.open(project.root).data["scripts"]
    assert "play_targets" in (project.root/rel).read_text(encoding="utf8")
    window.physics_timer.start()
    window.run_btn.click()
    await_condition(lambda:not window.runner.active, "导出的示教程序未结束", seconds=20)
    assert "脚本完成" in window.console.toPlainText(), window.console.toPlainText()
    assert abs(session.clock-stamp) < 1e-10
    result["max_difference"] = {}
    for name, values in zip(("qpos", "qvel", "ctrl"), expected):
        delta = float(np.max(np.abs(getattr(data,name)-values)))
        assert delta == 0, (name, delta)
        result["max_difference"][name] = delta
    result["replayed_sim_seconds"] = stamp
    result["source"] = "Qt keyboard events through the gamepad window; MuJoCo simulation"
    window.close()
    return result


if __name__ == "__main__":
    app = W.QApplication([])
    with TemporaryDirectory(prefix="armstudio-teach-window-") as tmp:
        result = exercise(Path(tmp))
    report = json.dumps(result, ensure_ascii=False, indent=2)
    (APP/"evidence/teach-window.json").write_text(report+"\n", encoding="utf8")
    print(report)
