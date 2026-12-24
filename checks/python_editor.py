"""Real Qt/LSP workflow in a disposable project. No connection to a device or user code."""

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop import await_condition
from studio.editor_intelligence import point, position
from studio.project import Project, atomic_write
from studio.pytools import refactor
from studio.ui import MainWindow

ROOT = Path(__file__).resolve().parents[1]


def transactions(root):
    first, second = root / "first.py", root / "second.py"
    source = "def axis():\n    return 2\n"
    first.write_bytes(b"\xef\xbb\xbf" + source.replace("\n", "\r\n").encode())
    second.write_text(source, encoding="utf8")
    original = {p: p.read_bytes() for p in (first, second)}
    plan, _ = refactor.prepare(
        root, {p: (source, source.replace("axis", "stage")) for p in original}, "axis", "stage"
    )
    assert plan[0].after.startswith(b"\xef\xbb\xbf") and plan[0].after.count(b"\r\n") == 2

    def fail_second(path, content):
        if path == second:
            raise OSError("test second write failure")
        atomic_write(path, content)

    try:
        refactor.apply(root, plan, write=fail_second)
        raise AssertionError("failure not detected")
    except OSError as exc:
        assert "second write" in str(exc)
    assert all(p.read_bytes() == raw for p, raw in original.items())
    second.write_bytes(b"external = 5\n")
    try:
        refactor.apply(root, plan)
        raise AssertionError("stale preview")
    except ValueError:
        pass
    assert second.read_bytes() == b"external = 5\n" and first.read_bytes() == original[first]
    assert not refactor.valid_name("pass")


