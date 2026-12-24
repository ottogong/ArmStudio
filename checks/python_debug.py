"""Offline watch expression, multi-file stepping and paused worker regressions."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.debug_expressions import ExpressionError, evaluate, validate_watches
from studio.script_debug import watch_values

ROOT = Path(__file__).resolve().parents[1]


def expressions():
    calls = []

    class Trap:
        def trap(self, *args):
            calls.append("unexpected")
            raise RuntimeError

        __getattr__ = __repr__ = __eq__ = __bool__ = __getitem__ = __index__ = __add__ = trap

        def __hash__(self):
            calls.append("collision")
            return hash("x")

    class EvilNumber(int):
        __lt__ = __add__ = __repr__ = __bool__ = Trap.trap

    item, custom = Trap(), EvilNumber(9)
    data = {item: 3}
    calls.clear()
    frame = sys._getframe()
    points = [{"x": 3}, {"x": 9}]
    huge = 2**10000
    # These objects are accessed by name through the suspended frame.
    assert frame.f_locals["points"] is points and frame.f_locals["huge"] is huge
    assert frame.f_locals["custom"] is custom and frame.f_locals["data"] is data
    assert evaluate('points[-1]["x"] % 4 + 1', frame) == 2
    assert evaluate('0 < points[0]["x"] <= 3 and not False', frame, condition=True)
    assert evaluate("True or missing", frame)
    assert evaluate("False and 1/0", frame) is False
    bad = ['item.call()', 'False and item()', 'item.attr', '__import__("os")', '__builtins__',
           'lambda: 1', '[a for a in points]', 'points[:1]', 'x := 5', '()',
           "2**1000000000", "2 << 15", "(x := 1)", "1e999", '"a"*99999999999',
           "1 + " * 25 + "1", "x" * 193, "x\n", "1 # comment\n", "1/0",
           "item[0]", 'data["x"]', "item == 0", "item + 1", "item or 1", "item", "points",
           "custom", "custom < 0", "custom + 1", "huge - 1", "points[3]"]
    for source in bad:
        try:
            evaluate(source, frame, condition=True)
        except ExpressionError:
            pass
        else:
            raise AssertionError(source)
    assert watch_values(frame, ("item", "custom")) == [{"value": "<Trap>"}, {"value": "<EvilNumber>"}]
    assert watch_values(frame, ("huge",))[0]["value"] == "<int 10001 bits>"
    assert watch_values(frame, ("unknown", "item[1]", "3/0")) == [
        {"error": "name"}, {"error": "index"}, {"error": "zero"}]
    try:
        validate_watches(["x"] * 13)
    except ExpressionError as exc:
        assert exc.code == "count"
    else:
        raise AssertionError("watch count limit")
    assert calls == [], calls
    return len(bad)


MAIN = """from debug_utils import read
outer = 101
for i in range(6):
    result = read(i)
print("done", result)
"""
HELPER = """bias = 20
def read(i):
    point = {"x": i + bias}
    return point["x"] * 2
