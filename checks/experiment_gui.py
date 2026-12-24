"""Live desktop regression using only isolated copies and offline examples."""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6 import QtGui as G, QtWidgets as W
from studio import experiments
from studio.experiment_preview import Preview
from studio.project import Project
from studio.region_layout import PRESETS
from studio.ui import MainWindow


def soak(app, host, window, script, seconds, wait, stats_path):
    """Keep a real worker active while changing pages and appearance repeatedly."""
    from headless_soak import resources
    window.new.click()
    form = window.config
    form.template.setCurrentIndex(form.template.findData("minimal"))
    form.apply_template()
    form.script.setText(str(script))
    form.params.setPlainText("score = 1")
    form.workers.setValue(1)
    form.count.setValue(min(9999, seconds*40+100))
    wait(lambda: window.start.isEnabled() and window.total == form.count.value())
    window.start.click()
    wait(lambda: window.runner and window.runner.completed)
    session = host.session
    start = monotonic()
    previous = start
    visits = 0
    longest = 0.
    samples = []
    while monotonic()-start < seconds:
        now = monotonic()
        longest = max(longest, now-previous)
        previous = now
        assert window.runner and window.runner.is_alive(), window.log.toPlainText()
        if now-start >= visits*2:
            page = (window.summary, window.cases, window.charts, window.log)[visits % 4]
            window.tabs.setCurrentWidget(page)
            if visits % 4 == 0:
                host.interface.set_language("en" if visits % 8 else "zh")
                host.interface.set_theme("dark" if visits % 8 else "light")
                host._transport("step")
                samples.append(dict(at_s=round(now-start, 2), done=window.runner.completed,
                                    **(resources() if os.name == "nt" else {})))
            visits += 1
        app.processEvents()
        sleep(.012)
    window.stop.click()
    wait(lambda: window.runner is None and not window.busy)
    assert window.view.stats["completed"] > 0 and window.view.stats["unsuccessful"] == 0
    assert host.session is session and window.view.meta["status"] == "cancelled"
    result = dict(requested_s=seconds, duration_s=round(monotonic()-start, 2), page_visits=visits,
                  completed=window.view.stats["completed"], max_poll_gap_ms=round(longest*1000, 1),
                  disk_bytes=sum(f.stat().st_size for f in window.view.root.rglob("*") if f.is_file()),
                  gui_process=samples)
    if stats_path:
        stats_path.parent.mkdir(parents=True, exist_ok=True)
        stats_path.write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    print("PASS soak", result)


