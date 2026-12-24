"""工作台内的桌面识别、时序清洗与冻结。相机由独立进程持有，冻结只作用于所属窗口。"""
import base64
from importlib.util import find_spec
import ipaddress
import json
from pathlib import Path
import sys
import time

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtNetwork import QNetworkInterface as Net

from . import __version__
from .desk_cv.offline import accepted, freeze
from .desk_calibration import CalibrationMixin
from .desk_cv.tcp_input import encode_tcp
from .desk_frame import EDGES, edge_label, read_edge, save_edge
from .desk_panes import DeskPanes, ROOT

STALE = 1.5
SAMPLES = (ROOT.parent / "Pocket3/images/touching_cubes/group_23.png",
           ROOT / "assets/pocket3/images/desk.png")


def interfaces():
    ranges = [ipaddress.ip_network(s) for s in ("192.168.0.0/16","10.0.0.0/8","172.16.0.0/12")]
    for card in sorted(Net.allInterfaces(), key=lambda x: x.type() != Net.InterfaceType.Wifi):
        if not card.flags() & Net.InterfaceFlag.IsRunning:
            continue
        for entry in card.addressEntries():
            addr = entry.ip().toString()
            if ":" not in addr and any(ipaddress.ip_address(addr) in net for net in ranges):
                yield card.humanReadableName(), addr