def check(tmp, images):
    app = W.QApplication.instance() or W.QApplication([])
    if os.name == "nt":
        G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts/msyh.ttc"))
    project = Project.open(ROOT / "examples/Arm500_R2").save_as(tmp / "demo")
    scripts = project.root / "scripts"
    scripts.mkdir(exist_ok=True)
    helper, main, other = (scripts / f"{name}.py" for name in ("control_axis", "lesson", "extra"))
    definition = 'def motion(alpha: float) -> float:\n    """测试关节角。"""\n    return alpha*2\n'
    program = 'from control_axis import motion\nprint("🤖", motion(2))\n# motion\n'
    helper.write_bytes(definition.encode())
    main.write_bytes(program.replace("\n", "\r\n").encode())
    other.write_bytes(b"from control_axis import motion\r\nmotion(3)\r\n")
    original = {p: p.read_bytes() for p in (main, helper, other)}
    manifest = (project.root / "project.json").read_bytes()
    host = MainWindow(project)
    host.show()
    e = host.show_tool("editor", floating=True)
    e.resize(1000, 635)
    field = e.code
    intel = e.intelligence

    def focus(line, col):
        e.activateWindow()
        field.setFocus()
        cursor = field.textCursor()
        cursor.setPosition(position(cursor.document(), line, col))
        field.setTextCursor(cursor)
        app.processEvents()
        assert point(field.textCursor()) == (line, col)

    def done(action):
        await_condition(lambda: action not in intel.jobs, action + " timeout", 35)
        app.processEvents()

    def snap(widget, name):
        if images:
            images.mkdir(exist_ok=True, parents=True)
            assert widget.grab().save(str(images / f"python_{name}.png"))

    def decide(action, answer, change=None):
        seen = []
        timer = C.QTimer(interval=18)

        def click():
            dialog = app.activeModalWidget()
            if dialog and dialog.objectName() == "pythonReview":
                timer.stop()
                seen.append(dialog.findChild(W.QPlainTextEdit).toPlainText())
                if change:
                    change()
                if action == "rename" and answer:
                    snap(dialog, "diff")
                dialog.accept() if answer else dialog.reject()

        timer.timeout.connect(click)
        timer.start()
        try:
            with patch.object(W.QInputDialog, "getText", return_value=("velocity", True)):
                intel.actions[action].trigger()
                done(action)
        finally:
            timer.stop()
        assert seen and "extra.py" in seen[0] and "velocity" in seen[0], e.statusBar().currentMessage()

    try:
        e.open_path(helper, module=True)
        field.setPlainText("# 只在编辑器\n" + definition)
        field.document().setModified(True)
        e.open_path(main, module=True)
        field.setPlainText(program + "unknown_name\n")
        field.document().setModified(True)
        focus(4, 5)
        await_condition(lambda: any(r["code"] == "F821" for r in intel.rows), "missing lint", 25)
        assert intel.rows[-1]["line"] == 4 and field.extraSelections()
        snap(e, "issues")
        intel.invoke("diagnostics")
        done("diagnostics")
        assert intel.popup
        items = intel.popup.findChild(W.QListWidget)
        items.itemActivated.emit(items.item(0))
        assert point(field.textCursor()) == (4, 0)
        field.setPlainText(program)
        focus(4, 0)
        QTest.keyClicks(field, "mot")
        aid = field.api_completion
        popup = aid.suggestions.popup()
        await_condition(
            lambda: popup.isVisible() and intel.pending_completion, "automatic completion", 25
        )
        assert any(aid.model.item(i).data(C.Qt.UserRole) == "motion" for i in range(aid.model.rowCount()))
        QTest.keyClick(popup, C.Qt.Key_Escape)
        field.setPlainText(program + "motX")
        focus(4, 3)
        QTest.keyClick(field, C.Qt.Key_Space, C.Qt.ControlModifier)
        done("complete")
        choices = [aid.model.item(i).data(C.Qt.UserRole) for i in range(aid.model.rowCount())]
        assert "motion" in choices and popup.isVisible(), (choices, e.statusBar().currentMessage())
        popup.setCurrentIndex(aid.suggestions.completionModel().index(choices.index("motion"), 0))
        QTest.keyClick(popup, C.Qt.Key_Return)
        await_condition(lambda: field.toPlainText() == program + "motion", "suffix not replaced")
        assert main.read_bytes() == original[main]
        field.setPlainText(program)
        focus(2, 14)
        QTest.keyClick(field, C.Qt.Key_I, C.Qt.ControlModifier)
        done("hover")
        assert intel.popup, e.statusBar().currentMessage()
        hint = intel.popup.findChild(W.QPlainTextEdit).toPlainText()
        assert "motion" in hint and "float" in hint, hint
        intel.popup.close()
        focus(2, 14)
        QTest.keyClick(field, C.Qt.Key_F12, C.Qt.ShiftModifier)
        done("references")
        assert intel.popup, e.statusBar().currentMessage()
        count = intel.popup.findChild(W.QListWidget).count()
        assert count >= 5, count
        intel.popup.close()
        focus(2, 14)
        QTest.keyClick(field, C.Qt.Key_F12)
        done("definition")
        assert e.path == helper and point(field.textCursor()) == (2, 4), (
            e.path,
            point(field.textCursor()),
            e.statusBar().currentMessage(),
        )
        assert helper.read_bytes() == original[helper]
        raw = 'print("🤖",  1)\ndef first():\n    return 3\ndef second():\n    return 4'
        field.setPlainText(raw)
        e.set_breakpoints({3: "i", 5: "j"})
        intel.invoke("format")
        done("format")
        assert field.breakpoint_spec() == {5: "i", 9: "j"}
        field.undo()
        assert field.toPlainText() == raw and field.breakpoint_spec() == {3: "i", 5: "j"}
        field.redo()
        assert field.breakpoint_spec() == {5: "i", 9: "j"}
        field.setPlainText(definition)
        field.document().setModified(False)
        e.tabs.setCurrentIndex(e.tabs.find(main))
        field.setPlainText("# references removed in draft only")
        field.document().setModified(True)
        e.tabs.setCurrentIndex(e.tabs.find(helper))
        focus(1, 6)
        with patch.object(
            W.QInputDialog, "getText", side_effect=AssertionError("dirty tab accepted")
        ) as ask:
            intel.invoke("rename")
            assert not ask.called and main.name in e.statusBar().currentMessage()
        e.tabs.setCurrentIndex(e.tabs.find(main))
        field.setPlainText(program)
        field.document().setModified(False)
        e.tabs.setCurrentIndex(e.tabs.find(helper))
        main.write_bytes(original[main] + b"# external\n")
        with patch.object(W.QInputDialog, "getText") as ask:
            intel.invoke("rename")
            assert not ask.called and main.name in e.statusBar().currentMessage()
        main.write_bytes(original[main])
        e.set_breakpoints({3: "alpha > 0"})
        focus(3, 8)
        intel.invoke("format")
        done("format")
        assert "alpha * 2" in field.toPlainText() and field.breakpoint_spec() == {3: "alpha > 0"}
        field.undo()
        assert field.toPlainText() == definition and not field.document().isModified()
        assert field.breakpoint_spec() == {3: "alpha > 0"}
        field.redo()
        assert "alpha * 2" in field.toPlainText() and field.breakpoint_spec() == {3: "alpha > 0"}
        field.undo()
        assert field.breakpoint_spec() == {3: "alpha > 0"}
        focus(1, 6)
        decide("rename", False)
        assert all(p.read_bytes() == raw for p, raw in original.items())
        decide("rename", True, lambda: other.write_bytes(b"# concurrently changed\n"))
        assert other.read_bytes() == b"# concurrently changed\n" and main.read_bytes() == original[main]
        assert helper.read_bytes() == original[helper] and not intel.last_undo
        other.write_bytes(original[other])
        decide("rename", True)
        for p, raw in original.items():
            assert p.read_bytes() == raw.replace(b"motion", b"velocity").replace(
                b"# velocity", b"# motion"
            ), p
        assert all(not p.document.isModified() for p in e.tabs.pages())
        assert "velocity" in field.toPlainText() and field.breakpoint_spec() == {3: "alpha > 0"}
        decide("undo_symbol", True)
        assert all(p.read_bytes() == raw for p, raw in original.items()) and not intel.last_undo
        assert (
            field.toPlainText() == definition and (project.root / "project.json").read_bytes() == manifest
        )
        host.interface.set_language("en")
        assert intel.actions["definition"].text() == "Go to definition"
        host.interface.set_language("zh")
        assert intel.menu.title() == "代码"
        intel.invoke("python_tools")
        assert host.workbenches["python_tools"].script.text().endswith(helper.name)
        assert (project.root / "project.json").read_bytes() == manifest
        mirror = intel.backend.service.workspace.mirror
        # Qt can destroy a dock after the interpreter has closed its executor.
        intel.pool.shutdown(wait=True)
        intel.environment_changed()
        await_condition(lambda: not mirror.exists(), "LSP mirror retained")
        return dict(
            language=intel.status,
            references=count,
            diagnostics=True,
            hover=True,
            draft_definition=True,
            draft_completion=True,
            format_undo=True,
            rename_files=3,
            cancelled=True,
            undo_group=True,
            stale_blocked=True,
            rollback=True,
            hidden_reference_blocked=True,
            environment_cleanup=True,
            manifest_unchanged=True,
        )
    finally:
        for page in e.tabs.pages():
            page.document.setModified(False)
        host.close()
        app.processEvents()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    with TemporaryDirectory() as tmp:
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(Path(tmp) / "settings")
        transactions(Path(tmp))
        print(json.dumps(check(Path(tmp), args.screenshots), ensure_ascii=False))
