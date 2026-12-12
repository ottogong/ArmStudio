"""通过普通桌面入口实际启动原 SDL 与独立 B125；--native 需要 Windows 前台。"""
import argparse
import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"checks"), str(ROOT)]
from gamepad_pair import foreground
from studio.example_workspace import copy_template, workspace_file
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_pair_launch import DEMO_TAPE, V1, is_v1


def wait(test, timeout=40):
    end = monotonic() + timeout
    while monotonic() < end:
        result = test()
        if result:
            return result
        QTest.qWait(15)
    raise TimeoutError("等待桌面联调状态超时")


def ended(pid):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x100000, False, pid)
    if not handle:
        return ctypes.get_last_error() == 87
    try:
        return kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def open_dialog(host):
    host.findChild(G.QAction, "action_gamepad").trigger()
    pad = host.workbenches["gamepad"]
    next(w for w in pad.findChildren(W.QPushButton) if w.text()=="回看双沙盒手柄记录…").click()
    view = pad.pair_records
    view.findChild(W.QPushButton, "pairLaunch").click()
    return pad, view, view.launcher


def receiver_headers(folder):
    try:
        rows = {}
        for side in ("2d", "3d"):
            with (folder/f"{side}.jsonl").open(encoding="utf8") as stream:
                rows[side] = json.loads(stream.readline())
        return rows
    except (OSError, ValueError):
        return None


def exercise(tmp, native):
    app = W.QApplication.instance()
    project = (copy_template(V1, tmp/"我的 V1 试车") if native else
               copy_template(ROOT/"examples/Arm500_R2", tmp/"当前 R2"))
    host = MainWindow(project)
    host.show()
    try:
        pad, view, launch = open_dialog(host)
        wait(lambda: view.task is None)
        assert launch.use_current == native and is_v1(project) == native
        expected = project.root if native else workspace_file(V1).parent
        report = {"qt_platform": app.platformName(), "scale": launch.devicePixelRatioF(),
                  "source_project": project.root.name, "selected_v1": expected.name}
        launch.seconds.setValue(10)
        if native:
            QTest.qWait(80)
            assert launch.grab().save(str(ROOT/"evidence/pair-launch-dialog.png"))
        if not native:
            launch.mode.setCurrentIndex(launch.mode.findData("take"))
            given = tmp/"自己的动作.pad.json"
            shutil.copyfile(DEMO_TAPE, given)
            with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(given), "")):
                launch.browse.click()
            assert launch.path.text() == str(given)
        launch.start_button.click()
        assert launch.process is not None, launch.status.text()
        first_id = int(wait(launch.process.processId))
        first_control = launch.control.name
        assert launch.output == expected/"runs/pad-compare"
        folder = wait(lambda: next(launch.output.glob("pad-*"), None))
        headers = wait(lambda: receiver_headers(folder))
        if native:
            wait(lambda: foreground(headers["2d"]["pid"]), 5)
        wait(lambda: launch.process is None)
        assert launch.last_record == folder/"paired.csv", launch.status.text()
        wait(lambda: view.task is None and Path(view.source.toolTip()) == launch.last_record)
        result = json.loads((folder/"summary.json").read_bytes())
        assert result["common_frames"] == sum(map(len, view.groups.values())) > 0
        assert result["conflicting_frames"] == 0
        assert all(ended(h["pid"]) for h in headers.values()) and ended(first_id)
        assert not Path(first_control).exists()
        report.update(mode="packaged take" if native else "own .pad.json",
                      receivers={name: dict(pid=h["pid"], unit=h["unit"]) for name, h in headers.items()},
                      common_frames=result["common_frames"], common_active=result["common_active_frames"],
                      auto_opened_exact_run=True, processes_closed=True)
        if native:
            assert result["common_active_frames"] >= 3
            active = [i for i, r in enumerate(view.rows) if r["2d_phase"] == r["3d_phase"] == "active"]
            view.slider.setValue(active[-1])
            assert view.grab().save(str(ROOT/"evidence/pair-launch-result.png"))
        else:
            snapshot = tmp/"外部程序快照.json"
            pad.select_replay(snapshot)
            # Reopen reflects the currently selected input, including a path not created yet.
            view.open_launcher()
            launch.mode.setCurrentIndex(launch.mode.findData("input"))
            assert Path(launch.path.text()) == snapshot
            launch.seconds.setValue(30)
            launch.start_button.click()
            assert launch.process is not None, launch.status.text()
            old = folder
            folder = wait(lambda: next((p for p in launch.output.glob("pad-*") if p != old), None))
            headers = wait(lambda: receiver_headers(folder))
            command = [sys.executable, "-I", "-S", str(ROOT/"studio/gamepad_tape.py"), str(DEMO_TAPE),
                       str(snapshot), "--lead", "4", "--stdio"]
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL) as writer:
                try:
                    wait(lambda: snapshot.is_file())
                    QTest.qWait(1300)
                    launch.stop_button.click()
                    wait(lambda: launch.process is None)
                finally:
                    if writer.poll() is None:
                        writer.communicate(b"stop\n", timeout=5)
            wait(lambda: view.task is None and Path(view.source.toolTip()) == folder/"paired.csv")
            assert all(ended(h["pid"]) for h in headers.values())
            report["external_snapshot"] = dict(automatic_candidate=True, stop_button=True,
                                                paired_frames=sum(map(len, view.groups.values())))
            view.open_launcher()
            launch.mode.setCurrentIndex(launch.mode.findData("demo"))
            previous = set(launch.output.glob("pad-*"))
            launch.start_button.click()
            folder = wait(lambda: next(iter(set(launch.output.glob("pad-*"))-previous), None))
            headers = wait(lambda: receiver_headers(folder))
            wait(lambda: (folder/"input.json").exists())
            QTest.qWait(450)
            QTest.keyClick(launch, C.Qt.Key_Escape)
            assert launch.process is None and not launch.isVisible()
            wait(lambda: view.task is None and Path(view.source.toolTip()) == folder/"paired.csv")
            assert all(ended(h["pid"]) for h in headers.values())
            report["close_launcher_while_receiving"] = True
            view.open_launcher()
            launch.start_button.click()
            first_control = launch.control.name
            first_pid = int(wait(launch.process.processId))
            assert host.close()
            assert launch.process is None and not Path(first_control).exists()
            assert ended(first_pid) and not pad.isVisible() and not view.isVisible()
            report["close_host_during_start"] = True
        return report
    finally:
        host.close()


