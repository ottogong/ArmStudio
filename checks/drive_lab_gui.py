"""Exercise the dockable drive lab against saved examples only."""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from time import monotonic, sleep
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest
from studio import drivelab
from studio.drive_lab_results import CHANNELS, METRICS
from studio.drive_lab_plot import _visible
from studio.project import Project
from studio.region_layout import PRESETS
from studio.ui import MainWindow


def exercise(app, tmp, destination):
    for name in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "consola.ttf"):
        G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+name)
    from studio.experiment_movie import _film_font
    app.setFont(G.QFont(_film_font(app), 9))
    project = Project.open(ROOT/"examples"/"bench").save_as(tmp/"desk")
    manifest = (project.root/"project.json").read_bytes()
    host = MainWindow(project)
    host.physics_timer.stop()
    host.display_timer.stop()
    host.resize(1280, 920)
    host.show()
    app.processEvents()
    session, clock = host.session, host.session.clock
    host.workspace.select("layout")
    host.workspace.board.load(PRESETS["传动与控制实验室"])
    app.processEvents()
    window = host.workbenches["drive_lab"]
    assert host.workspace.board.tools.owns("drive_lab", window)
    form, results = window.form, window.results

    def wait(condition=lambda: not window.busy, timeout=18):
        limit = monotonic()+timeout
        while monotonic() < limit:
            app.processEvents()
            if condition():
                app.processEvents()
                return
            sleep(.012)
        raise AssertionError(window.status.text())

    def capture(name):
        app.processEvents()
        picture = window.grab()
        assert picture.width() > 300 and not picture.isNull()
        if destination:
            destination.mkdir(parents=True, exist_ok=True)
            assert picture.save(str(destination/("drive_lab_"+name+".png")))

    def choose(combo, value):
        index = combo.findData(value)
        assert index >= 0
        combo.setCurrentIndex(index)
        wait()

    def run():
        assert window.run.isEnabled(), window.status.text()
        window.run.click()
        assert window.busy and window.stop.isEnabled(), window.status.text()
        wait()
        assert window.status_key == "done", window.status.text()
        assert results.result["config"] == window.config() and not window.warning.isVisible()
        return results.result

    def open_file(button, path):
        with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(path), "")):
            button.click()
        wait()

    try:
        wait()
        assert window.config()["axis"] == "J1"
        assert set(form.sources) == set(form.fields) == set(drivelab.FIELDS)
        baseline = run()
        assert set(baseline["modes"]) == set(drivelab.MODES)
        assert results.table.topLevelItemCount() == len(METRICS)
        capture("traces")
        for channel in CHANNELS:
            choose(results.channel, channel)
            assert len(results.timeline.series) == 3
            assert not results.timeline.grab().isNull()
        choose(results.channel, "position")
        plot = results.timeline
        start, end = plot.area.topLeft().toPoint()+C.QPoint(7, 10), plot.area.center().toPoint()
        QTest.mousePress(plot, C.Qt.LeftButton, pos=start)
        QTest.mouseMove(plot, end)
        QTest.mouseRelease(plot, C.Qt.LeftButton, pos=end)
        app.processEvents()
        assert plot.span and plot.high < plot.x[-1]
        QTest.mouseDClick(plot, C.Qt.LeftButton, pos=end)
        assert not plot.span
        spikes = [0.]*100000
        spikes[512:514] = [1., -1.]
        assert {512, 513}.issubset(_visible(spikes, 0, len(spikes), 330))
        form.fields["kp"].setText("nan")
        window.run.click()
        assert not window.busy and not window.status_key and window.warning.isVisible()
        assert results.result is baseline
        print("PASS offline dock, six trace channels, zoom, extrema and invalid values")

        window.example.click()
        wait()
        result = run()
        results.setCurrentIndex(2)
        choose(results.fit_source, "dynamic")
        fit = results.identification()
        assert fit["ok"] and fit["r2"] > .99 and results.use.isEnabled(), fit
        host.interface.set_language("en")
        host.interface.set_theme("dark")
        assert window.run.text() == "Run comparison" and results.result is result
        form.setCurrentIndex(2)
        capture("fit")
        results.use.click()
        assert window.config()["shaper"] == "ZVD" and window.config()["frequency"] == fit["frequency_hz"]
        assert window.config()["sources"]["frequency"] == "estimate"
        csv_file = ROOT/"examples"/"drive_lab"/"ringdown.csv"
        open_file(results.import_csv, csv_file)
        fit = results.identification()
        assert fit["ok"] and abs(fit["frequency_hz"]-8.) < .01 and abs(fit["damping_ratio"]-.05) < .001
        assert "Synthetic" in results.fit_source.currentText()
        flat = tmp/"flat.csv"
        flat.write_text("t,position\n"+"".join(f"{n*.01},0\n" for n in range(120)), encoding="utf8")
        open_file(results.import_csv, flat)
        assert not results.identification()["ok"] and not results.use.isEnabled()
        open_file(results.import_csv, csv_file)
        host.interface.set_theme("light")
        host.interface.set_language("zh")
        assert "合成" in results.fit_source.currentText()
        results.use.click()
        results.setCurrentIndex(1)
        form.note.setPlainText("测试备注 · Preserve <J1> & units\n第二行")
        choose(form.sources["stiffness"], "theory")
        shaped = run()
        assert shaped["reference"]["motion_end"] > result["reference"]["motion_end"]
        capture("spectrum")
        print("PASS simulated and synthetic fits, rejected flat trace, shaping and appearance switches")

        settings = tmp/"drive.json"
        with patch.object(W.QFileDialog, "getSaveFileName", return_value=(str(settings), "")):
            window.store.click()
        wait()
        cfg = drivelab.load_config(settings)
        assert cfg == shaped["config"]
        window.reset.click()
        window.axis.setCurrentText("J2")
        assert window.warning.isVisible()
        with patch.object(W.QFileDialog, "getExistingDirectory", return_value=str(tmp/"reports")):
            window.save.click()
        wait()
        report = next((tmp/"reports").glob("*/report.html")).parent
        assert drivelab.load_config(report/"config.json") == cfg
        assert (report/"spectrum.csv").is_file() and (report/"traces.csv").is_file()
        assert json.loads((report/"result.json").read_text(encoding="utf8")) == shaped
        open_file(window.load, settings)
        assert window.axis.currentText() == "J1" and window.config() == cfg
        window.scan.click()
        batch = host.workbenches["experiments"]
        wait(lambda: batch.total == 4 and not batch.busy)
        assert batch.config.template.currentData() == "drive" and batch.runner is None
        base = next(line for line in batch.config.params.toPlainText().splitlines() if line.startswith("base = "))
        assert json.loads(base.partition("=")[2]) == [cfg]
        batch.start.click()
        wait(lambda: batch.view and not batch.runner and not batch.busy and batch.view.stats["completed"]==4)
        from studio import experiments
        rows = list(experiments.results(batch.view.root))
        assert len(rows)==4 and all(r["status"] in ("success","failure") for r in rows)
        assert all(r["inputs"]["noise_seed"] == cfg["seed"] for r in rows)
        assert all("vibration_rms" in r["metrics"] for r in rows)
        assert batch.close()
        print("PASS configuration round trip, snapshot export, and four-point scan draft")

        choose(window.model, "xyz")
        assert window.config()["kind"] == "slide" and form.units["noise"].text() == "m"
        current = window.config()
        open_file(window.load, settings)
        assert not window.status_key and window.config() == current
        choose(form.profile, "chirp")
        window.run.click()
        assert not window.busy and not window.status_key
        choose(form.profile, "reverse")
        results.setCurrentIndex(0)
        assert run()["config"]["axis"] == "X"
        choose(window.model, "saved")
        assert window.project == project.root
        saved = run()
        assert saved["config"]["axis"] == "shoulder"
        assert session is host.session and session.clock == clock
        assert manifest == (project.root/"project.json").read_bytes()
        print("PASS slide units, mismatch, one-sided chirp rejection, reversal and isolated saved model")

        started, stopped = Event(), Event()
        main = get_ident()

        def delayed(project, config, *, cancel):
            assert get_ident() != main
            started.set()
            limit = monotonic()+5
            while not cancel() and monotonic() < limit:
                sleep(.005)
            assert cancel()
            stopped.set()
            raise InterruptedError()

        with patch.object(drivelab, "compare", side_effect=delayed):
            window.run.click()
            wait(started.is_set)
            assert not window.form.isEnabled() and not window.save.isEnabled()
            window.stop.click()
            wait()
            assert stopped.is_set() and window.status_key == "cancelled" and results.result is saved
            started.clear()
            stopped.clear()
            window.run.click()
            wait(started.is_set)
            assert window.close()
            wait(stopped.is_set)
        window = host.show_tool("drive_lab", floating=True)
        form, results = window.form, window.results
        wait()
        window.resize(540, 740)
        app.processEvents()
        assert window.split.orientation() == C.Qt.Vertical
        run()
        assert window.close()
        print(f"PASS background cancellation, close, reopen and narrow layout · Qt {host.devicePixelRatioF():g}×")
    finally:
        with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Yes):
            host.close()
        app.processEvents()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", "--output", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as directory, patch("serial.Serial", side_effect=AssertionError("serial")):
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(Path(directory)/"settings")
        exercise(W.QApplication([]), Path(directory), args.screenshots)
