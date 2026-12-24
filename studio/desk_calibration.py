"""桌面视觉的 USB 标定和三色采样。旧桌面配置仅作首次读取的后备来源。"""
import json
from pathlib import Path
import time

from PySide6 import QtCore as C, QtWidgets as W

from .desk_cv.hue_session import read_profile
from .example_workspace import INSTALL, settings_directory
from .hue_calibration import hue_ranges, validate_profile
from .pocket_vision import CALIBRATION, load_calibration
from .project import atomic_write


_LEGACY = INSTALL.parent / "Pocket3" / "wifi_table"
_SELECTION = "usb_calibration_selection.json"
_HUES = "usb_hues.json"
_NAMES = {"R": "红", "G": "绿", "B": "蓝"}


def checked_calibration(path):
    """用接收器的同一套检查验证数据，返回原文件路径。"""
    path = Path(path).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError("请选择镜头标定 JSON 文件")
    if path in {(settings_directory() / "desk_cv" / name).resolve() for name in (_SELECTION, _HUES)}:
        raise ValueError("请选择标定结果文件，请勿选择视觉配置文件")
    try:
        load_calibration(path)
    except (KeyError, IndexError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{path.name} 不含有效的 16:9 针孔相机标定。{exc}") from exc
    return str(path)


def _source(folder, name):
    # 采用空路径或 null 代表用户明确恢复默认。只在本地文件缺席时尝试旧文件。
    local, previous = folder / name, _LEGACY / name
    return previous if not local.exists() and previous.is_file() else local


class CalibrationMixin:
    def init_calibration(self):
        self.cal_folder = settings_directory() / "desk_cv"
        self.hue_dialog = self.pending_hues = None
        self.hue_path = self.cal_folder / _HUES
        self.hues, self.hue_warning = None, ""
        self.cal = self.cal_warning = ""
        if not self.usb:
            return
        self.hue_path = _source(self.cal_folder, _HUES)
        self.hues, self.hue_warning = read_profile(self.hue_path)
        selection = _source(self.cal_folder, _SELECTION)
        if selection.is_file():
            try:
                saved = json.loads(selection.read_text(encoding="utf-8-sig"))["path"]
                if not isinstance(saved, str):
                    raise ValueError("内参路径应为字符串")
                if saved:
                    self.cal = checked_calibration(selection.parent / saved)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
                self.cal_warning = f"上次 USB 内参不可用，已恢复原内参。{exc}"

    def update_note(self):
        self.restore_lens.setEnabled(bool(self.cal or self.cal_warning))
        custom = self.demo and getattr(self, "custom_image", False)
        if self.demo and not custom:
            name = "历史照片配套内参 · 默认色相"
        elif self.cal_warning:
            name = "上次内参不可用，已恢复原内参"
        elif self.cal:
            path = Path(self.cal)
            name = f"USB 内参 · {path.parent.name}/{path.name}" if self.usb else f"无线内参 · {path.name}"
        else:
            name = "原 USB 内参" if self.usb else "原 USB 内参（无线待核对）"
        if custom and not self.usb:
            name += " · 默认色相"
        tip = "" if self.demo and not custom else self.cal_warning or self.cal
        self.note.setToolTip(tip or str(CALIBRATION))
        self.note.setText(f"{name}  ·  50 mm 方块  ·  原点在底座侧两码内角中点  ·  仅观察，不驱动机械臂")

    def update_hue_hint(self, warning=""):
        if not self.usb:
            return
        if getattr(self, "_tip_profile", False) is not self.hues:
            self._tip_profile = self.hues
            tip = "固定白平衡，用实物依次校准红、绿、蓝。"
            if self.hues:
                tip += "\n" + "\n".join(_NAMES[key] + "   H " + "、".join(
                    f"{a}–{b}" for a, b in limits) for key, limits in hue_ranges(self.hues).items())
            self.hue_btn.setToolTip(tip)
        status = "三色已校准" if self.hues else "默认色相"
        warning = warning or self.hue_warning
        if self.demo and getattr(self, "custom_image", False):
            line = f"自选照片 · {status}。三色校准将连接 USB 相机。"
        elif self.demo:
            warning = ""
            line = "历史实拍使用默认色相，三色校准将连接 USB 相机。"
        else:
            line = f"{status}  ·  {self.desk_hint}"
        if self.hint.text() != (warning or line):
            self.hint.setText(warning or line)
            self.hint.setStyleSheet("color:#975305;font-weight:600" if warning else "")

    def open_hue(self):
        if not self.usb or self.hue_dialog is not None:
            return
        from .desk_hue_dialog import HueDialog
        if self.proc is None or self.demo:
            self.start()
        if self.proc is None:
            return
        self.ignore_before = time.monotonic()
        self.clear()
        self.pending_hues = None
        self.state.setText("三色校准中，暂停同步方块")
        dialog = self.hue_dialog = HueDialog(self, self.hue_command, self.hues)
        dialog.finished.connect(self.close_hue)
        dialog.open()
        if self.proc.state() == C.QProcess.Running:
            self.proc.write(b"H\n")

    def hue_command(self, command):
        if self.hue_dialog is None:
            raise RuntimeError("请先打开三色校准")
        if command in ("undo", "restart"):
            if self.proc is None:
                raise RuntimeError("请退出向导并重新连接相机")
            self.pending_hues = None
            self.ignore_before = time.monotonic()
            self.proc.write(b"U\n" if command == "undo" else b"T\n")
            return
        if command not in ("apply", "default"):
            raise ValueError("未知色相操作")
        profile = validate_profile(self.pending_hues) if command == "apply" else None
        atomic_write(self.cal_folder / _HUES, json.dumps(profile, ensure_ascii=False, indent=2).encode("utf-8"))
        self.hues, self.hue_warning = profile, ""
        self.hue_dialog.accept()

    def close_hue(self, result):
        dialog, self.hue_dialog = self.hue_dialog, None
        dialog.deleteLater()
        self.pending_hues = None
        self.ignore_before = time.monotonic()
        self.clear()
        self.update_hue_hint()
        applied = result == W.QDialog.Accepted
        old_path = self.hue_path
        if applied:
            self.hue_path = self.cal_folder / _HUES
        if self.proc is None:
            return
        # 首次从旧版切换时子进程持有的 --hue-profile 已过时，后续可在原流热更新。
        if old_path != self.hue_path:
            self.start()
        elif self.proc.state() == C.QProcess.Running:
            self.proc.write(b"P\n" if applied else b"C\n")
            self.state.setText("正在恢复方块识别…")

    def apply_usb_calibration(self, path: Path):
        selected = checked_calibration(path)
        if Path(selected) == CALIBRATION.resolve():
            selected = ""
        payload = json.dumps({"path": selected}, ensure_ascii=False).encode("utf-8")
        atomic_write(self.cal_folder / _SELECTION, payload)
        self.cal, self.cal_warning = selected, ""
        self.update_note()

    def _refresh_calibration(self):
        # 自选照片留下的旧坐标不能和新内参一起展示。内置历史图始终用配套参数。
        if self.demo and getattr(self, "custom_image", False):
            self.start(demo=True, image=self.custom_image, custom=True)
        elif self.proc and not self.demo:
            self.start()

    def restore_usb_calibration(self):
        try:
            self.apply_usb_calibration(CALIBRATION)
        except (OSError, ValueError, RuntimeError) as exc:
            W.QMessageBox.warning(self, "无法切回原内参", str(exc))
            return
        self._refresh_calibration()

    def open_calibration(self, *, auto_connect=False):
        if not self.usb or self.hue_dialog is not None:
            return
        resume = auto_connect or (self.proc is not None and not self.demo)
        if self.proc:
            self.stop()
        accepted = False
        try:
            from .live_calibration_ui import GuidedDialog
            dialog = GuidedDialog(self, self.cal_folder / "images", self.apply_usb_calibration, pocket_only=True)
            try:
                accepted = dialog.exec() == W.QDialog.DialogCode.Accepted
            finally:
                dialog.deleteLater()
        except Exception as exc:
            W.QMessageBox.warning(self, "无法启动棋盘格标定", str(exc))
        if resume or accepted:
            self.start()

    def choose(self):
        folder = Path(self.cal).parent if self.cal else self.cal_folder / "images"
        path, _ = W.QFileDialog.getOpenFileName(self, "导入与当前画面匹配的标定", str(folder), "JSON (*.json)")
        if not path:
            return
        try:
            if self.usb:
                self.apply_usb_calibration(Path(path))
            else:
                self.cal = checked_calibration(path)
                self.update_note()
        except (OSError, ValueError, RuntimeError) as exc:
            W.QMessageBox.warning(self, "无法导入镜头内参", str(exc))
            return
        self._refresh_calibration()
