"""运动参数与离线曲线。窗口只读取设备描述、观察快照，维护本地参数。"""
from __future__ import annotations

from copy import deepcopy

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .hardware.curves import observation_series, preview_axis
from .hardware.curve_xh09 import PRESETS, preview_preset
from .hardware import profile_xh09
from .hardware.profiles import (
    CURVES, GROUPS, RANGES, default_profile, load_profile, pulses_per_turn, save_profile,
)


CURVE_NAMES = {"trapezoid": "平滑梯形", "quintic": "五次多项式", "flat": "恒速"}
METRICS = {
    "angle": "理论角度 (°)", "speed": "理论角速度 (°/s)",
    "acceleration": "理论角加速度 (°/s²)", "jerk": "理论加加速度 (°/s³)",
    "pulse": "离散指令角 (°)", "interval": "相邻脉冲间隔 (ms)", "xy": "腕心 XY (mm)",
}
FIELDS = {
    "step_deg": "步距角 (°)", "microsteps": "细分", "ratio": "减速比",
    "short_ms": "短程峰值间隔 (ms)", "long_ms": "长程峰值间隔 (ms)",
    "accel_ms": "梯形加速 (ms)", "decel_ms": "梯形减速 (ms)",
    "threshold_deg": "长程起点 (°)", "search_deg_s": "搜索参考 (°/s)", "average_deg_s": "实测均速 (°/s)",
    "short_curve": "短程", "long_curve": "长程",
}
GROUP_NAMES = {"hardware": "硬件换算", "planning": "软件规划", "measured": "手动登记 · 仅作参考"}
MODES = {"line": "直线往返", "circle": "画圆", "leg": "J1 分程", "elbow": "J2 往返",
         "sweep": "J1 自动往返", "jog": "单轴短程"}
SOURCE_NAMES = {"mock": "模拟测量", "measured": "编码器测量", "theory": "理论", "pulse": "离散"}
COLORS = ("#1268CC", "#D65E15")


def label(text=""):
    obj = W.QLabel(text)
    obj.setTextFormat(C.Qt.TextFormat.PlainText)
    obj.setWordWrap(True)
    return obj


def numeric(low, high, value, *, integer=False):
    box = W.QSpinBox() if integer else W.QDoubleSpinBox()
    if not integer:
        box.setDecimals(6)
    box.setRange(low, high)
    box.setValue(value)
    box.setKeyboardTracking(False)
    box.setAccelerated(True)
    return box


def button(text, slot):
    obj = W.QPushButton(text)
    obj.setAutoDefault(False)
    obj.clicked.connect(slot)
    return obj


