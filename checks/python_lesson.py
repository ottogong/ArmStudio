"""Exercise the shipped Python lesson in a fresh, disposable teaching project."""

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def lesson(tmp, screenshots):
    from desktop import await_condition
    from PySide6 import QtWidgets as W, QtGui as G
    from studio.ui import MainWindow
    from studio.example_workspace import copy_template
    from studio.pytools.runner import start
    from studio.pytools.language import LanguageService

    app = W.QApplication.instance() or W.QApplication([])
    if os.name == "nt":
        G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts/msyh.ttc"))
    project = copy_template(ROOT / "examples/bench", tmp / "lesson")
    folder = project.root / "scripts" / "python_lab"
    main = folder / "demo.py"
    helper = folder / "step_math.py"
    original = {p: p.read_bytes() for p in folder.glob("*.py")}
    assert len(original) == 3
    with LanguageService(project.root) as service:
        service.sync({main: main.read_text(encoding="utf8")})
        assert not any(service.diagnostics(p) for p in original)
        refs = service.references(main, 2, 25)
        assert {r["path"] for r in refs} == set(original), refs
        assert {r["path"] for r in service.definition(main, 9, 20)} == {helper}

    def run(action, **opts):
        task = start(project.root, action, **opts)
        task.join(40)
        if task.is_alive():
            task.cancel()
            task.join(6)
        assert task.status == "success", (task.log, task.result)
        return task

    suite = run("test", directory=folder)
    assert suite.result["count"] == 4
    profile = run("profile", script=main)
    calls = next(row[3] for row in profile.result["functions"] if row[0] == "nearest_step")
    assert calls == 10803
    host = MainWindow(project)
    host.show()
    editor = host.show_tool("editor", floating=True)
    editor.resize(1110, 690)
    try:
        editor.open_path(helper, module=True)
        line = next(
            i
            for i, text in enumerate(helper.read_text(encoding="utf8").splitlines(), 1)
            if text.strip() == "return snapped"
        )
        editor.set_breakpoints({line: "index == 2 and angle_deg == 4.1"})
        editor.open_path(main)
        editor.debug_tools.set_watches(["index", "angle_deg", "snapped", "snapped - angle_deg"])
        editor.actions["run"].trigger()
        await_condition(
            lambda: host.runner.debug_pause or not host.runner.active, "conditional pause", 25
        )
        state = host.runner.debug_pause
        assert state and state["line"] == line and Path(state["file"]) == helper, (
            editor.output.toPlainText()
        )
        assert len(state["stack"]) >= 3
        await_condition(lambda: "snapped = 4" in editor.debug_tools.results.toPlainText(), "watch result")
        if screenshots:
            app.processEvents()
            screenshots.mkdir(exist_ok=True, parents=True)
            assert editor.grab().save(str(screenshots / "python_lesson.png"))
        editor.actions["run"].trigger()
        await_condition(lambda: not host.runner.active, "F5 lesson", 30)
        for expected in ("1.00°", "0.50°", "0.20°"):
            assert expected in profile.log and expected in editor.output.toPlainText(), (
                profile.log,
                editor.output.toPlainText(),
            )
        assert all(p.read_bytes() == raw for p, raw in original.items())
        return dict(
            tests=suite.result["count"],
            calls=calls,
            reference_files=3,
            paused_line=line,
            frames=len(state["stack"]),
            f5_matches_independent=True,
            unchanged=True,
        )
    finally:
        if host.runner.active:
            host._transport("stop")
        host.close()
        app.processEvents()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    with TemporaryDirectory() as d:
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(Path(d) / "settings")
        print(json.dumps(lesson(Path(d), args.screenshots)))
