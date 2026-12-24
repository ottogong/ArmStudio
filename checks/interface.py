"""Headless desktop regression. All data lives under one temporary directory."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest
from studio.interface_resources import catalog, text
from studio.project import Project
from studio.ui import MainWindow


def window(project, app):
    w = MainWindow(project)
    w.physics_timer.stop()
    w.display_timer.stop()
    w.resize(1200, 740)
    w.show()
    app.processEvents()
    return w


def check(app, root):
    project = Project.open(ROOT/"examples"/"bench").save_as(root/"保存")
    w = window(project, app)
    ui = w.interface
    commands = ui.commands
    assert not set(commands.items)-set(catalog())
    assert commands.conflict({}) is None
    assert commands.items["project.save"].default == "Ctrl+S"
    assert commands.items["editor.project_sources"].default == "Ctrl+P"
    assert commands.items["editor.run"].default == "F5"
    assert commands.items["workspace.commands"].default == "Ctrl+K"
    assert commands.items["scene.undo_block_sync"].action is w._block_sync_action
    assert not commands.trigger("scene.undo_block_sync")
    assert not commands.trigger("hardware.stop")
    assert not commands.trigger("editor.run")
    assert commands.items["simulation.step"].action in w.workspace.bar.actions()
    assert text("finder.count", "unknown", count=8).startswith("8")
    assert text("no.such.key", "en") == "no.such.key"
    assert ui.set_shortcut("simulation.step", "Ctrl+K")
    assert ui.set_shortcut("simulation.step", "F5")
    for key in ("A", "Ctrl+C", "Left", "Ctrl+Shift+Tab", "Ctrl+K, Ctrl+J", "Alt+F4"):
        assert ui.set_shortcut("simulation.step", key), key
    assert commands.trigger("settings.preferences")
    prefs = ui.preferences
    prefs.query.setText("simulation.step")
    assert prefs.tree.topLevelItemCount() == 1
    prefs.sequence.setKeySequence(G.QKeySequence("Ctrl+Shift+J"))
    prefs.buttons["apply"].click()
    prefs.close()
    w.activateWindow()
    app.processEvents()
    assert commands.current("simulation.step") == "Ctrl+Shift+J"
    before = w.session.clock
    QTest.keyClick(w, C.Qt.Key_J, C.Qt.ControlModifier | C.Qt.ShiftModifier)
    assert w.session.clock == before + w.session.dt
    assert ui.set_shortcut("workspace.commands", "Ctrl+Shift+K") == ""
    assert "Ctrl+Shift+K" in w.workspace.search.text()
    QTest.keyClick(w, C.Qt.Key_K, C.Qt.ControlModifier | C.Qt.ShiftModifier)
    finder = w.workspace.finder
    assert finder and finder.isVisible()
    finder.query.setText("simulation.step")
    assert finder.results.topLevelItemCount() == 1
    before = w.session.clock
    finder.choose()
    app.processEvents()
    assert w.session.clock == before + w.session.dt
    assert ui.set_shortcut("editor.save", "Ctrl+Alt+J") == ""
    w.workspace.select("program")
    app.processEvents()
    editor = w.workbenches["editor"]
    assert commands.items["editor.run"].action is editor.actions["run"]
    assert editor.actions["save"].shortcut().toString() == "Ctrl+Alt+J"
    assert not commands.items["project.save"].action.shortcut().toString()
    editor.code.insertPlainText("# 保存\nprint('项目结构')\n")
    content = editor.code.toPlainText()
    cursor = editor.code.textCursor().position()
    source = project.root / "scripts" / "example_interface.py"
    source.parent.mkdir(exist_ok=True)
    source.write_text("import time\ntime.sleep(15)\n", encoding="utf-8")
    w.run_script(source)
    observer = w.show_tool("hardware_feedback")
    observer.tabs.setCurrentIndex(1)
    observer.record.click()
    capture = observer.capture
    panel = w.show_tool("hardware")
    assert panel.device.currentData() == "mock"
    assert commands.trigger("hardware.connect")
    for _ in range(100):
        if w.hardware.status()["state"] == "connected":
            break
        QTest.qWait(10)
    connection = w.hardware.status()["connection_id"]
    assert connection and not w.hardware.status()["enabled"]
    process = w.runner.process
    session, generation, clock = w.session, w.session.reset_generation, w.session.clock
    with patch.object(w.hardware, "connect", side_effect=AssertionError("reconnected")), \
            patch.object(w.hardware, "disconnect", side_effect=AssertionError("disconnected")), \
            patch.object(w, "_switch", side_effect=AssertionError("reloaded")):
        for lang, scheme in (("en","dark"), ("zh","light"), ("en","dark")):
            ui.set_language(lang)
            ui.set_theme(scheme)
            app.processEvents()
            assert ui.language == lang and ui.theme == scheme
            assert w.session is session and w.project is project
            assert w.session.reset_generation == generation and w.session.clock == clock
            assert editor.code.document().isModified() and editor.code.toPlainText() == content
            assert editor.code.textCursor().position() == cursor
            assert w.runner.process is process and process.is_alive()
            assert w.hardware.status()["connection_id"] == connection
            assert not w.hardware.status()["enabled"]
            assert panel.language.currentData() == lang and observer.capture is capture
            assert observer.metric_box.currentText() == text("feedback.angle", lang)
            assert editor.actions["run"].text() == text("editor.run", lang)
            assert w.viewport.tools.button.text() == text("ui.angle", lang)
    assert w.menuBar().actions()[0].text() == "&Project"
    assert "Save" in commands.items["project.save"].action.text()
    assert "Ctrl+Shift+K" in w.workspace.search.text()
    assert "dark" == w.property("uiTheme")
    w.runner.stop()
    w.hardware.close()
    editor.code.document().setModified(False)
    w.close()
    app.processEvents()
    fresh = window(project, app)
    ui = fresh.interface
    assert (ui.language, ui.theme) == ("en", "dark")
    assert ui.commands.current("editor.save") == "Ctrl+Alt+J"
    assert ui.commands.current("workspace.commands") == "Ctrl+Shift+K"
    with patch("studio.interface.atomic_write", side_effect=PermissionError("ro")):
        assert ui.set_shortcut("simulation.step", "F8")
        ui.set_theme("light")
    assert ui.theme == "dark" and ui.commands.current("simulation.step") == "Ctrl+Shift+J"
    assert ui.reset_shortcuts() == ""
    assert ui.commands.current("workspace.commands") == "Ctrl+K"
    ui.set_language("zh")
    ui.set_theme("light")
    fresh.close()
    assert json.loads((root/"settings"/"interface.json").read_text())["shortcuts"] == {}
    print("PASS", len(commands.items), "commands, key dispatch, persistence, unsaved text, live script, mock and recording")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, patch("serial.Serial", side_effect=AssertionError("serial")):
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(Path(tmp)/"settings")
        check(W.QApplication([]), Path(tmp))
