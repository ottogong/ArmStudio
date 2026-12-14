"""离线验证桌面视觉向导和旧配置兼容。所有选择都写入临时目录。"""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio import desk_calibration as calibration
from studio.hue_calibration import hue_ranges
from studio.live_calibration_ui import GuidedDialog


def profile(red):
    return dict(version=1, samples=[
        dict(color="R", rgb=[200, 22, 30], h=red, s=225, v=200),
        dict(color="G", rgb=[35, 150, 50], h=64, s=195, v=150),
        dict(color="B", rgb=[18, 61, 215], h=113, s=234, v=215)])


class Stream:
    def __init__(self, path):
        self.path = path
        self.commands = []

    def state(self):
        return C.QProcess.Running

    def write(self, command):
        self.commands.append(command)


class Window(calibration.CalibrationMixin, W.QWidget):
    def __init__(self, usb=True):
        super().__init__()
        self.usb, self.demo, self.proc = usb, False, None
        self.init_calibration()
        self.hue_btn, self.restore_lens = W.QPushButton(), W.QPushButton()
        self.state, self.note, self.hint = W.QLabel(), W.QLabel(), W.QLabel()
        self.desk_hint = "请让四张桌码同时入镜"
        self.update_note()
        self.update_hue_hint()

    def start(self):
        self.demo = False
        self.proc = Stream(self.hue_path)

    def stop(self):
        self.proc = None

    def clear(self):
        self.pending_hues = None


def exercise(folder):
    legacy, personal = folder / "legacy", folder / "settings" / "desk_cv"
    assert not Window().cal and not personal.exists()
    legacy.mkdir()
    lens = legacy / "intrinsics.json"
    lens.write_bytes(calibration.CALIBRATION.read_bytes())
    selection, hues = legacy / "usb_calibration_selection.json", legacy / "usb_hues.json"
    selection.write_text(json.dumps({"path": lens.name}), encoding="utf8")
    hues.write_text(json.dumps(profile(178)), encoding="utf8")
    original = {path: path.read_bytes() for path in legacy.iterdir()}
    local_lens, local_hues = personal / selection.name, personal / hues.name
    wifi = Window(usb=False)
    assert not wifi.cal and not wifi.hues
    w = Window()
    assert w.cal == str(lens) and w.hues == profile(178) and w.hue_path == hues
    assert "三色已校准" in w.hint.text() and not personal.exists()
    w.demo = True
    w.update_hue_hint()
    w.update_note()
    assert "默认色相" in w.hint.text() and w.note.toolTip() == str(calibration.CALIBRATION)
    w.custom_image = folder / "test.png"
    w.update_hue_hint()
    w.update_note()
    assert "三色已校准" in w.hint.text() and w.note.toolTip() == str(lens)
    w.demo = False
    wifi.demo, wifi.custom_image = True, w.custom_image
    with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(lens), "")), \
            patch.object(wifi, "start") as replay:
        wifi.choose()
        replay.assert_called_once_with(demo=True, image=w.custom_image, custom=True)
    assert "默认色相" in wifi.note.text() and wifi.note.toolTip() == str(lens)
    w.open_hue()
    first = w.proc
    w.hue_dialog.reject()
    assert first.commands == [b"H\n", b"C\n"] and not personal.exists()
    w.open_hue()
    dialog = w.hue_dialog
    picture = G.QPixmap(480, 270)
    picture.fill(G.QColor("gray"))
    data = profile(179)
    for i, name in enumerate(("红色", "绿色", "蓝色")):
        dialog.update_sample(picture, dict(samples=data["samples"][:i]))
        assert name in dialog.step.text() and not dialog.apply.isEnabled()
    dialog.undo.click()
    dialog.restart.click()
    assert first.commands[-2:] == [b"U\n", b"T\n"]
    w.pending_hues = data
    dialog.update_sample(picture, dict(samples=data["samples"], ranges=hue_ranges(data), profile=data))
    assert dialog.apply.isEnabled() and dialog.progress.value() == 100
    with patch.object(calibration, "atomic_write", side_effect=PermissionError("无法写入")):
        dialog.apply.click()
    assert dialog.apply.isEnabled() and "无法写入" in dialog.status.text() and not personal.exists()
    assert w.hues == profile(178) and w.proc is first
    dialog.apply.click()
    second = w.proc
    assert second is not first and second.path == local_hues and w.hue_dialog is None
    assert json.loads(local_hues.read_text("utf8")) == data and Window().hues == data
    w.open_hue()
    w.hue_dialog.default.click()
    assert w.proc is second and second.commands == [b"H\n", b"P\n"]
    assert local_hues.read_text("utf8") == "null" and Window().hues is None
    assert not local_lens.exists()
    w.restore_usb_calibration()
    assert not Window().cal and json.loads(local_lens.read_text("utf8")) == {"path": ""}
    w.stop()
    with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(lens), "")):
        w.choose()
    assert Window().cal == str(lens) and w.proc is None
    with patch.object(calibration, "atomic_write", side_effect=PermissionError), \
            patch.object(W.QMessageBox, "warning") as warning:
        w.restore_usb_calibration()
        warning.assert_called_once()
    assert w.cal == str(lens) and Window().cal == str(lens)
    # 打开真实向导，替换设备连接步骤。验证交接相机、取消与采用新内参。
    w.start()
    active = w.proc
    with patch.object(GuidedDialog, "connect_camera", lambda dialog: dialog.reject()):
        w.open_calibration()
    assert w.proc is not None and w.proc is not active and w.cal == str(lens)
    roots = []

    def install(dialog):
        roots.append((dialog.image_root, dialog.pocket_only, w.proc))
        dialog.path = calibration.CALIBRATION
        dialog.install()

    with patch.object(GuidedDialog, "connect_camera", install):
        w.open_calibration()
    assert roots == [(personal / "images", True, None)] and w.proc and not Window().cal
    assert {path: path.read_bytes() for path in legacy.iterdir()} == original
    local_lens.write_text("{}", encoding="utf8")
    local_hues.write_text("{}", encoding="utf8")
    invalid = Window()
    assert not invalid.cal and invalid.cal_warning and not invalid.hues and invalid.hue_warning
    print("USB calibration, color sampling, legacy preference, restore, retry and stream handoff OK")


if __name__ == "__main__":
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp, patch.object(calibration, "_LEGACY", Path(tmp) / "legacy"), \
            patch.dict(os.environ, {"ARMSTUDIO_SETTINGS_DIR": str(Path(tmp) / "settings")}):
        exercise(Path(tmp))
