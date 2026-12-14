"""摄像头自动采集与内参验证。窗口只处理预览和用户操作。"""
from multiprocessing import get_context
from pathlib import Path
from time import monotonic

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .guided_calibration import GuidedCalibration
from .live_calibration import capture_worker, usb_devices
from .vision_ui import ImageCanvas


class GuidedDialog(W.QDialog):
    def __init__(self, parent, image_root, apply_calibration, *, preferred_index=None, pocket_only=False):
        super().__init__(parent)
        self.image_root = Path(image_root)
        self.apply_calibration = apply_calibration
        self.pocket_only = pocket_only
        self.camera_index = preferred_index
        self.proc = self.pipe = self.pending = self.queued = self.path = None
        self.count = self.flash_until = 0
        self.exit_after_save = False
        self.state = "opening"
        guide = GuidedCalibration()
        self.total = guide.target
        self.setWindowTitle("棋盘格自动标定 · ArmStudio")
        bounds = self.screen().availableGeometry()
        self.resize(min(1050, bounds.width()-60), min(785, bounds.height()-76))
        self.setStyleSheet("""
            QDialog { background: #f5f8fb; }
            QLabel, QCheckBox, QPushButton {
                font-family: "Microsoft YaHei UI"; font-size: 14px; color: #21384c; }
            QLabel#step { font-size: 25px; font-weight: 700; }
            QLabel#count { color:#087365; font-size: 21px; font-weight: 700; }
            QLabel#minor { color:#50697e; }
            QLabel#status { font-size: 18px; font-weight: 600; color: #075e61; }
            QPushButton { background:white; border:1px solid #bdccda; border-radius:6px; padding:8px 16px; }
            QPushButton:hover { background:#e4f3f2; border-color:#278e89; }
            QPushButton#apply { background:#00796b; color:white; border-color:#00796b; font-weight:600; }
            QPushButton:disabled { color:#8295a8; background:#e9eff5; }
            QProgressBar { background:#dce6ed; border:none; border-radius:4px; }
            QProgressBar::chunk { background:#079889; border-radius:4px; }
        """)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(22, 16, 22, 16)
        layout.setSpacing(10)
        top = W.QHBoxLayout()
        self.source = W.QLabel("正在查找 USB 摄像头…", objectName="minor")
        top.addWidget(self.source, 1)
        top.addWidget(W.QLabel("普通棋盘格    10 × 7 格   /   9 × 6 内角点   /   每格 25 mm", objectName="minor"))
        layout.addLayout(top)
        row = W.QHBoxLayout()
        self.step = W.QLabel(guide.instruction, objectName="step")
        self.step.setWordWrap(True)
        row.addWidget(self.step, 1)
        self.counter = W.QLabel(objectName="count")
        row.addWidget(self.counter)
        layout.addLayout(row)
        self.progress = W.QProgressBar(textVisible=False, maximum=self.total)
        self.progress.setFixedHeight(8)
        layout.addWidget(self.progress)
        self.canvas = ImageCanvas()
        self.canvas.setText("正在连接摄像头…")
        self.canvas.setWordWrap(True)
        layout.addWidget(self.canvas, 1)
        self.report = W.QLabel()
        self.report.setAlignment(C.Qt.AlignCenter)
        self.report.setStyleSheet("background:white; padding:18px; border:1px solid #d6e3eb; border-radius:8px;")
        self.report.hide()
        layout.addWidget(self.report, 1)
        message = W.QHBoxLayout()
        self.status = W.QLabel("请固定镜头，只移动棋盘", objectName="status")
        self.status.setWordWrap(True)
        message.addWidget(self.status, 1)
        self.hold = W.QProgressBar(textVisible=False, maximum=100)
        self.hold.setFixedSize(145, 10)
        message.addWidget(self.hold)
        layout.addLayout(message)
        self.hint = W.QLabel(objectName="minor")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        controls = W.QHBoxLayout()
        layout.addLayout(controls)
        self.pause = W.QPushButton("暂停")
        self.pause.clicked.connect(self.toggle)
        self.undo = W.QPushButton("重拍上一张")
        self.undo.clicked.connect(lambda: self.command("undo"))
        self.restart = W.QPushButton("从头开始")
        self.restart.clicked.connect(self.reset)
        self.open_folder = W.QPushButton("查看原图和内参")
        self.open_folder.clicked.connect(lambda: G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(self.path.parent))))
        self.apply = W.QPushButton("采用新内参", objectName="apply")
        self.apply.clicked.connect(self.install)
        self.leave = W.QPushButton("退出标定")
        self.leave.clicked.connect(self.reject)
        for item in (self.pause, self.undo, self.restart, self.open_folder, self.leave, self.apply):
            item.setAutoDefault(False)
            if item is self.leave:
                controls.addStretch()
            controls.addWidget(item)
        self.timer = C.QTimer(self, interval=25)
        self.timer.timeout.connect(self.poll)
        self.show_count(0)
        self.controls("opening")
        C.QTimer.singleShot(0, self.connect_camera)

    def show_count(self, count):
        self.count = count
        self.counter.setText(f"已采 {count:02} / {self.total}")
        self.progress.setValue(count)
        if self.state == "live":
            self.undo.setEnabled(bool(count))
            self.restart.setEnabled(bool(count))

    def controls(self, state):
        self.state = state
        finished = state == "result"
        busy = state in ("opening", "stopping", "fitting")
        self.pause.setVisible(not finished)
        self.pause.setText(dict(paused="继续采集", error="重试", fit_error="重新计算").get(state, "暂停"))
        self.pause.setEnabled(not busy)
        self.undo.setEnabled(not busy and self.count > 0 and self.proc is not None)
        self.restart.setEnabled(not busy and self.count > 0)
        self.apply.setVisible(finished)
        self.open_folder.setVisible(finished)
        self.canvas.setVisible(not finished)
        self.report.setVisible(finished)
        self.hold.setVisible(not finished)
        self.leave.setText("保留原内参" if finished else "退出标定")
        if not finished:
            self.hint.setText("固定相机与变焦，保持棋盘平整。黄色准星提示棋盘中心，青色圆点为已识别的角点。稳住约 1 秒后自动拍摄。")

    def connect_camera(self):
        if not self.isVisible():
            return
        self.controls("opening")
        try:
            devices = usb_devices()
            if self.pocket_only:
                devices = [d for d in devices if d[2]]
                if len(devices) != 1:
                    raise ValueError("请用 USB 连接一台 Pocket 3，在机身选择「网络摄像头」，然后点重试")
            if not devices:
                raise ValueError("没有检测到 USB 摄像头，请连接设备后点重试")
            preferred = [d for d in devices if d[0] == self.camera_index]
            if not preferred:
                preferred = [d for d in devices if d[2]]
            if len(preferred) == 1:
                device = preferred[0]
            else:
                labels = [f"{i} · {name}" for i, name, _ in devices]
                choice, ok = W.QInputDialog.getItem(self, "选择标定设备", "摄像头", labels, 0, False)
                if not ok:
                    self.reject()
                    return
                device = devices[labels.index(choice)]
            self.camera_index, self.camera_name, _ = device
            self.source.setText(f"{self.camera_name}    /    USB")
            ctx = get_context("spawn")
            pipe, child = ctx.Pipe()
            proc = ctx.Process(target=capture_worker, args=(child, device, self.image_root), daemon=True)
            try:
                proc.start()
            finally:
                child.close()
            self.pipe, self.proc = pipe, proc
            self.timer.start()
            self.request("frame")
        except Exception as exc:
            self.fail(str(exc))

    def request(self, action):
        self.pending = action
        self.sent = monotonic()
        try:
            self.pipe.send(action)
        except (EOFError, OSError):
            self.lost()

    def command(self, action):
        self.flash_until = 0
        self.hold.setValue(0)
        self.controls("stopping")
        if self.pending:
            self.queued = action
        else:
            self.request(action)

    def toggle(self):
        if self.state == "live":
            self.command("pause")
        elif self.state == "fit_error":
            self.start_fit()
        elif self.proc is None:
            self.connect_camera()
        else:
            self.controls("opening")
            self.status.setText("正在恢复采集…")
            self.request("frame")

    def reset(self):
        if self.path is None and W.QMessageBox.question(
                self, "重新开始", f"放弃当前采集的 {self.count} 张画面，从第一张开始？") != W.QMessageBox.Yes:
            return
        self.path = None
        self.command("reset")

    def poll(self):
        try:
            if self.pending and self.pipe.poll():
                packet = self.pipe.recv()
                action, self.pending = self.pending, None
                if self.exit_after_save:
                    self.reject()
                    return
                if self.queued:
                    action, self.queued = self.queued, None
                    self.request(action)
                elif "error" in packet:
                    self.show_count(packet["count"])
                    self.fail(packet["error"], action == "fit")
                elif action == "fit":
                    self.finished_fit(packet)
                elif action in ("pause", "reset", "undo"):
                    self.path = None
                    self.show_count(packet["count"])
                    self.step.setText(packet["instruction"])
                    if packet["count"] == self.total:
                        self.start_fit()
                    elif action == "pause":
                        self.controls("paused")
                        self.status.setText("已暂停，点击「继续采集」后再开始计时")
                    else:
                        self.controls("opening")
                        self.status.setText("请按提示摆放棋盘")
                        self.request("frame")
                elif "status" in packet:
                    self.frame(packet)
            elif not self.proc.is_alive() or (self.pending and monotonic() - self.sent > (60 if self.pending == "fit" else 12)):
                self.lost()
                return
            if self.pending is None and self.state in ("opening", "live"):
                self.request("frame")
        except (EOFError, OSError):
            self.lost()

    def frame(self, packet):
        if self.state != "live":
            self.controls("live")
        status = packet["status"]
        w, h = packet["size"]
        self.source.setText(f"{self.camera_name}    /    USB    ·    {w} × {h}")
        self.canvas.set_frame(packet["frame"])
        self.step.setText(status.instruction)
        self.show_count(status.count)
        self.hold.setValue(round(status.progress * 100))
        if status.captured:
            self.flash_until = monotonic() + 1.4
            self.status.setText(f"✓  已拍好第 {status.count} 张，可以换位置了")
        elif monotonic() >= self.flash_until:
            self.status.setText(status.message)
        if status.done:
            self.start_fit()

    def start_fit(self):
        self.controls("fitting")
        self.step.setText("采集完成，可以放下棋盘")
        self.status.setText("正在用 14 张求解内参、4 张独立验证，并保存原图…")
        self.request("fit")

    def finished_fit(self, packet):
        self.path = Path(packet["path"])
        data = packet["result"]
        self.controls("result")
        self.step.setText("标定完成，原内参仍在使用")
        k = data["camera_matrix"]
        rms, check = data["rms_px"], data["holdout_rms_px"]
        self.report.setText(
            '<p style="font-size:17px;color:#466178">验证误差　·　4 张未参与内参拟合</p>'
            f'<p style="font-size:44px;color:#006f66"><b>{check:.3f} px</b></p>'
            f'<p style="font-size:17px">14 张拟合误差　{rms:.3f} px　　　画面覆盖　{data["coverage_hull_percent"]:.0f}%</p>'
            f'<p style="font-size:16px">焦距　fx {k[0][0]:.2f}　fy {k[1][1]:.2f}　　主点　cx {k[0][2]:.2f}　cy {k[1][2]:.2f}</p>'
            f'<p style="color:#50697e">原图与参数已保存到 images / {self.path.parent.name}</p>')
        if max(rms, check) > 1:
            self.status.setText("误差超过 1 像素，建议先复查清晰度与棋盘平整度，再重新采集")
        else:
            self.status.setText("误差单位是像素。采用后请单独核对桌面定位。")
        self.hint.setText("移开棋盘，让 7、8、9、10 号桌码同时入镜。采用后会重新连接相机并定位桌面。"
                          if self.pocket_only else "采用后将更新当前工程的实拍内参。若机位变动，请重新定位桌面。")

    def fail(self, reason, fit=False):
        self.controls("fit_error" if fit else "error")
        self.hold.setValue(0)
        self.step.setText("内参尚未算好" if fit else "摄像头暂时不可用")
        self.status.setText(reason)
        if fit:
            self.hint.setText("可重拍上一张或从头采集。若保存失败，检查磁盘空间和目录权限后点「重新计算」。")
        else:
            self.canvas.original = None
            self.canvas.setText("请检查设备连接，关闭其他使用摄像头的窗口，再点重试。")

    def lost(self):
        self.stop()
        if self.exit_after_save:
            self.reject()
            return
        self.show_count(0)
        self.fail("采集进程未响应，未完成的采样已清除。请重新连接。")

    def install(self):
        try:
            self.apply_calibration(self.path)
        except Exception as exc:
            self.status.setText(f"未能采用，原标定保留。{exc}")
            return
        self.accept()

    def stop(self):
        self.timer.stop()
        if self.proc is not None:
            try:
                self.pipe.send("close")
            except (EOFError, OSError):
                pass
            self.pipe.close()
            self.proc.join(.45)
            if self.proc.is_alive():
                self.proc.terminate()
                self.proc.join(1.)
            if not self.proc.is_alive():
                self.proc.close()
        self.proc = self.pipe = self.pending = self.queued = None

    def done(self, code):
        # 等正在写入的整组照片完成或回滚，再归还相机。
        if self.pending == "fit":
            self.exit_after_save = True
            self.leave.setEnabled(False)
            self.status.setText("正在完成文件写入，随后退出并保留原内参…")
            return
        self.stop()
        super().done(code)
