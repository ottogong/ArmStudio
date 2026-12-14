"""三色方块引导采样。画面、命令处理与配置保存由视觉清洗工具负责。"""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W


COLORS = {"R": ("红色", "#d4483c"), "G": ("绿色", "#258451"), "B": ("蓝色", "#246abb")}


def _swatch(widget, rgb):
    tile = G.QPixmap(widget.size())
    tile.fill(G.QColor(*map(int, rgb)) if rgb is not None else G.QColor("#e6edf3"))
    widget.setPixmap(tile)


def _reading(rgb, hue):
    channels = " / ".join(str(int(x)) for x in rgb) if rgb is not None else "—"
    return f"RGB  {channels}     H  {int(hue) if hue is not None else '—'}"


class _Preview(W.QLabel):
    def __init__(self):
        super().__init__(alignment=C.Qt.AlignCenter, objectName="camera")
        self.source = G.QPixmap()
        self.setMinimumSize(240, 150)
        self.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Ignored)

    def show_frame(self, pixmap):
        self.source = G.QPixmap(pixmap)
        if self.source.isNull():
            self.setText("等待相机画面…")
        else:
            self.setPixmap(self.source.scaled(self.contentsRect().size(), C.Qt.KeepAspectRatio,
                                              C.Qt.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.source.isNull():
            self.show_frame(self.source)


class HueDialog(W.QDialog):
    def __init__(self, parent, send_command, current_profile=None):
        super().__init__(parent)
        self.send_command = send_command
        self._saving = False
        self._error = ""
        self._count = 0
        self._ready = False
        self.setWindowTitle("三色方块自动校准 · ArmStudio")
        bounds = self.screen().availableGeometry()
        self.resize(min(1060, bounds.width()-48), min(650, bounds.height()-72))
        self.setStyleSheet("""
            QDialog { background:#f4f7fa; }
            QLabel, QPushButton, QProgressBar {
                font-family:"Microsoft YaHei UI"; font-size:14px; color:#1f374c; }
            QLabel#step { font-size:24px; font-weight:700; }
            QLabel#count { font-size:18px; font-weight:600; color:#087265; }
            QLabel#minor { color:#526a7e; font-size:13px; }
            QLabel#name { font-weight:600; }
            QLabel#camera { background:#142637; color:#e7f1f8; border-radius:6px; }
            QLabel#status { color:#00695f; font-size:16px; font-weight:600; }
            QLabel#failure { color:#a53322; font-size:15px; font-weight:600; }
            QFrame#samples { background:white; border:1px solid #d5e0e8; border-radius:7px; }
            QPushButton { padding:7px 13px; border:1px solid #bdcdda; border-radius:6px; background:white; }
            QPushButton:hover { background:#e3f2f0; border-color:#168579; }
            QPushButton#apply { background:#00786c; border-color:#00786c; color:white; font-weight:600; }
            QPushButton:disabled, QPushButton#apply:disabled {
                background:#e5ebf1; color:#8494a3; border-color:#d8e1e9; }
            QProgressBar { background:#d8e5ea; border:none; border-radius:4px; }
            QProgressBar::chunk { background:#068a79; border-radius:4px; }
        """)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(9)
        header = W.QHBoxLayout()
        self.target = W.QLabel()
        self.target.setFixedSize(26, 26)
        self.step = W.QLabel(objectName="step")
        self.count = W.QLabel(objectName="count")
        header.addWidget(self.target)
        header.addWidget(self.step, 1)
        header.addWidget(self.count)
        layout.addLayout(header)
        hint = W.QLabel("固定相机白平衡和光线。每次让对应方块的顶面盖住中央框，手移开后保持不动，程序会自动采样。")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        body = W.QHBoxLayout()
        layout.addLayout(body, 1)
        self.preview = _Preview()
        body.addWidget(self.preview, 1)
        panel = W.QFrame(objectName="samples")
        panel.setFixedWidth(258)
        body.addWidget(panel)
        column = W.QVBoxLayout(panel)
        column.setContentsMargins(13, 10, 13, 10)
        column.setSpacing(4)
        column.addWidget(W.QLabel("实测颜色    ·    色相 H 为 0–179", objectName="name"))
        self.swatches, self.values, self.bands = {}, {}, {}
        for key, (name, _) in COLORS.items():
            column.addStretch()
            row = W.QHBoxLayout()
            self.swatches[key] = tile = W.QLabel()
            tile.setFixedSize(25, 25)
            row.addWidget(tile)
            row.addWidget(W.QLabel(name, objectName="name"))
            row.addStretch()
            self.bands[key] = W.QLabel(objectName="minor")
            row.addWidget(self.bands[key])
            column.addLayout(row)
            self.values[key] = W.QLabel(objectName="minor")
            column.addWidget(self.values[key])
        column.addStretch()
        column.addWidget(W.QLabel("点「采用校准结果」后保存采样。", objectName="minor"))

        readings = W.QHBoxLayout()
        layout.addLayout(readings)
        self.reading_label = W.QLabel("中央框实时值", objectName="minor")
        readings.addWidget(self.reading_label)
        self.live_tile = W.QLabel()
        self.live_tile.setFixedSize(22, 22)
        readings.addWidget(self.live_tile)
        self.live = W.QLabel()
        readings.addWidget(self.live, 1)
        self.percent = W.QLabel(objectName="minor")
        readings.addWidget(self.percent)
        self.progress = W.QProgressBar(textVisible=False, maximum=100)
        self.progress.setFixedSize(155, 9)
        readings.addWidget(self.progress)
        self.status = W.QLabel(objectName="status")
        self.status.setWordWrap(True)
        self.status.setTextFormat(C.Qt.PlainText)
        layout.addWidget(self.status)
        controls = W.QHBoxLayout()
        layout.addLayout(controls)

        def button(label, command):
            item = W.QPushButton(label)
            item.setAutoDefault(False)
            item.clicked.connect(lambda: self._command(command))
            controls.addWidget(item)
            return item

        self.undo = button("重采上一色", "undo")
        self.restart = button("从头采集", "restart")
        self.default = button("恢复默认阈值", "default")
        self.default.setVisible(current_profile is not None)
        controls.addStretch()
        self.cancel = W.QPushButton("取消")
        self.cancel.setAutoDefault(False)
        self.cancel.clicked.connect(self.reject)
        controls.addWidget(self.cancel)
        self.apply = button("采用校准结果", "apply")
        self.apply.setObjectName("apply")
        self.waiting("等待 USB 相机送来第一帧…")

    def _controls(self):
        self.undo.setEnabled(self._count > 0 and not self._saving)
        self.restart.setEnabled(self._count > 0 and not self._saving)
        self.apply.setEnabled(self._ready and not self._saving)
        self.default.setEnabled(not self.default.isHidden() and not self._saving)

    def _command(self, command):
        self._error = ""
        self._saving = command in ("apply", "default")
        if not self._saving:
            self._ready = False
        self._controls()
        self._message("正在保存…" if self._saving else "等待新的采样画面…")
        try:
            self.send_command(command)
        except Exception as exc:
            self.show_error(str(exc))

    def _message(self, text):
        name = "failure" if self._error else "status"
        if self.status.objectName() != name:
            self.status.setObjectName(name)
            self.status.style().unpolish(self.status)
            self.status.style().polish(self.status)
        self.status.setText(self._error or ("正在保存…" if self._saving else text))

    def show_error(self, message):
        self._saving = False
        self._error = str(message)
        self._message("")
        self._controls()

    def waiting(self, message):
        self._error = ""
        self.update_sample(G.QPixmap(), {"message": message})

    def update_sample(self, pixmap: G.QPixmap, data: dict):
        self.preview.show_frame(pixmap)
        samples = {sample["color"]: sample for sample in data.get("samples", [])}
        self._count = len(samples)
        self._ready = self._count == 3 and data.get("profile") is not None
        expected = next((c for c in COLORS if c not in samples), None)
        self.count.setText(f"已采 {self._count} / 3")
        self.target.setVisible(expected in COLORS and not pixmap.isNull())
        if pixmap.isNull():
            self.step.setText("等待相机画面")
        elif expected in COLORS:
            name, color = COLORS[expected]
            _swatch(self.target, G.QColor(color).getRgb()[:3])
            self.step.setText(("请换上" if samples else "请放入") + name + "方块")
        else:
            self.step.setText("三色已采齐，请核对后采用" if self._ready else "请检查三色采样结果")

        ranges = data.get("ranges") or {}
        for key in COLORS:
            sample = samples.get(key)
            _swatch(self.swatches[key], sample["rgb"] if sample else None)
            self.values[key].setText(_reading(sample["rgb"], sample["h"]) if sample else "尚未采样")
            if sample and key in ranges:
                label = "H  " + "、".join(f"{lo}–{hi}" for lo, hi in ranges[key])
            else:
                label = "已采集" if sample else ("本次采集" if key == expected and not pixmap.isNull() else "")
            self.bands[key].setText(label)
        self.reading_label.setText("末次采样值" if self._ready else "中央框实时值")
        reading = samples["B"] if self._ready else data
        rgb = reading.get("rgb")
        _swatch(self.live_tile, rgb)
        self.live.setText(_reading(rgb, reading.get("h")))
        value = 100 if self._ready else round(100 * max(0., min(1., data.get("progress", 0))))
        if data.get("captured") and expected:
            value = 0  # 刚收下上一色，下一色的稳定进度尚未开始。
        self.progress.setValue(value)
        self.percent.setText("采样完成" if self._ready else f"稳定采样  {value}%")
        self._message(data.get("message") or ("可采用结果，也可重新采样。" if self._ready else "等待方块放稳…"))
        self._controls()