def exercise(app, tmp, output, seconds, stats_path):
    if app.platformName() == "offscreen":
        for filename in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "consola.ttf"):
            G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+filename)
        if output:
            from studio.experiment_movie import _film_font
            app.setFont(G.QFont(_film_font(app), 9))
    project = Project.open(ROOT/"examples"/"bench").save_as(tmp/"desk")
    source_manifest = (project.root/"project.json").read_bytes()
    host = MainWindow(project)
    host.physics_timer.stop()
    host.display_timer.stop()
    host.resize(1280, 920)
    host.show()
    app.processEvents()
    session = host.session
    host.workspace.select("layout")
    host.workspace.board.load(PRESETS["批量实验"])
    app.processEvents()
    window = host.workbenches["experiments"]
    assert host.workspace.board.tools.owns("experiments", window)
    config, cases = window.config, window.cases
    snapshots = []

    def wait(predicate, timeout=35):
        deadline = monotonic() + timeout
        while True:
            app.processEvents()
            if predicate():
                return
            if monotonic() > deadline:
                raise AssertionError((window.status.text(), window.log.toPlainText(),
                                      window.runner and window.runner.error, tuple(window.tasks)))
            sleep(.012)

    def capture(name):
        app.processEvents()
        if output:
            output.mkdir(parents=True, exist_ok=True)
            target = output / f"experiments-{name}.png"
            assert host.grab().save(str(target))
            snapshots.append(target.name)

    def template(name):
        window.new.click()
        config.template.setCurrentIndex(config.template.findData(name))
        config.use_template.click()

    def ready(total):
        wait(lambda: window.start.isEnabled() and window.total == total)
        assert config.name.text() and config.script.text()

    def done(expected):
        wait(lambda: not window.busy and window.runner is None)
        assert window.view and window.view.meta["status"] == "completed", window.log.toPlainText()
        assert window.view.stats["completed"] == expected, window.view.stats

    def case_at(mode):
        window.tabs.setCurrentWidget(cases)
        cases.mode.setCurrentIndex(cases.mode.findData(mode))
        wait(lambda: "page" not in window.tasks and "details" not in window.tasks and cases.selected is not None)

    def report():
        window.export.click()
        wait(lambda: not window.busy)
        assert window.report and "<svg" in window.report.read_text(encoding="utf8"), window.log.toPlainText()
        bundle = window.report.parent
        assert (bundle/"results.csv").is_file() and (bundle/"results.jsonl").is_file()
        return json.loads((bundle/"summary.json").read_bytes())

    try:
        ready(20)
        capture("setup")
        # A fixture slow enough to test pause/resume and interruption deterministically.
        folder = tmp/"fixtures"
        folder.mkdir()
        slow = folder/"slow.py"
        slow.write_text("from time import sleep\n"
                        "def run(arm, case):\n"
                        "    sleep(.025)\n"
                        "    return {'success': True, 'score': case.params['score']}\n", encoding="utf8")
        template("minimal")
        config.name.setText("暂停与续跑")
        config.script.setText(str(slow))
        config.params.setPlainText("score = 0:1:0.5")
        config.count.setValue(16)
        config.workers.setValue(1)
        config.seeds.setPlainText("1 = 777")
        config.seed.clear()
        ready(48)
        window.save.click()
        wait(lambda: window.view and not window.busy)
        first = window.view.root
        assert isinstance(window.view.meta["seed"], int)
        assert not list(experiments.results(first))
        window.start.click()
        wait(lambda: window.runner and window.runner.completed >= 1)
        window.pause.click()
        wait(lambda: window.runner and window.runner.status == "paused")
        paused = window.runner.completed
        assert paused < 48
        host._transport("step")
        assert host.session is session and session.clock == session.dt
        host.interface.set_language("en")
        host.interface.set_theme("dark")
        assert "TCP" in host.pose_text.text() and "已暂停" not in host.clock_text.text()
        assert host.session is session and session.clock == session.dt
        assert paused == window.runner.completed and window.start.text() in ("Start", "Run remaining")
        with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.No):
            assert not window.close() and window.runner.is_alive()
        window.resume.click()
        wait(lambda: window.runner and window.runner.completed > paused)
        window.stop.click()
        wait(lambda: not window.busy and not window.runner)
        assert window.view.meta["status"] == "cancelled"
        assert 0 < window.view.stats["completed"] < 48
        from studio.experiments.storage import patch_meta
        patch_meta(first, status="running")
        with (first/"results.jsonl").open("ab") as stream:
            stream.write(b'{"status":')
        window.open_folder(first)
        wait(lambda: not window.busy and window.start.isEnabled())
        assert window.view.meta["status"] == "interrupted"
        window.start.click()
        done(48)
        rows = list(experiments.results(first))
        assert len({r["key"] for r in rows}) == 48
        assert all(r["seed"] == 777 for r in rows if r["case_id"] == "00001")
        print("PASS save, running desktop, pause, close veto, cancel, resume and seeds")

        template("search")
        config.count.setValue(16)
        config.workers.setValue(2)
        ready(128)
        window.start.click()
        done(128)
        search = window.view.root
        window.tabs.setCurrentWidget(window.charts)
        chart = window.charts
        assert len(chart.rows) == 128 and chart.kind.count() >= 7
        chart.metric_box.setCurrentIndex(chart.metric_box.findData("expanded"))
        chart.kind.setCurrentIndex(chart.kind.findData("box"))
        capture("charts")
        case_at("all")
        assert cases.table.topLevelItemCount() == 100 and cases.next.isEnabled()
        assert cases.preview.isEnabled()
        cases.preview.click()
        wait(lambda: window.findChild(Preview) is not None)
        window.findChild(Preview).close()
        cases.next.click()
        wait(lambda: cases.page == 2)
        assert cases.table.topLevelItemCount() == 28
        host.interface.set_theme("light")
        host.interface.set_language("zh")
        window.copy.click()
        ready(128)
        config.count.setValue(2)
        ready(16)
        window.start.click()
        done(16)
        assert window.view.root != search
        assert window.summary.table.topLevelItem(0).text(0) == "search_time"
        window.tabs.setCurrentWidget(window.history)
        wait(lambda: len(window.history.items) >= 3)
        idx = next(i for i, (root, _) in enumerate(window.history.items) if root == search)
        window.history.table.setCurrentItem(window.history.table.topLevelItem(idx))
        window.history.compare.click()
        wait(lambda: not window.busy and window.reference)
        assert window.reference.root == search
        assert report()["paired"]["matched"] == 16
        print("PASS 128 trials, paging, charts, copy, history and paired offline export")

        template("minimal")
        config.count.setValue(12)
        ready(24)
        window.start.click()
        done(24)
        origin = window.view.root
        capture("summary")
        case_at("failed")
        assert not cases.selected["success"] and not cases.preview.isEnabled()
        old = cases.selected
        cases.tags.setText("边界, 待回归")
        cases.note.setText("检查阈值")
        cases.favorite.setChecked(True)
        cases.regression.setChecked(True)
        cases.save.click()
        wait(lambda: cases.suite.isEnabled() and not window.tasks)
        case_at("regression")
        assert cases.table.topLevelItemCount() == 1 and cases.selected["key"] == old["key"]
        assert experiments.annotations(origin)[old["key"]]["tags"] == ["边界", "待回归"]
        cases.replay.click()
        done(1)
        wait(lambda: cases.selected)
        assert cases.selected["inputs"] == old["inputs"] and not cases.selected["success"]
        assert window.reference.root == origin and str(old["seed"]) in cases.before.toPlainText()
        fixed = folder/"repaired.py"
        fixed.write_text("def run(arm, case):\n    return max(case.params['threshold'], case.inputs['value'])\n",
                         encoding="utf8")
        window.open_folder(origin)
        done(24)
        case_at("favorite")
        with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(fixed), "")):
            cases.suite_new.click()
        done(1)
        wait(lambda: cases.selected)
        assert cases.selected["success"] and cases.selected["inputs"] == old["inputs"]
        assert "低于及格线" in cases.before.toPlainText()
        capture("replay")
        assert report()["paired"]["improved"] == 1
        window.copy.click()
        ready(1)
        assert "冻结" in window.notice.text()
        window.start.click()
        done(1)
        assert next(experiments.results(window.view.root))["inputs"] == old["inputs"]
        print("PASS failure detail, annotation, original replay, replacement regression and comparison")

        template("reach")
        config.count.setValue(1)
        config.workers.setValue(1)
        ready(2)
        window.start.click()
        done(2)
        case_at("all")
        assert cases.preview.isEnabled()
        cases.preview.click()
        wait(lambda: window.findChild(Preview) is not None)
        preview = window.findChild(Preview)
        assert preview.scene is not session
        preview.close()
        assert host.session is session and session.clock == session.dt
        assert source_manifest == (project.root/"project.json").read_bytes()
        assert window.close()
        app.processEvents()
        again = host.show_tool("experiments")
        again.open_folder(origin)
        wait(lambda: not again.busy and again.view and again.view.stats["completed"] == 24)
        print(f"PASS independent scene, reopen · Qt {again.devicePixelRatioF():g}× · screenshots {snapshots}")
        if seconds:
            soak(app, host, again, slow, seconds, wait, stats_path)
    finally:
        with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Yes):
            host.close()
        app.processEvents()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--soak-seconds", type=int, default=0)
    parser.add_argument("--stats", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp, patch("serial.Serial", side_effect=AssertionError("serial")):
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(Path(tmp)/"settings")
        exercise(W.QApplication([]), Path(tmp), args.screenshots, args.soak_seconds, args.stats)