class DeskWindow(DeskPanes, CalibrationMixin, W.QWidget):
    def __init__(self, host):
        super().__init__(host, C.Qt.Window)
        self.host = host
        self.setWindowTitle(f"计算机视觉数据清洗 · ArmStudio V{__version__}")
        bounds = self.screen().availableGeometry()
        self.resize(min(1160, bounds.width()-48), min(790, bounds.height()-70))
        self.setObjectName("deskCV")
        self.setStyleSheet("""
            QWidget#deskCV { background: #f6f9fc; }
            QLabel { color: #233e53; }
            QLabel#hint { color: #516c81; }
            QLabel#feed { color: #dbe8f4; background: #172634; padding: 3px; }
            QLabel#state { color: #006d62; font-weight: 600; }
            QLabel#rates, QLabel#paneTitle { color: #224569; font-weight: 600; }
            QPushButton, QToolButton, QComboBox, QLineEdit {
                border: 1px solid #c1cedb; background: white; color: #1d3d58;
                padding: 5px 8px; border-radius: 4px; }
            QToolButton { padding-right: 17px; }
            QComboBox { padding-right: 22px; }
            QPushButton:hover, QToolButton:hover { background:#e5f3f2; }
            QPushButton#primary { background:#00786c; color:white; border-color:#00786c; }
            QPushButton#primary:hover { background:#006055; }
            QPushButton#expand { padding:2px 7px; color:#006e62; }
            QPushButton:disabled, QPushButton#primary:disabled, QToolButton:disabled, QComboBox:disabled {
                background:#e9edf2; color:#677e95; border-color:#d1dce5; }
            QTableWidget { background:white; border:1px solid #dce4ed; alternate-background-color:#f4f8fc; }
            QHeaderView::section { background:#e5ecf3; color:#183753; padding:4px; border:none; }
            QSplitter::handle { background:#d5e1eb; margin:1px; }
            QSplitter::handle:hover { background:#419aaa; }
        """)
        self.usb, self.demo, self.custom_image = True, False, None
        self.proc = self.video = None
        self.closed = self.dynamic = False
        self.ignore_before = self.last = self.presented_at = 0.
        self.rows, self.presented = [], ()
        try:
            self.base_edge = read_edge(host.project)
        except (OSError, ValueError):
            self.base_edge = None
        self.init_calibration()
        root = W.QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(7)
        self.build_controls(root)
        self.build_panes(root)
        self.build_footer(root)
        self.configure_source()
        self.ticker = C.QTimer(self, interval=40)
        self.ticker.timeout.connect(self.refresh)
        self.ticker.start()

    def build_controls(self, root):
        line = W.QHBoxLayout()
        root.addLayout(line)
        self.source = W.QComboBox()
        self.source.addItem("USB 相机", "usb")
        self.source.addItem("无线 RTMP", "wifi")
        self.source.currentIndexChanged.connect(self.switch_source)
        line.addWidget(self.source)
        self.start_btn = W.QPushButton("连接相机", objectName="primary")
        self.start_btn.clicked.connect(lambda: self.stop() if self.proc else self.start())
        line.addWidget(self.start_btn)
        self.sample = W.QToolButton()
        self.sample.setText("历史实拍")
        self.sample.setPopupMode(W.QToolButton.MenuButtonPopup)
        self.sample.clicked.connect(self.open_sample)
        menu = W.QMenu(self.sample)
        menu.addAction("打开桌面照片…", self.choose_image)
        menu.addAction("打开桌面录像…", self.choose_video)
        self.sample.setMenu(menu)
        if not any(p.is_file() for p in SAMPLES):
            self.sample.setText("打开实拍…")
        line.addWidget(self.sample)
        line.addStretch()
        self.relocate = W.QPushButton("重新定位")
        self.relocate.clicked.connect(self.reset_pose)
        self.relocate.setToolTip("移动相机后重新定位，建议露出全部四张桌码。焦点在本工具内时可按 R。")
        line.addWidget(self.relocate)
        self.reset_key = G.QShortcut(G.QKeySequence("R"), self)
        self.reset_key.setContext(C.Qt.WidgetWithChildrenShortcut)
        self.reset_key.activated.connect(self.reset_pose)
        self.hue_btn = W.QPushButton("三色校准…")
        self.hue_btn.clicked.connect(self.open_hue)
        line.addWidget(self.hue_btn)
        self.lens_menu = W.QToolButton()
        self.lens_menu.setText("相机内参")
        self.lens_menu.setPopupMode(W.QToolButton.InstantPopup)
        lens = W.QMenu(self.lens_menu)
        self.calibrate = lens.addAction("棋盘格自动标定…", lambda: self.open_calibration())
        self.lens = lens.addAction("选择内参…", self.choose)
        self.restore_lens = lens.addAction("恢复原内参", self.restore_usb_calibration)
        self.lens_menu.setMenu(lens)
        line.addWidget(self.lens_menu)
        connection = W.QHBoxLayout()
        root.addLayout(connection)
        self.net = W.QComboBox()
        self.net.currentIndexChanged.connect(self.set_url)
        connection.addWidget(self.net)
        self.url = W.QLineEdit(readOnly=True)
        connection.addWidget(self.url, 1)
        self.desk_hint = "优先露出 7、8、9、10 号桌码，移动相机后按 R 重新定位。"
        self.hint = W.QLabel(objectName="hint")
        self.hint.setTextFormat(C.Qt.PlainText)
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)

    def build_footer(self, root):
        self.footer = W.QWidget()
        buttons = W.QHBoxLayout(self.footer)
        buttons.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.footer)
        self.edge_select = W.QComboBox()
        self.edge_select.setPlaceholderText("请选择底座侧")
        for edge in EDGES:
            self.edge_select.addItem("底座侧 " + edge_label(edge), edge)
        self.edge_select.setCurrentIndex(self.edge_select.findData(self.base_edge))
        self.edge_select.setToolTip("选择靠近机械臂底座的两张桌码。停止接收后可切换，保存在本工程。")
        self.edge_select.activated.connect(self.change_edge)
        buttons.addWidget(self.edge_select)
        self.note = W.QLabel(objectName="hint")
        self.note.setWordWrap(True)
        self.note.setTextFormat(C.Qt.PlainText)
        buttons.addWidget(self.note, 1)
        self.snapshot = W.QPushButton("冻结并同步方块", objectName="primary")
        self.snapshot.setToolTip("将已显示的方块写入当前暂停的场景。保留主视角和其他物体，预览继续更新。")
        self.snapshot.clicked.connect(self.save_snapshot)
        self.snapshot.setEnabled(False)
        buttons.addWidget(self.snapshot)
        self.feedback = W.QLabel()
        self.feedback.setTextFormat(C.Qt.PlainText)
        self.feedback.setWordWrap(True)
        self.feedback.hide()
        root.addWidget(self.feedback)
        self.hide_feedback = C.QTimer(self, interval=6500, singleShot=True)
        self.hide_feedback.timeout.connect(self.feedback.hide)

    def change_edge(self, index):
        edge = self.edge_select.itemData(index)
        if edge == self.base_edge:
            return
        if self.proc or self.hue_dialog:
            self.edge_select.setCurrentIndex(self.edge_select.findData(self.base_edge))
            return
        try:
            session = self.table_session(edge)
            try:
                save_edge(self.host.project, edge)
            except Exception:
                session.close()
                raise
        except Exception as exc:
            self.edge_select.setCurrentIndex(self.edge_select.findData(self.base_edge))
            self.sync_result(f"底座侧未修改 · {exc}", False)
            return
        self.session.close()
        self.session, self.base_edge = session, edge
        self.stop()  # 丢弃上次单帧预览，旧数据不能按新方向冻结。
        self.sync_result("底座侧已保存。请重新取图并冻结，当前场景未改动。", True)

    def configure_source(self):
        self.net.setVisible(not self.usb)
        self.url.setVisible(not self.usb)
        for item in (self.hue_btn, self.relocate, self.calibrate, self.restore_lens):
            item.setVisible(self.usb)
        if not self.usb:
            self.net.clear()
            for name, ip in interfaces():
                self.net.addItem(f"{name}   {ip}", ip)
            self.hint.setStyleSheet("")
            self.hint.setText("在同一局域网内先开始接收，再从 DJI Mimo 向上方地址推送横屏 1080p 视频。")
        self.update_hue_hint()
        self.update_note()
        self.controls()

    def switch_source(self):
        self.stop()
        self.usb = self.source.currentData() == "usb"
        self.init_calibration()
        self.configure_source()

    def set_url(self):
        if self.usb:
            self.start_btn.setText("连接相机")
            self.start_btn.setEnabled(True)
            return
        self.start_btn.setText("开始接收")
        ip = self.net.currentData()
        self.url.setText(f"rtmp://{ip}:1935/live/pocket3" if ip else "请连接局域网后重新选择无线")
        self.start_btn.setEnabled(bool(ip))
        if find_spec("av") is None:
            self.start_btn.setEnabled(False)
            self.hint.setText("无线接收需要可选组件 PyAV。USB 与历史图片仍可用。")

    def open_sample(self):
        image = next((file for file in SAMPLES if file.is_file()), None)
        if image is None:
            self.choose_image()
        else:
            self.start(demo=True, image=image)

    def choose_image(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "选择横屏 1080p 桌面实拍", "",
                                                "桌面图像 (*.jpg *.jpeg *.png *.bmp)")
        if path:
            self.start(demo=True, image=Path(path), custom=True)

    def choose_video(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "打开桌面录像", "",
                                                "视频 (*.mp4 *.avi *.mov *.mkv)")
        if path:
            self.start(demo=True, video=Path(path), custom=True)

    def request_resolution(self):
        if self.proc and not self.demo and self.proc.state() == C.QProcess.Running:
            self.proc.write(b"L\n" if self.focused is self.feed else b"S\n")

    def set_tcp_position(self, x_mm=None, y_mm=None, stamp=None):
        """同机执行器反馈使用本工程的桌面坐标，原点为底座侧两码内角中点。无参关闭。"""
        if self.demo or self.hue_dialog or not self.proc or self.proc.state() != C.QProcess.Running:
            return False
        try:
            message = encode_tcp(x_mm, y_mm, stamp)
        except ValueError:
            self.proc.write(encode_tcp())
            raise
        return self.proc.write(message) == len(message)

    def show_rates(self, info):
        if self.demo:
            self.rates.hide()
            return

        def rate(key):
            return "—" if info.get(key) is None else f"{info[key]:.1f}"

        capture = "采集" if self.usb else "解码"
        text = f"{capture} {rate('fps')} FPS    ·    CV {rate('cv_fps')} FPS"
        tip = "每秒完成的识别帧数，约每秒更新一次。未满一秒显示 —。"
        if not info.get("backend"):
            text += "    |    仅预览，未运行识别"
        else:
            if info["backend"] == "OpenCL":
                text += "    |    GPU 预处理 (OpenCL) + CPU 精算"
                tip += f"\nOpenCL 设备 · {info['gpu_name']}\n预处理使用 OpenCL，具体算子可回退 CPU。"
            else:
                text += "    |    CPU 处理"
            if self.dynamic:
                text += f"    |    末端优先 · 近区 {info['near']} 块 · 精算 {info['attempts']}/{info['candidates']}"
                tip += "\n末端 75 mm 内优先，远处静止方块每帧轮询一块。"
            else:
                text += "    |    动态关闭 · 全量精算"
        self.rates.setText(text)
        self.rates.setToolTip(tip)
        self.rates.show()

    def reset_pose(self):
        if self.usb and self.proc and not self.demo:
            self.ignore_before = time.monotonic()
            self.clear()
            self.proc.write(b"R\n")
            self.state.setText("正在清除机位，请让四张桌码同时入镜")

    def start(self, demo=False, *, image=None, custom=False, video=None):
        if self.closed:
            return
        if self.base_edge is None:
            self.sync_result("无法读取本工程的桌码方向，请先选择底座侧。", False)
            return
        self.stop()
        self.demo = demo = demo or video is not None
        self.video = video
        self.custom_image = Path(image) if custom and image else None
        self.ignore_before = 0.
        self.update_hue_hint()
        self.update_note()
        self.relocate.setEnabled(self.usb and not demo)
        self.reset_key.setEnabled(self.usb and not demo)
        args = ["-B", "-X", "utf8", "-u", "-m", "studio.desk_cv.receiver",
                "--base-edge", self.base_edge]
        if demo:
            args += ["--video", str(video)] if video else ["--demo"]
            if image:
                args += ["--image", str(image)]
            if custom and self.cal:
                args += ["--calibration", self.cal]
            if custom and self.usb:
                args += ["--hue-profile", str(self.hue_path)]
            self.state.setText("正在识别历史实拍…")
        else:
            if self.usb:
                args += ["--usb", "--hue-profile", str(self.hue_path)]
                self.state.setText("正在连接 Pocket 3 USB 摄像头…")
            else:
                args += ["--address", self.net.currentData()]
                self.state.setText("等待局域网推流…")
            if self.cal:
                args += ["--calibration", self.cal]
        for item in (self.source, self.net, self.sample, self.lens, self.edge_select):
            item.setEnabled(False)
        self.start_btn.setText("停止接收")
        self.start_btn.setEnabled(True)
        p = self.proc = C.QProcess(self)
        p.setWorkingDirectory(str(ROOT))
        p.started.connect(self.request_resolution)
        p.started.connect(lambda: p.write(b"H\n") if self.proc is p and self.hue_dialog else None)
        p.readyReadStandardOutput.connect(lambda: self.read(p))
        p.finished.connect(lambda *args: self.finished(p))
        p.errorOccurred.connect(lambda error: self.failed(p, error))
        binary = Path(sys.executable)
        if binary.name.lower() == "pythonw.exe" and binary.with_name("python.exe").is_file():
            binary = binary.with_name("python.exe")
        p.start(str(binary), args)

    def failed(self, p, error):
        if self.proc is p and error == C.QProcess.ProcessError.FailedToStart:
            self.state.setText(f"接收器启动失败 · {p.errorString()}")
            self.finished(p)

    def finished(self, p):
        if self.proc is not p:
            return
        self.read(p)
        self.proc = None
        if not self.demo or not self.last or p.exitCode() != 0:
            info = self.state.text()
            self.clear()
            if not info.startswith("接收器"):
                stderr = bytes(p.readAllStandardError()).decode("utf-8", errors="replace").strip()
                info = "接收已结束，请重新连接"
                if p.exitCode() and stderr:
                    info += " · " + stderr.splitlines()[-1][:180]
            self.state.setText(info)
            self.demo = False
            self.update_note()
            self.update_hue_hint()
        if self.hue_dialog:
            self.hue_dialog.waiting(self.state.text() + "。请退出向导后重新连接。")
        self.controls()
        p.deleteLater()

    def controls(self):
        self.relocate.setEnabled(False)
        self.reset_key.setEnabled(False)
        for item in (self.source, self.net, self.sample, self.lens, self.edge_select):
            item.setEnabled(True)
        self.set_url()

    def stop(self):
        p, self.proc = self.proc, None
        if self.hue_dialog:
            self.hue_dialog.reject()
        if p:
            p.write(b"Q\n")
            p.closeWriteChannel()
            if not p.waitForFinished(300) and p.state() != C.QProcess.NotRunning:
                p.kill()
                p.waitForFinished(1200)
            p.deleteLater()
        self.clear()
        self.demo = False
        self.custom_image = None
        self.video = None
        self.update_hue_hint()
        self.update_note()
        self.controls()
        self.state.setText("接收已停止")

    def clear(self):
        self.last, self.rows = 0., []
        self.presented, self.presented_at, self.dynamic = (), 0., False
        self.rates.clear()
        self.rates.hide()
        self.feedback.hide()
        self.grid.setRowCount(0)
        self.pix = G.QPixmap()
        self.feed.setText("等待图像")
        self.headers[self.view][2].setText("清洗后桌面")
        self.view.dirty = True
        self.snapshot.setEnabled(False)
        if self.hue_dialog:
            self.pending_hues = None
            self.hue_dialog.waiting("等待新的 USB 画面…")

    def read(self, p):
        if self.proc is not p:
            return
        line = None
        while p.canReadLine():
            line = bytes(p.readLine())
        if line:
            try:
                self.accept_frame(json.loads(line))
            except (ValueError, TypeError, KeyError) as exc:
                self.clear()
                self.state.setText(f"接收器数据无效 · {exc}")

    def accept_frame(self, info):
        if "error" in info:
            self.clear()
            self.state.setText("接收器 · " + info["error"])
            return
        if not accepted(info, self.base_edge, self.ignore_before, self.hue_dialog is not None):
            return
        self.last = info["stamp"]
        if not self.demo and time.monotonic() - self.last > STALE:
            self.clear()
            self.state.setText("画面已过期，等待新帧")
            return
        if not self.pix.loadFromData(base64.b64decode(info["jpg"])):
            raise ValueError("图像解码失败")
        if self.hue_dialog:
            self.pending_hues = info["hue"].get("profile")
            self.hue_dialog.update_sample(self.pix, info["hue"])
            return
        self.show_image()
        warning = info.get("color_hint", "")
        if info.get("estimated"):
            warning = "三码估位，黄叉为推算角。精确定位请露出四码。" + warning
        self.update_hue_hint(warning)
        self.rows = sorted(info["rows"], key=lambda r:r["id"])
        self.dynamic = info.get("dynamic", False)
        self.show_rates(info)
        mode = ("自选照片" if self.custom_image else "历史实拍") if self.demo else "无线实拍"
        if self.usb and not self.demo:
            mode = "USB 实拍"
            if "height_mm" in info:
                label = "光心估高" if len(info.get("tags", [])) == 4 or info.get("estimated") else "沿用高度"
                mode += f" · {label} {info['height_mm']/10:.1f} cm"
        count = len(self.rows)
        summary = f"单帧 {count} 块" if self.demo else f"本帧拟合 {info.get('measured',0)} 块    /    近 5 秒清洗后 {count} 块"
        if "video_s" in info:
            mode = f"录像 {info['video_s']:.2f} s"
            summary = f"近 5 秒清洗后 {count} 块"
        self.state.setText(f"{mode}  ·  {info['size']}  ·  {info['pose']}  ·  {info['candidates']} 个候选  ·  {summary}")

        if not self.rows:
            self.presented = ()
            self.snapshot.setEnabled(False)
        self.view.dirty = True

    def refresh(self):
        if self.closed:
            return
        if self.last and not self.demo and time.monotonic()-self.last > STALE:
            self.clear()
            self.state.setText("接收超时，已清空旧坐标")
        if not self.view.dirty or not self.view.isVisible() or self.window().isMinimized():
            return
        try:
            self.view.draw_scene(self.session.engine, False, False, False)
        except Exception as exc:
            self.view.dirty = False
            self.presented = ()
            self.snapshot.setEnabled(False)
            self.state.setText(f"清洗预览失败，已暂停同步 · {exc}")
            return
        # 只在完成右侧绘制后替换可冻结的结果。接收器已到达但未绘制的下一帧不能抢先同步。
        self.presented, self.presented_at = tuple(self.rows), self.last
        self.fill_grid()
        label = "单帧结果" if self.demo and not self.video else "清洗后桌面"
        self.headers[self.view][2].setText(f"{label}  ·  {len(self.presented)} 块" if self.last else label)
        self.snapshot.setEnabled(bool(self.presented))

    def save_snapshot(self):
        if not self.presented:
            return
        try:
            count = freeze(self.host, self.presented, stamp=self.presented_at, now=time.monotonic(),
                           stale=STALE, offline=self.demo, base_edge=self.base_edge)
        except Exception as exc:
            self.sync_result(str(exc), False)
            return
        self.sync_result(f"已同步 {count} 块到当前场景。尚未写盘，可在「场景」菜单撤销。", True)

    def sync_result(self, text, ok):
        self.feedback.setText(text)
        self.feedback.setStyleSheet("color:#006e62" if ok else "color:#9c3b20")
        self.feedback.show()
        self.hide_feedback.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        # 拖入、移出和重排会短暂隐藏控件，待这一轮布局完成再判断是否确实离开。
        C.QTimer.singleShot(0, self, self.release_hidden)

    def release_hidden(self):
        if not self.closed and not self.isVisible() and self.proc and (not self.demo or self.video):
            self.stop()

    def closeEvent(self, event):
        if not self.closed:
            self.closed = True
            self.ticker.stop()
            self.stop()
            self.session.close()
            # 关闭独立窗口后，从布局方案再次进入必须得到新会话。
            if self.isWindow():
                self.host.workspace.board.tools.discard("desk_cv", self)
        super().closeEvent(event)
