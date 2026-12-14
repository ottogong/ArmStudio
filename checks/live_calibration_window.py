"""在隔离工程中跑真实 Qt、采集进程、求解、保存、采用。以合成帧代替摄像头。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

import numpy as np
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from guided_calibration import render
from studio import live_calibration as live, live_calibration_ui as ui
from studio.project import Project
from studio.vision import read_image
from studio.vision_ui import VisionWindow

DEVICE = (0, "演示相机", True)


def simulated_worker(pipe, device, root):
    class Camera:
        def __init__(self, kind, index):
            assert kind == "usb" and index == device[0]
            self.n, self.pose = 0, -1

        def read(self):
            pose = (self.n // 11) % 18
            if self.pose != pose:
                self.image = render(pose)
                self.pose = pose
            self.n += 1
            return dict(bgr=self.image)

        def close(self):
            pass

    with patch.object(live, "Input", Camera), patch.object(live, "usb_devices", return_value=[DEVICE]), \
         patch.object(live, "monotonic", side_effect=(i * .21 for i in range(10000))):
        live.capture_worker(pipe, device, root)


def wait(d, ready, timeout=30):
    start = monotonic()
    while not ready() and monotonic()-start < timeout:
        QTest.qWait(12)
        sleep(.001)
    assert ready(), (d.state, d.count, d.status.text())


def check(root, snapshots=None):
    project = Project.create(root / "project")
    host = VisionWindow(project)
    previous = (ROOT / "assets/pocket3/intrinsics.json").read_bytes()
    host.install_calibration(previous)
    before = host.settings.read_bytes()

    def apply(path):
        host.install_calibration(path.read_bytes())

    def open_dialog():
        d = ui.GuidedDialog(host, project.root / "images", apply, pocket_only=True)
        d.setAttribute(C.Qt.WidgetAttribute.WA_DontShowOnScreen)
        d.show()
        return d

    with patch.object(ui, "usb_devices", return_value=[]):
        dialog = open_dialog()
        wait(dialog, lambda: dialog.state == "error")
        assert dialog.proc is None and dialog.pause.isEnabled()
        dialog.reject()
    with patch.object(ui, "usb_devices", return_value=[DEVICE]), patch.object(ui, "capture_worker", simulated_worker):
        d = open_dialog()
        try:
            wait(d, lambda: d.count == 1)
            assert "可以换位置" in d.status.text()
            assert d.undo.isEnabled() and d.restart.isEnabled()
            if snapshots:
                d.grab().save(str(snapshots / "first.png"))
            d.pause.click()
            wait(d, lambda: d.state == "paused")
            assert d.count == 1
            d.undo.click()
            wait(d, lambda: d.state == "live" and d.count == 0)
            d.reject()
            assert d.proc is None and host.settings.read_bytes() == before
            assert not list((project.root / "images").glob("calibration_*"))
            d = open_dialog()
            wait(d, lambda: d.state in ("result", "error", "fit_error"), 60)
            assert d.state == "result", d.status.text()
            assert d.count == 18 and d.path.is_file() and d.camera_index == 0
            if snapshots:
                d.grab().save(str(snapshots / "result.png"))
            assert host.settings.read_bytes() == before
            assert len(list(d.path.parent.glob("pose_*.png"))) == 18
            assert np.array_equal(read_image(d.path.parent / "pose_01.png"), render(0))
            data = json.loads(d.path.read_text(encoding="utf-8"))
            assert data["image_size"] == [1920, 1080] and data["holdout_rms_px"] < .35
            with patch.object(d, "apply_calibration", side_effect=OSError("模拟写保护")):
                d.apply.click()
            assert d.isVisible() and host.settings.read_bytes() == before
            d.apply.click()
            assert d.result() == W.QDialog.Accepted and d.proc is None
            assert host.settings.read_bytes() != before
            reopened = VisionWindow(project)
            assert Path(reopened.calibration).read_bytes() == d.path.read_bytes()
            reopened.close()
        finally:
            d.reject()
            host.close()


if __name__ == "__main__":
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as folder:
        check(Path(folder), Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    print("live calibration dialog OK")
