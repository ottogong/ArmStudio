"""Desktop checks for isolated CPython tooling and a locally built, dependency-free wheel."""
import argparse
from base64 import urlsafe_b64encode
from hashlib import sha256
import os
from pathlib import Path
import py_compile
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from studio.project import Project
from studio.python_tools import PythonTools
from studio.pytools import environment, runner
from studio.region_layout import PRESETS
from studio.ui import MainWindow

ROOT = Path(__file__).resolve().parents[1]


def wheel(directory):
    info = "armstudio_probe-1.2.3.dist-info"
    contents = {
        "armstudio_probe.py": b"message='offline wheel works'\n",
        info+"/METADATA": b"Metadata-Version: 2.1\nName: armstudio-probe\nVersion: 1.2.3\n\n",
        info+"/WHEEL": b"Wheel-Version: 1.0\nGenerator: check\nRoot-Is-Purelib: true\nTag: py3-none-any\n\n",
    }
    path = directory/"armstudio_probe-1.2.3-py3-none-any.whl"
    lines = []
    with ZipFile(path, "w") as archive:
        for name, payload in contents.items():
            archive.writestr(name, payload)
            digest = urlsafe_b64encode(sha256(payload).digest()).decode().rstrip("=")
            lines.append(f"{name},sha256={digest},{len(payload)}")
        archive.writestr(info+"/RECORD", "\n".join(lines+[info+"/RECORD,,\n"]))
    return path


def rejected(method, *args, **kwargs):
    try:
        method(*args, **kwargs)
    except (ValueError, OSError):
        return
    raise AssertionError(f"Unexpected acceptance: {method}")


def check_child_stopped(pid):
    if os.name == "nt":
        import ctypes as ct
        from ctypes import wintypes as wt
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        kernel.OpenProcess.restype = wt.HANDLE
        kernel.CloseHandle.argtypes = [wt.HANDLE]
        kernel.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
        handle = kernel.OpenProcess(0x100000, False, pid)
        if handle:
            try:
                assert kernel.WaitForSingleObject(handle, 2000) == 0
            finally:
                kernel.CloseHandle(handle)
        else:
            assert ct.get_last_error() == 87
    elif sys.platform.startswith("linux"):
        state = Path(f"/proc/{pid}/stat")
        if state.is_file():
            assert state.read_text().split(") ")[-1].startswith("Z")