"""


def desktop(tmp):
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from PySide6.QtTest import QTest
    from desktop import await_condition
    from studio.debug_tools import ExpressionDialog
    from studio.project import Project
    from studio.ui import MainWindow

    app = W.QApplication.instance() or W.QApplication([])
    p = Project.open(ROOT / "examples/bench").save_as(tmp / "debug")
    helper = p.root / "scripts" / "debug_utils.py"
    main = p.root / "scripts" / "debug_main.py"
    helper.write_text(HELPER, encoding="utf8")
    main.write_text(MAIN, encoding="utf8")
    host = MainWindow(p)
    host.show()
    editor = host.show_tool("editor")
    tools = editor.debug_tools
    editor.open_path(helper, module=True)
    editor.activateWindow()
    editor.code.setFocus()
    QTest.qWait(80)

    def key(k):
        view = editor.sources.stack.currentWidget()
        editor.raise_()
        editor.activateWindow()
        view.setFocus()
        QTest.qWait(30)
        QTest.keyClick(view, k)

    def paused(i):
        def check():
            info = host.runner.debug_pause
            return (info and Path(info["file"]) == helper and info["line"] == 4
                    and info["locals"]["i"] == str(i)
                    and editor.sources.helper and editor.sources.helper.paused_line == 4)
        await_condition(lambda: check() or not host.runner.active or host.runner.debug_pause, f"expected conditional stop at i={i}", 20)
        if not check():
            raise AssertionError((editor.project_breakpoints(), host.runner.debug_pause, editor.output.toPlainText(),
                                  editor.path, editor.project_sources.target(), editor.isActiveWindow()))
        return host.runner.debug_pause

    def watched(value):
        await_condition(lambda: value in tools.results.toPlainText(), f"missing {value}", 6)

    def change_in_dialog(value):
        def edit():
            dialog = W.QApplication.activeModalWidget()
            if dialog is None:
                return
            if dialog.multiple:
                dialog.field.setPlainText(value)
            else:
                dialog.field.setText(value)
            dialog.accept()
        C.QTimer.singleShot(0, edit)

    try:
        invalid = ExpressionDialog(tools, "invalid", (), multiple=True)
        invalid.field.setPlainText("i\nprint(i)")
        invalid.accept()
        assert invalid.error.text() and not invalid.result()
        invalid.setParent(None)
        invalid.deleteLater()
        editor.code.setTextCursor(G.QTextCursor(editor.code.document().findBlockByNumber(3)))
        change_in_dialog('i % 2 == 0 and point["x"] > 20')
        tools.condition.trigger()
        assert editor.breakpoints() == [4]
        # A line edit followed by a tab switch must keep the condition attached to the cursor.
        editor.code.setTextCursor(G.QTextCursor(editor.code.document()))
        editor.code.insertPlainText("# comment\n")
        assert editor.code.breakpoint_spec()[5].startswith("i %")
        editor.open_path(main)
        editor.open_path(helper, module=True)
        assert editor.code.breakpoint_spec()[5].startswith("i %")
        editor.code.undo()
        assert editor.code.breakpoint_spec()[4].startswith("i %")
        editor.open_path(main)
        change_in_dialog('i\npoint["x"] - bias\nouter\nmissing')
        tools.watch.trigger()
        assert len(tools.expressions) == 4
        key(C.Qt.Key.Key_F5)
        first = paused(2)
        assert len(first["stack"]) == 2 and first["condition_error"] is None
        frozen = host.session.clock
        watched('point["x"] - bias = 2')
        assert "missing  —" in tools.results.toPlainText()
        editor.resize(740, 380)
        QTest.qWait(50)
        editor.debug_scroll.ensureWidgetVisible(tools.results, 0, 0)
        assert tools.results.isVisible() and tools.results.height() >= 60
        assert editor.layout_tools.menu.actions().count(tools.menu.menuAction()) == 1
        host.interface.set_language("en")
        assert "Debug" in tools.menu.title() and "Name not found" in tools.results.toPlainText()
        host.interface.set_language("zh")
        editor.sources.frames.setCurrentIndex(1)
        watched("outer = 101")
        for index in (0, 1, 0, 1, 0):
            editor.sources.frames.setCurrentIndex(index)
        watched("i = 2")
        assert "outer = 101" not in tools.results.toPlainText()
        tools.set_watches(['point["x"]', '1 / (i - 2)'])
        watched('point["x"] = 22')
        assert "1 / (i - 2)  — " in tools.results.toPlainText()
        assert host.session.clock == frozen and host.runner.debug_pause is first
        editor.toggle_breakpoint(4, "missing == 2")
        key(C.Qt.Key.Key_F5)
        assert paused(3)["condition_error"] == "name"
        assert tools.notice.isVisible()
        editor.toggle_breakpoint(4, "i == 5")
        tools.set_watches(["i + 2"])
        # Resume immediately with a watch still pending. The reply must not leak into the next stop.
        assert host.runner._watch_sent is not None
        editor.actions["run"].trigger()
        assert host.runner._resume_after_watch is not None
        paused(5)
        assert host.runner._resume_after_watch is None
        watched("i + 2 = 7")
        tools.set_watches([])
        assert not tools.results.isVisible()
        key(C.Qt.Key.Key_F9)
        assert not editor.project_breakpoints()
        key(C.Qt.Key.Key_F5)
        await_condition(lambda: not host.runner.active and not editor.code.isReadOnly(), "script did not finish")
        assert "done 50" in editor.output.toPlainText()
        events = [json.loads(line) for line in host.runner.last_record.read_text("utf8").splitlines()]
        stops = [e for e in events if e.get("event") == "debug_pause"]
        assert len(stops) == 3 and all("condition" not in e and "watch_results" not in e for e in stops)
        editor.toggle_breakpoint(4, "i == 0")
        tools.set_watches(["i"])
        key(C.Qt.Key.Key_F5)
        await_condition(lambda: host.runner.debug_pause is not None, "failed to pause for abort")
        host._transport("stop")
        assert not host.runner.active and host.runner._watch_sent is None
        assert main.read_text("utf8") == MAIN and helper.read_text("utf8") == HELPER
        return dict(helper_stops=[2, 3, 5], frame_switches=True, watch_during_pause=True,
                    inline_error=True, stop_pending=True, preserved_source=True, compact=True, languages=True)
    finally:
        if host.runner.active:
            host._transport("stop")
        for page in editor.tabs.pages():
            page.document.setModified(False)
        host.close()
        app.processEvents()


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(Path(folder) / "settings")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        print(json.dumps(dict(rejected=expressions(), **desktop(Path(folder))), indent=2))
