"""V2 伸缩定位孔和底座位置的并排试算。"""
from copy import deepcopy
from pathlib import Path

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .v2_layout import HOLES, Layout, inspect_layout, prepare_pair, render_pair, save_variant


class _Job(C.QThread):
    result = error = None

    def __init__(self, parent, spec, folder):
        super().__init__(parent)
        self.project, self.spec, self.folder = deepcopy(parent.project), spec, folder

    def run(self):
        try:
            if self.folder is None:
                self.result = prepare_pair(self.project, self.spec)
            else:
                self.result = save_variant(self.project, self.spec, self.folder)
        except Exception as exc:
            self.error = str(exc)


def _xyz(values):
    return "  /  ".join(f"{x:.2f}" if abs(x) >= .005 else "0.00" for x in values)


class LayoutDialog(W.QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.setObjectName("v2LayoutDialog")
        self.setWindowTitle("V2 臂长与底座试排")
        self.project = deepcopy(host.project)
        self.origin = inspect_layout(self.project)
        self.sessions, self.job, self.saved = (), None, None
        self.applied = None
        layout = W.QVBoxLayout(self)
        layout.setSpacing(7)
        self.options = W.QWidget()
        row = W.QHBoxLayout(self.options)
        row.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.options)
        row.addWidget(W.QLabel("肩肘轴距"))
        self.length = W.QComboBox()
        self.length.setObjectName("upperLength")
        for length in HOLES:
            self.length.addItem(f"{length} mm", length)
        self.length.setCurrentIndex(self.length.findData(310 if self.origin.arm_mm == 300 else 300))
        row.addWidget(self.length)
        row.addSpacing(10)
        row.addWidget(W.QLabel("底座世界坐标 (mm)"))
        self.coords = []
        for axis, v in zip("XYZ", self.origin.base_mm):
            row.addWidget(W.QLabel(axis))
            field = W.QDoubleSpinBox()
            field.setObjectName("layoutBase" + axis)
            field.setRange(-10000, 10000)
            field.setValue(v)
            field.setSingleStep(10)
            self.coords.append(field)
            row.addWidget(field, 1)
        self.displayed = tuple(f.value() for f in self.coords)
        self.refresh = W.QPushButton("更新比较")
        self.refresh.setObjectName("compareLayout")
        self.refresh.clicked.connect(self.run)
        self.refresh.setDefault(True)
        row.addWidget(self.refresh)
        self.collision = W.QCheckBox("碰撞体")
        self.collision.setObjectName("layoutCollisions")
        self.collision.toggled.connect(self.draw)
        row.addWidget(self.collision)
        pair = W.QGridLayout()
        pair.setRowStretch(1, 1)
        layout.addLayout(pair, 1)
        self.views = []
        for column, caption in enumerate(("原工程", "试排副本")):
            pair.setColumnStretch(column, 1)
            header = W.QHBoxLayout()
            header.addWidget(W.QLabel(caption + "  ·  工程初姿"), 1)
            if self.views:
                self.blink = W.QPushButton("按住看原位")
                self.blink.setObjectName("compareOriginal")
                self.blink.setAutoDefault(False)
                self.blink.pressed.connect(lambda: self.fit_images(True))
                self.blink.released.connect(self.fit_images)
                header.addWidget(self.blink)
            pair.addLayout(header, 0, column)
            image = W.QLabel("正在加载模型…")
            image.setAlignment(C.Qt.AlignCenter)
            image.setMinimumSize(310, 138)
            image.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Ignored)
            self.views.append(image)
            pair.addWidget(image, 1, column)
        self.images = []
        self.table = W.QTableWidget(7, 3)
        self.table.setObjectName("layoutComparison")
        self.table.setHorizontalHeaderLabels(["项目", "原工程", "试排副本"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setMinimumSectionSize(19)
        self.table.verticalHeader().setDefaultSectionSize(23)
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.Stretch)
        self.table.setFixedHeight(7*23 + self.table.horizontalHeader().sizeHint().height() + 10)
        self.table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table)
        self.status = W.QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(C.Qt.PlainText)
        self.status.setObjectName("layoutStatus")
        layout.addWidget(self.status)
        note = W.QLabel("同尺度比较。上臂型材始终为 200 mm，连同肘座滑移。惯量按零件清单估算。"
                       "底座单独平移，桌面不动，需另核对安装面、布线和碰撞。仅复制已保存的文件。")
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = W.QDialogButtonBox()
        self.save = buttons.addButton("另存试排工程…", W.QDialogButtonBox.ActionRole)
        self.save.setObjectName("saveV2Layout")
        self.save.clicked.connect(self.choose)
        self.open_button = buttons.addButton("打开新工程", W.QDialogButtonBox.ActionRole)
        self.open_button.setVisible(False)
        self.open_button.clicked.connect(self.accept)
        self.done_button = buttons.addButton("关闭", W.QDialogButtonBox.RejectRole)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.length.currentIndexChanged.connect(self.dirty)
        for field in self.coords:
            field.valueChanged.connect(self.dirty)
        size = self.screen().availableGeometry().size()
        self.resize(min(size.width() - 30, 1060), min(size.height() - 65, 705))
        self.run()

    def selection(self):
        return Layout(self.length.currentData(), tuple(
            original if f.value() == shown else f.value()
            for f, original, shown in zip(self.coords, self.origin.base_mm, self.displayed)))

    def dirty(self):
        self.save.setEnabled(False)
        self.open_button.hide()
        self.status.setText("参数已修改。请点击“更新比较”重新生成右侧模型。")

    def run(self, *, folder=None):
        if self.job is not None:
            return
        spec = self.selection()
        if folder and spec != self.applied:
            raise ValueError("请先更新比较")
        self.options.setEnabled(False)
        self.save.setEnabled(False)
        self.done_button.setEnabled(False)
        self.open_button.hide()
        self.status.setText("正在另存工程…" if folder else "正在编译两个独立模型并试转肩轴…")
        self.job = _Job(self, spec, folder)
        self.job.finished.connect(self.loaded)
        self.job.start()

    def loaded(self):
        job, self.job = self.job, None
        self.options.setEnabled(True)
        self.done_button.setEnabled(True)
        job.deleteLater()
        if job.error is not None:
            self.status.setText("未完成 · " + job.error)
            self.save.setEnabled(job.folder is not None)
            return
        if job.folder is not None:
            self.saved = job.result
            self.open_button.show()
            self.status.setText("已另存到 " + str(self.saved.root))
            return
        for session in self.sessions:
            session.close()
        self.sessions, reports = job.result
        self.applied = job.spec
        self.reports = reports
        self.draw()
        for r, (label, display) in enumerate((
                ("肩肘轴距 / 定位孔距端面 (mm)", lambda d: f'{d["length_mm"]}  /  {d["hole_mm"]}'),
                ("底座 XYZ (mm)", lambda d: _xyz(d["base_mm"])),
                ("肘轴 XYZ (mm)", lambda d: _xyz(d["elbow_mm"])),
                ("裸臂端面 XYZ (mm)", lambda d: _xyz(d["endpoint_mm"])),
                ("上臂局部质心 XYZ (mm)", lambda d: _xyz(d["upper_com_mm"])),
                ("上臂质心惯量 Izz (kg·m²)", lambda d: f'{d["upper_izz_kg_m2"]:.7f}'),
                (f'指令 J1 55° · {reports[0]["probe_s"]:.3f} s 反馈', lambda d: f'{d["probe_j1_deg"]:.3f}°'))):
            for col, text in enumerate((label, *(display(report) for report in reports))):
                item = W.QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(r, col, item)
        change = np.subtract(reports[1]["endpoint_mm"], reports[0]["endpoint_mm"])
        message = f"初姿端面位移 {np.linalg.norm(change):.2f} mm，世界 XYZ 增量为 {_xyz(change)} mm。"
        if self.applied.base_mm[2] != self.origin.base_mm[2]:
            message += "  Z 已改变，当前不生成垫块或支架。"
        self.status.setText(message)
        self.save.setEnabled(True)

    def draw(self):
        if not self.sessions:
            return
        try:
            self.images = [G.QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.strides[0],
                                    G.QImage.Format_RGB888).copy()
                           for rgb in render_pair(self.sessions, self.collision.isChecked())]
            self.fit_images()
        except Exception as exc:
            self.images = []
            for view in self.views:
                view.setText("三维图像不可用 · " + str(exc))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_images()

    def fit_images(self, previous=False):
        size = self.views[0].size().boundedTo(self.views[1].size())
        for label, image in zip(self.views, self.images):
            if previous:
                image = self.images[0]
            label.setPixmap(G.QPixmap.fromImage(image).scaled(
                size, C.Qt.KeepAspectRatio, C.Qt.SmoothTransformation))

    def choose(self):
        folder = W.QFileDialog.getExistingDirectory(
            self, "请在原工程外选择空目录", str(self.project.root.parent))
        if folder:
            self.run(folder=Path(folder))

    def done(self, result):
        if self.job is not None:
            return
        for session in self.sessions:
            session.close()
        self.sessions = ()
        super().done(result)


def compare_v2_layout(host):
    if host.runner.active or host.session.teach.active or host.session.recording_reference():
        raise ValueError("请先结束脚本、示教和相机录像，再另存试排工程")
    dlg = LayoutDialog(host)
    try:
        if dlg.exec() and dlg.saved:
            return host.open_project(dlg.saved.root / "project.json")
    finally:
        dlg.deleteLater()