def check_installed_addon(base):
    base = base.resolve()
    if not (base/"sandbox-addon/launch.py").is_file() or not (base/"runtime/python.exe").is_file():
        raise ValueError("请选择已解压的含二维附包的 ArmStudio 目录")
    with TemporaryDirectory(prefix="联调附包兼容-") as tmp:
        stage = Path(tmp)/"ArmStudio"
        stage.mkdir()
        # Temporary read-only hard links keep the released DLL / SDL sandbox bytes intact.
        def link_file(src, dst):
            try:
                os.link(src, dst)
            except OSError:
                shutil.copyfile(src, dst)
        for rel in ("runtime", "sandbox-addon", "assets", "examples/V1_B125", "examples/Arm500_R2", "examples/bench"):
            shutil.copytree(base/rel, stage/rel, copy_function=link_file,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "runs"))
        shutil.copytree(ROOT/"studio", stage/"studio", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for rel in ("tools/compare_gamepads.py", "checks/gamepad_pair.py", "checks/pair_launch_ui.py"):
            (stage/rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT/rel, stage/rel)
        (stage/"evidence").mkdir()
        subprocess.run([str(stage/"runtime/python.exe"), "-B", "-X", "utf8", str(stage/"checks/pair_launch_ui.py")],
                       cwd=stage, check=True, timeout=120)
        report = json.loads((stage/"evidence/pair-launch-ui.json").read_bytes())
        report["package_exercise"] = "Current source staged with existing portable runtime and real SDL add-on; offscreen"
        report["portable_base_commit"] = json.loads((base/"portable-manifest.json").read_bytes())["application_git_commit"]
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--native", action="store_true")
    mode.add_argument("--addon-base", type=Path, help="以既有包的真实内嵌 Python 和二维附包复核当前源码")
    args = parser.parse_args()
    os.environ["QT_QPA_PLATFORM"] = "windows" if args.native else "offscreen"
    if not args.native:
        os.environ["SDL_VIDEODRIVER"] = "dummy"
    os.environ["QT_SCALE_FACTOR"] = "1.5"
    if args.addon_base:
        report = check_installed_addon(args.addon_base)
        name = "pair-launch-addon.json"
    else:
        with TemporaryDirectory(prefix="双沙盒启动-") as temp:
            tmp = Path(temp)
            os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(tmp/"个人设置")
            app = W.QApplication([])
            app.setQuitOnLastWindowClosed(False)
            report = exercise(tmp, args.native)
        name = "pair-launch-native.json" if args.native else "pair-launch-ui.json"
    dest = ROOT/"evidence"/name
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf8")
    print(json.dumps(report, ensure_ascii=True))