def exercise(app, tmp, output):
    for font in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "consola.ttf"):
        G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+font)
    from studio.experiment_movie import _film_font
    app.setFont(G.QFont(_film_font(app), 9))
    project = Project.open(ROOT/"examples"/"bench").save_as(tmp/"本机 示例")
    root = project.root
    original = (root/"project.json").read_bytes()
    tests = root/"tests"
    tests.mkdir(exist_ok=True)
    (tests/"test_example.py").write_text(
        "import unittest\nclass Probe(unittest.TestCase):\n"
        "    def test_pass(self): self.assertTrue(True)\n"
        "    def test_failure(self): self.fail('deliberate failure')\n"
        "    def test_skip(self): self.skipTest('example')\n", encoding="utf8")
    program = root/"work.py"
    program.write_text("import sys\nimport armstudio_probe\n"
                       "def calculate(n):return sum(range(n))\n"
                       "print(sys.executable, armstudio_probe.message, calculate(1000))\n", encoding="utf8")
    slow = root/"slow.py"
    slow.write_text("import time, subprocess, sys\n"
                    "p = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(30)'], "
                    "creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))\n"
                    "print(p.pid, flush=True)\ntime.sleep(30)\n", encoding="utf8")
    outside = tmp/"outside.py"
    outside.write_text("raise RuntimeError('outside')\n")
    app_python = environment.active(root)
    assert not environment.managed(root, app_python) and environment.interpreter_for(root) is None
    rejected(runner.Task, root, "run", script="../outside.py")
    rejected(runner.Task, root, "discover", directory=tmp)
    rejected(runner.Task, root, "install", package="armstudio-probe")
    rejected(runner.Task, root, "uninstall", package="armstudio-probe")
    rejected(environment.executable, outside)
    rejected(environment.package_request, "install", "--target=somewhere")
    rejected(environment.package_request, "install", "test; echo")
    rejected(environment.package_request, "uninstall", "pip")
    rejected(environment.package_request, "install", None)
    assert environment.package_request("install", "package==1.2.3") == "package==1.2.3"
    interrupted = runner.start(root, "create")
    interrupted.cancel()
    interrupted.join(12)
    assert interrupted.status == "cancelled" and not interrupted.is_alive()
    assert not list((tmp/"settings"/"python-tools"/"envs").iterdir())
    assert environment.interpreter_for(root) is None
    host = MainWindow(project)
    host.physics_timer.stop()
    host.display_timer.stop()
    host.resize(1240, 910)
    host.show()
    app.processEvents()
    session = host.session
    clock = session.clock
    host.workspace.select("layout")
    host.workspace.board.load(PRESETS["Python 工程工具"])
    app.processEvents()
    ui = host.workbenches["python_tools"]
    assert host.workspace.board.tools.owns("python_tools", ui)
    calls = []

    def wait(until, timeout=70):
        deadline = monotonic()+timeout
        while monotonic() < deadline:
            app.processEvents()
            if until():
                app.processEvents()
                return
            sleep(.01)
        raise AssertionError((ui.status.text(), ui.log.toPlainText()[-2000:]))

    def click(button, status="success"):
        assert button.isEnabled(), button.text()
        button.click()
        assert ui.task is not None, ui.status.text()
        calls.append(ui.task)
        wait(lambda: ui.task is None)
        assert ui.last.status == status, (ui.status.text(), ui.log.toPlainText()[-2000:])
        return ui.last

    def capture(label):
        app.processEvents()
        pixmap = ui.grab()
        assert not pixmap.isNull()
        if output:
            output.mkdir(exist_ok=True, parents=True)
            assert pixmap.save(str(output/("python_tools_"+label+".png")))

    def item(table, name):
        for i in range(table.topLevelItemCount()):
            row = table.topLevelItem(i)
            if name == row.text(0):
                return row
        raise AssertionError(name)

    try:
        assert not ui.install.isEnabled() and not ui.uninstall.isEnabled()
        ui.tabs.setCurrentIndex(2)
        with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.No):
            ui.create.click()
        assert ui.task is None and environment.interpreter_for(root) is None
        with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Yes):
            click(ui.create)
        managed = environment.interpreter_for(root)
        assert managed and managed.is_relative_to(tmp) and managed != app_python
        assert environment.managed(root, managed)
        assert not environment.managed(ROOT/"examples"/"bench", managed)
        click(ui.refresh)
        assert item(ui.packages, "pip")
        local = wheel(tmp)
        with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(local), "")):
            ui.wheel.click()
        with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.No):
            ui.install.click()
        assert ui.task is None
        # A second instance changes the same project's managed selection while
        # this window is showing the install target. Never install into its venv.
        another = runner.start(root, "create")
        calls.append(another)
        wait(lambda: not another.is_alive())
        alternate = environment.active(root)
        assert another.status == "success" and alternate != managed and environment.managed(root, alternate)
        environment.select(root, managed)
        assert ui.path.text() == str(managed)
        stale_list = runner.Task(root, "packages", python=managed)
        stale_list.status = "success"
        stale_list.result = {"packages": [["stale-list", "1.0"]]}

        def switch_while_confirming(*args):
            assert str(managed) in args[2]
            environment.select(root, alternate)
            return W.QMessageBox.Yes

        with patch.object(W.QMessageBox, "question", side_effect=switch_while_confirming), \
                patch.object(runner.Task, "start") as launch:
            ui.install.click()
            assert not launch.called and ui.task is None
        assert ui.path.text() == str(alternate) and ui.job_error == ui.t("interpreter_changed")
        rejected(ui.present, stale_list)
        assert ui.packages.topLevelItemCount() == 0
        rejected(runner.Task, root, "install", package=local, python=managed)
        environment.select(root, managed)
        ui.refresh_environment()

        # A disappeared external interpreter would otherwise silently run the
        # script in the application interpreter. Block and refresh instead.
        ui.select_script(program)
        with patch.object(environment, "interpreter_for", return_value=None), \
                patch.object(runner.Task, "start") as launch:
            ui.run.click()
            assert not launch.called and ui.task is None
        assert ui.path.text() == str(app_python) and ui.job_error == ui.t("interpreter_changed")
        ui.tabs.setCurrentIndex(2)
        ui.refresh_environment()
        assert ui.path.text() == str(managed)
        print("PASS stale package confirmation and missing interpreter blocked before launch")

        with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Yes):
            click(ui.install)
        assert item(ui.packages, "armstudio-probe").text(1) == "1.2.3"
        capture("environment")
        print("PASS read-only defaults, path checks, local venv and offline wheel install")

        ui.select_script(program)
        click(ui.run)
        assert "offline wheel works 499500" in ui.log.toPlainText()
        assert str(managed) in ui.log.toPlainText()
        click(ui.profile)
        assert item(ui.functions, "calculate").text(1) == "1"
        assert ui.functions.topLevelItemCount() > 5
        assert not item(ui.functions, "calculate").isHidden()
        assert any(ui.functions.topLevelItem(i).isHidden() for i in range(ui.functions.topLevelItemCount()))
        ui.local_functions.click()
        assert all(not ui.functions.topLevelItem(i).isHidden() for i in range(ui.functions.topLevelItemCount()))
        ui.local_functions.click()
        host.interface.set_language("en")
        host.interface.set_theme("dark")
        assert ui.profile.text() == "Profile"
        assert ui.functions.headerItem().text(4) == "Cumulative ms"
        values = [float(ui.functions.topLevelItem(i).text(4)) for i in range(ui.functions.topLevelItemCount())]
        assert values == sorted(values, reverse=True)
        capture("profile")
        ui.tabs.setCurrentIndex(1)
        click(ui.discover)
        assert ui.cases.topLevelItemCount() == 3
        ui.cases.setCurrentItem(item(ui.cases, "test_example.Probe.test_pass"))
        assert click(ui.one).result["count"] == 1
        assert ui.cases.topLevelItemCount() == 3
        assert item(ui.cases, "test_example.Probe.test_pass").text(1) == "Passed"
        assert item(ui.cases, "test_example.Probe.test_failure").text(1) == "Not run"
        assert click(ui.all, "failed").result["count"] == 3
        assert "deliberate failure" in ui.log.toPlainText()
        assert item(ui.cases, "test_example.Probe.test_skip").text(1) == "Skipped"
        host.interface.set_language("zh")
        host.interface.set_theme("light")
        assert item(ui.cases, "test_example.Probe.test_failure").text(1) == "断言失败"
        capture("tests")
        # -B alone can still import a stale .pyc for a same-size, same-second edit.
        stale = tests/"test_cached.py"
        before = "import unittest\nclass Cached(unittest.TestCase):\n    def test_value(self): self.assertEqual(1,1)\n"
        stale.write_text(before, encoding="utf8")
        stamp = stale.stat().st_mtime_ns
        bytecode = tests/"__pycache__"/f"{stale.stem}.{sys.implementation.cache_tag}.pyc"
        py_compile.compile(str(stale), cfile=str(bytecode), doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        stale.write_text(before.replace("1,1", "1,0"), encoding="utf8")
        os.utime(stale, ns=(stamp, stamp))
        # Run under a matching CPython version to make the timestamp cache relevant.
        result = click(ui.all, "failed")
        assert ["test_cached.Cached.test_value","fail"] in result.result["tests"]
        stale.unlink()
        load_error = tests/"test_import_error.py"
        load_error.write_text("raise ImportError('missing fixture')\n", encoding="utf8")
        click(ui.discover, "failed")
        assert "missing fixture" in ui.log.toPlainText() and ui.cases.topLevelItemCount() == 0
        load_error.unlink()
        verbose = root/"verbose.py"
        verbose.write_text("print('a'*300000)\nprint('last line')\n", encoding="utf8")
        ui.select_script(verbose)
        noisy = click(ui.run)
        assert len(noisy.log) <= runner.LIMIT and noisy.log.rstrip().endswith("last line")
        print("PASS script isolation, sortable cProfile statistics, discovery, individual and full unittest runs")

        ui.select_script(slow)
        ui.timeout.setValue(2)
        timed = click(ui.run, "timeout")
        check_child_stopped(int(timed.log.strip()))
        ui.timeout.setValue(45)
        ui.run.click()
        active = ui.task
        calls.append(active)
        wait(lambda: active.log.strip())
        assert not ui.tabs.isEnabled() and ui.stop.isEnabled()
        ui.stop.click()
        wait(lambda: ui.task is None)
        assert active.status == "cancelled"
        check_child_stopped(int(active.log.strip()))
        ui.tabs.setCurrentIndex(2)
        ui.packages.setCurrentItem(item(ui.packages, "armstudio-probe"))
        with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Yes):
            removed = click(ui.uninstall)
        assert all(name != "armstudio-probe" for name, _ in removed.result["packages"])
        with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(app_python), "")):
            click(ui.probe)
        assert not ui.install.isEnabled() and environment.interpreter_for(root) == app_python
        assert not environment.managed(root, app_python)
        ui.select_script(slow)
        ui.run.click()
        closing = ui.task
        calls.append(closing)
        wait(lambda: closing.log.strip())
        assert ui.close()
        wait(lambda: not closing.is_alive())
        assert closing.status == "cancelled"
        check_child_stopped(int(closing.log.strip()))
        # Direct deletion is a separate Qt path from close() and reject().
        discarded = PythonTools(host)
        discarded.select_script(slow)
        discarded.run.click()
        deleting = discarded.task
        calls.append(deleting)
        wait(lambda: deleting.log.strip())
        discarded.deleteLater()
        C.QCoreApplication.sendPostedEvents(None, C.QEvent.DeferredDelete)
        wait(lambda: not deleting.is_alive(), timeout=7)
        assert deleting.status == "cancelled"
        check_child_stopped(int(deleting.log.strip()))
        assert all(not task.is_alive() for task in calls)
        assert (root/"project.json").read_bytes() == original
        assert host.session is session and session.clock == clock
        print(f"PASS timeout, stop, close, child cleanup, uninstall and switch to read-only Python · Qt {host.devicePixelRatioF():g}×")
    finally:
        with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.Yes):
            host.close()
        for task in calls:
            task.cancel()
            task.join(4)
        app.processEvents()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as directory, patch("serial.Serial", side_effect=AssertionError("serial")):
        tmp = Path(directory)
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(tmp/"settings")
        exercise(W.QApplication([]), tmp, args.screenshots)
    assert not tmp.exists()
    print("PASS temporary project and environment removed")