def _sample(x, y):
    # 大行程按桶保留局部极值，以免短脉冲间隔在抽稀时消失。
    width = len(x)//1200
    if width < 3:
        return x, y
    blocks = y[:len(y)//width*width].reshape((-1, width))
    base = np.arange(len(blocks))*width
    ids = np.unique(np.r_[0, base + blocks.argmin(axis=1), base + blocks.argmax(axis=1),
                          np.arange(blocks.size, len(y)), len(y)-1])
    return x[ids], y[ids]


class CurvePlot(W.QWidget):
    """等比例 XY，或共用时间轴的逐轴曲线。悬停读回原始采样。"""
    def __init__(self):
        super().__init__()
        self.setMinimumSize(320, 200)
        self.setMouseTracking(True)
        self.setAccessibleName("运动曲线与采样读数")
        self.series = {}
        self.cursor = None

    def display(self, series, xy=False):
        self.series, self.xy, self.cursor = series, xy, None
        self.update()

    def mouseMoveEvent(self, event):
        self.cursor = event.position()
        self.update()

    def leaveEvent(self, event):
        self.cursor = None
        self.update()

    def paintEvent(self, event):
        painter = G.QPainter(self)
        try:
            self._draw(painter)
        finally:
            painter.end()

    def _draw(self, p):
        palette = self.palette()
        p.fillRect(self.rect(), palette.base())
        p.setPen(palette.text().color())
        if not self.series:
            p.drawText(self.rect(), C.Qt.AlignmentFlag.AlignCenter, "没有可绘制的数据")
            return
        series = list(self.series.values())
        fm = self.fontMetrics()
        h = fm.height()
        left = fm.horizontalAdvance("−999.999") + 12
        box = C.QRectF(self.rect()).adjusted(left, h*1.7, -left*.65, -h*2.8)
        x0, x1 = min(s.x.min() for s in series), max(s.x.max() for s in series)
        y0, y1 = min(s.y.min() for s in series), max(s.y.max() for s in series)
        dx = x1-x0 if x1-x0 > 1e-12 else 1.
        dy = y1-y0 if y1-y0 > 1e-12 else 1.
        if self.xy:
            scale = max(dx/box.width(), dy/box.height())*1.1
            dx, dy = scale*box.width(), scale*box.height()
        else:
            dy *= 1.12
        x0, y0 = .5*(x0+x1-dx), .5*(y0+y1-dy)
        sx, sy = box.width()/dx, box.height()/dy
        for i in range(5):
            f = i/4
            x, y = box.left()+f*box.width(), box.bottom()-f*box.height()
            p.setPen(palette.mid().color())
            p.drawLine(C.QPointF(x, box.top()), C.QPointF(x, box.bottom()))
            p.drawLine(C.QPointF(box.left(), y), C.QPointF(box.right(), y))
            p.setPen(palette.text().color())
            p.drawText(C.QRectF(1, y-h/2, box.left()-6, h),
                       C.Qt.AlignRight | C.Qt.AlignVCenter, f"{y0+f*dy:.5g}")
            p.drawText(C.QRectF(x-left*.5, box.bottom()+3, left, h),
                       C.Qt.AlignCenter, f"{x0+f*dx:.5g}")
        p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        hover = self.cursor and box.contains(self.cursor)
        readout = []
        legend_x = box.left()
        for i, (key, s) in enumerate(self.series.items()):
            x, y = _sample(s.x, s.y)
            if s.step:
                x, y = np.repeat(x, 2)[1:], np.repeat(y, 2)[:-1]
            px, py = box.left()+(x-x0)*sx, box.bottom()-(y-y0)*sy
            color = G.QColor(COLORS[i % len(COLORS)])
            pen = G.QPen(color, 1.8)
            if self.xy and key == "pulse":
                pen.setStyle(C.Qt.PenStyle.DashLine)
            p.setPen(pen)
            title = SOURCE_NAMES.get(key, key)
            p.drawText(C.QPointF(legend_x, h+1), title)
            legend_x += fm.horizontalAdvance(title)+20
            if len(px) == 1:
                p.drawEllipse(C.QPointF(px[0], py[0]), 3., 3.)
            else:
                p.drawPolyline(G.QPolygonF([C.QPointF(xi, yi) for xi, yi in zip(px, py)]))
            if hover:
                tx = x0+(self.cursor.x()-box.left())/sx
                ty = y0+(box.bottom()-self.cursor.y())/sy
                if self.xy:
                    j = np.argmin((s.x-tx)**2 + (s.y-ty)**2)
                elif s.step:
                    j = max(0, np.searchsorted(s.x, tx, side="right")-1)
                else:
                    j = np.argmin(np.abs(s.x-tx))
                dot = C.QPointF(box.left()+(s.x[j]-x0)*sx, box.bottom()-(s.y[j]-y0)*sy)
                p.setBrush(color)
                p.drawEllipse(dot, 3., 3.)
                readout.append(f"{title} ({s.x[j]:.5g}, {s.y[j]:.5g})")
        p.setPen(palette.text().color())
        text = "   ".join(readout) if readout else ("X / Y (mm)" if self.xy else "时间 (s)　·　悬停查看采样")
        p.drawText(C.QRectF(0, self.height()-h-2, self.width(), h), C.Qt.AlignCenter, text)


class MotionProfileDialog(W.QDialog):
    def __init__(self, service, parent=None):
        super().__init__(parent, C.Qt.WindowType.Window)
        self.setWindowTitle("运动参数与曲线预览 · ArmStudio")
        self.resize(940, 640)
        self.service = service
        self.trace = None
        self.profile = None
        self.updating = True
        top = W.QVBoxLayout(self)
        self.header = label()
        top.addWidget(self.header)
        row = W.QHBoxLayout()
        top.addLayout(row)
        self.axis = W.QComboBox()
        self.axis.currentIndexChanged.connect(self._show_axis)
        row.addWidget(self.axis, 1)
        row.addWidget(button("载入 JSON", self._load))
        row.addWidget(button("另存为", self._save))
        row.addWidget(button("恢复默认", self._reset))
        split = W.QSplitter(C.Qt.Orientation.Horizontal)
        top.addWidget(split, 1)
        self.tabs = W.QTabWidget()
        self.fields = {}
        self._profile_page()
        self._preset_page()
        self._observation_page()
        split.addWidget(self.tabs)
        right = W.QWidget()
        canvas = W.QVBoxLayout(right)
        canvas.setContentsMargins(3, 0, 0, 0)
        self.metric_box = W.QComboBox()
        for code, title in METRICS.items():
            self.metric_box.addItem(title, code)
        self.metric_box.currentIndexChanged.connect(self._chart)
        canvas.addWidget(self.metric_box)
        self.plot = CurvePlot()
        canvas.addWidget(self.plot, 1)
        self.summary = label()
        canvas.addWidget(self.summary)
        self.message = label()
        top.addWidget(self.message)
        split.addWidget(right)
        split.setChildrenCollapsible(False)
        split.setSizes([330, 600])
        self.tabs.currentChanged.connect(self._refresh)
        self._change_mode()
        self.updating = False
        self._sync()
        self.timer = C.QTimer(self)
        self.timer.timeout.connect(self._sync)
        self.timer.start(500)

    def _profile_page(self):
        scroll = W.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(240)
        inner = W.QWidget()
        form = W.QFormLayout(inner)
        form.setRowWrapPolicy(W.QFormLayout.RowWrapPolicy.WrapLongRows)
        self.delta = numeric(-36000., 36000., 45.)
        self.delta.valueChanged.connect(self._refresh)
        form.addRow("试算行程 (°)", self.delta)
        for group, fields in GROUPS.items():
            form.addRow(W.QLabel("— "+GROUP_NAMES[group]+" —"))
            for name in fields:
                if name.endswith("_curve"):
                    field = W.QComboBox()
                    for code in CURVES:
                        field.addItem(CURVE_NAMES[code], code)
                    field.currentIndexChanged.connect(self._edit)
                else:
                    low, high = RANGES[name]
                    field = numeric(-1. if name == "average_deg_s" else low, high, 1,
                                    integer=name == "microsteps")
                    if name == "average_deg_s":
                        field.setSpecialValueText("未登记")
                    field.valueChanged.connect(self._edit)
                self.fields[name] = field
                form.addRow(FIELDS[name], field)
        scroll.setWidget(inner)
        self.tabs.addTab(scroll, "单轴试算")

    def _preset_page(self):
        page = W.QWidget()
        form = W.QFormLayout(page)
        form.setRowWrapPolicy(W.QFormLayout.RowWrapPolicy.WrapLongRows)
        self.mode, self.preset = W.QComboBox(), W.QComboBox()
        for name, title in MODES.items():
            self.mode.addItem(title, name)
        self.mode.currentIndexChanged.connect(self._change_mode)
        self.preset.currentIndexChanged.connect(self._refresh)
        form.addRow("类型", self.mode)
        form.addRow("预设", self.preset)
        self.angle = numeric(0, 359, 90, integer=True)
        self.angle.valueChanged.connect(self._refresh)
        form.addRow("直线方向 (°)", self.angle)
        self.direction = W.QComboBox()
        self.direction.addItems(["A", "B"])
        self.direction.currentIndexChanged.connect(self._refresh)
        form.addRow("单轴方向", self.direction)
        form.addRow(label(profile_xh09.DESCRIPTION+
                          "\n\n本页预设独立于单轴试算参数。"
                          "预览不会确认真实起姿或检测净空。"))
        self.tabs.addTab(page, "固件预览")

    def _observation_page(self):
        page = W.QWidget()
        form = W.QVBoxLayout(page)
        form.addWidget(label("读取当前设备最近一次连接中最后一段有效历史反馈。"
                             "横轴从首个有效样本的主机时刻起算。与预演没有对时，单独显示。"
                             "没有测量时不会用脉冲数据代替。"))
        form.addWidget(button("读取观察快照", self._chart))
        form.addStretch()
        self.tabs.addTab(page, "反馈")

    def _change_mode(self):
        mode = self.mode.currentData()
        with C.QSignalBlocker(self.preset):
            self.preset.clear()
            for index, p in enumerate(PRESETS):
                if p.mode != mode:
                    continue
                detail = f"J{p.axis} · {p.size} 步 · {p.period_ms:g} ms" if p.axis else f"{p.size} mm"
                if mode == "circle":
                    detail = "R "+detail
                self.preset.addItem(f"{detail} · {CURVE_NAMES[p.curve]}", index)
        self.angle.setEnabled(mode == "line")
        self.direction.setEnabled(mode in ("leg", "jog"))
        self._refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync()

    def _sync(self):
        if self.profile is not None and not self.isVisible():
            return
        profile = self.service.motion_profile()
        if profile == self.profile:
            return
        self._show_profile(profile)

    def _show_profile(self, profile):
        self.profile = deepcopy(profile)
        previous = self.axis.currentData()
        with C.QSignalBlocker(self.axis):
            self.axis.clear()
            for key in profile["joints"]:
                self.axis.addItem(key, key)
            self.axis.setCurrentIndex(max(0, self.axis.findData(previous)))
        device = profile["device_id"]
        self.header.setText(f"{device} · 仅离线配置和预览，不写入固件，不改变模型或发送运动")
        self.tabs.setTabEnabled(1, profile_xh09.compatible(device, self.service.capabilities()["joints"]))
        self._show_axis()

    def _show_axis(self):
        self.updating = True
        entry = self.profile["joints"][self.axis.currentData()]
        for group, keys in GROUPS.items():
            for name in keys:
                field, value = self.fields[name], entry[group][name]
                if isinstance(field, W.QComboBox):
                    field.setCurrentIndex(field.findData(value))
                else:
                    field.setValue(-1. if value is None else value)
        self.updating = False
        self._refresh()

    def _edit(self):
        if self.updating:
            return
        obj = self.sender()
        profile = deepcopy(self.profile)
        entry = profile["joints"][self.axis.currentData()]
        for group, keys in GROUPS.items():
            for name in keys:
                if self.fields[name] is obj:
                    value = obj.currentData() if isinstance(obj, W.QComboBox) else obj.value()
                    entry[group][name] = None if name == "average_deg_s" and value < 0 else value
        self._apply(profile)

    def _apply(self, profile):
        if self.profile != self.service.motion_profile():
            self._show_profile(self.service.motion_profile())
            self.message.setText("设备或配置已变化，已刷新，未覆盖当前配置")
            return
        try:
            self.service.set_motion_profile(profile)
        except (RuntimeError, ValueError) as exc:
            self._show_profile(self.service.motion_profile())
            self.message.setText(str(exc))
            return
        self.message.clear()
        self._show_profile(profile)

    def _reset(self):
        self._apply(default_profile(self.profile["device_id"], self.profile["joints"]))

    def _save(self):
        snapshot = self.profile
        path = W.QFileDialog.getSaveFileName(self, "保存离线运动配置", "motion.json", "JSON (*.json)")[0]
        if path:
            try:
                save_profile(path, snapshot)
                self.message.setText("已保存离线配置 · "+path)
            except (ValueError, OSError) as exc:
                self.message.setText(str(exc))

    def _load(self):
        snapshot = self.profile
        path = W.QFileDialog.getOpenFileName(self, "载入离线运动配置", "", "JSON (*.json)")[0]
        if path:
            try:
                if self.profile != snapshot:
                    raise ValueError("配置已变化，请重新选择文件")
                self._apply(load_profile(path, snapshot["device_id"], snapshot["joints"]))
            except (ValueError, OSError, RecursionError) as exc:
                self.message.setText(str(exc))

    def _refresh(self):
        if self.updating:
            return
        page = self.tabs.currentIndex()
        self.metric_box.setVisible(page != 2)
        self.metric_box.model().item(self.metric_box.findData("xy")).setEnabled(page == 1)
        self.trace = None
        if page == 2:
            self._chart()
            return
        if page == 0 and self.metric_box.currentData() == "xy":
            self.metric_box.setCurrentIndex(0)
        name = self.axis.currentData()
        entry = self.profile["joints"][name]
        try:
            if page == 0:
                trace = preview_axis(self.profile, name, self.delta.value())
                note = (f"相对角 · {pulses_per_turn(entry['hardware']):.7g} 脉冲/圈 · "
                        f"搜索估时 {trace.search_s:.5g} s")
            else:
                preset = PRESETS[self.preset.currentData()]
                direction = ("A", "B")[self.direction.currentIndex()] if preset.mode in ("leg", "jog") else "A"
                trace = preview_preset(preset, angle=self.angle.value(), direction=direction)
                note = "名义总时间含准备、停顿及到位保持，未计外部确认与调度延迟"
        except ValueError as exc:
            self.plot.display({})
            self.summary.setText(str(exc))
            return
        self.trace = trace
        counts = " / ".join(f"{name} {len(e)}" for name, e in zip(trace.names, trace.edges_s))
        summary = [f"{CURVE_NAMES[trace.curve]} · 单程 {trace.leg_s:.7g} s · 总计 {trace.total_s:.7g} s",
                   f"{counts} 脉冲"]
        if trace.peak_deg_s is not None:
            summary.append(f"电机名义峰速 {trace.motor_rpm:.5g} rpm")
            summary.append(f"输出轴名义峰速 {trace.peak_deg_s:.5g}°/s · 单程均速 {trace.average_deg_s:.5g}°/s")
            summary.append(f"加速 {trace.accel_s:.5g} s · 减速 {trace.decel_s:.5g} s")
        else:
            summary.append("两轴共用时间采样，角导数由连续逆解差分估算")
        if trace.curve != "quintic":
            summary.append("理想突变点的冲激不画成有限峰值")
        self.summary.setText("\n".join([*summary, note]))
        self._chart()

    def _chart(self):
        if self.tabs.currentIndex() == 2:
            name = self.axis.currentData()
            data = observation_series(self.service.records(tail=5000), self.profile["device_id"], name)
            self.plot.display(data)
            self.summary.setText(f"{name} · 历史观察角度 (°)" if data else "没有有效的角度测量样本")
        elif self.trace is not None:
            metric = self.metric_box.currentData()
            self.plot.display(self.trace.series(metric), metric == "xy")
