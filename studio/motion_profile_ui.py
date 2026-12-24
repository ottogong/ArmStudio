"""运动参数与离线曲线。窗口只读取设备描述、观察快照，维护本地参数。"""
from __future__ import annotations

from copy import deepcopy

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .hardware.curves import observation_series
from .hardware.preview import provider
from .hardware.profiles import CURVES, default_profile, load_profile, pulses_per_turn, save_profile
from .hardware_fields import make_field, read_field
from .hardware_text import tr
from .interface_resources import theme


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
        self.language = "zh"
        self.colors = tuple(theme("light")["chart"].values())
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
            p.drawText(self.rect(), C.Qt.AlignmentFlag.AlignCenter, tr("no_sample", self.language))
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
            color = G.QColor(self.colors[i % len(self.colors)])
            pen = G.QPen(color, 1.8)
            if self.xy and key == "pulse":
                pen.setStyle(C.Qt.PenStyle.DashLine)
            p.setPen(pen)
            title = tr("source_"+key, self.language) if key in ("theory", "mock", "measured", "pulse") else key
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
        text = "   ".join(readout) if readout else ("X / Y (mm)" if self.xy else tr("hover_time", self.language))
        p.drawText(C.QRectF(0, self.height()-h-2, self.width(), h), C.Qt.AlignCenter, text)


class MotionProfileDialog(W.QDialog):
    def __init__(self, service, parent=None):
        super().__init__(parent, C.Qt.WindowType.Window)
        self.setWindowTitle("运动参数与曲线预览 · ArmStudio")
        self.resize(940, 640)
        self.language = "zh"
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
        self.actions = [button("", f) for f in (self._load, self._save, self._reset)]
        for item in self.actions:
            row.addWidget(item)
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
        self.updating = False
        self._sync()
        self.timer = C.QTimer(self)
        self.timer.timeout.connect(self._sync)
        self.timer.start(500)

    def _profile_page(self):
        self.scroll = W.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setMinimumWidth(240)
        self.tabs.addTab(self.scroll, "")

    def _build_profile(self):
        inner = W.QWidget()
        self.form = form = W.QFormLayout(inner)
        form.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        self.delta = numeric(*self.model.delta)
        self.delta.valueChanged.connect(self._refresh)
        form.addRow(" ", self.delta)
        self.fields, self.group_titles = {}, {}
        for group, fields in self.model.groups.items():
            title = self.group_titles[group] = W.QLabel()
            form.addRow(title)
            for name in fields:
                if name.endswith("_curve"):
                    field = W.QComboBox()
                    for code in CURVES:
                        field.addItem(code, code)
                    field.currentIndexChanged.connect(self._edit)
                else:
                    low, high = self.model.ranges[name]
                    field = numeric(-1. if name == "average_deg_s" else low, high, 1,
                                    integer=name == "microsteps")
                    field.valueChanged.connect(self._edit)
                self.fields[name] = field
                form.addRow(" ", field)
        self.scroll.setWidget(inner)
        self.metric_box.clear()
        for code in self.model.metrics:
            self.metric_box.addItem(code, code)
        self.tabs.setTabEnabled(1, bool(self.model.modes))
        with C.QSignalBlocker(self.mode):
            self.mode.clear()
            for code in self.model.modes:
                self.mode.addItem(code, code)
        self._change_mode()
        self.set_language(self.language)

    def _preset_page(self):
        page = W.QWidget()
        self.preset_form = form = W.QFormLayout(page)
        form.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        self.mode, self.preset = W.QComboBox(), W.QComboBox()
        self.mode.currentIndexChanged.connect(self._change_mode)
        self.preset.currentIndexChanged.connect(self._refresh)
        form.addRow(" ", self.mode)
        form.addRow(" ", self.preset)
        self.params = W.QFormLayout()
        self.params.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        form.addRow(self.params)
        self.description = label()
        form.addRow(self.description)
        self.tabs.addTab(page, "")

    def _observation_page(self):
        page = W.QWidget()
        form = W.QVBoxLayout(page)
        self.observation_note = label()
        form.addWidget(self.observation_note)
        self.read = button("", self._chart)
        form.addWidget(self.read)
        form.addStretch()
        self.tabs.addTab(page, "")

    def set_theme(self, name):
        self.plot.colors = tuple(theme(name)["chart"].values())
        self.plot.update()

    def _tr(self, key):
        return tr(key, self.language)

    def set_language(self, language):
        self.language = self.plot.language = language
        self.plot.update()
        self.setWindowTitle(self._tr("hardware_profile") + " · ArmStudio")
        for i, name in enumerate(("trial", "preview", "observation")):
            self.tabs.setTabText(i, self._tr(name))
        for widget, key in zip(self.actions, ("load_settings", "save_settings", "reset_settings")):
            widget.setText(self._tr(key))
        self.read.setText(self._tr("read_snapshot"))
        self.observation_note.setText(self._tr("observation_note"))
        self.header.setText(self.profile["device_id"] + " · " + self._tr("profile_info_"+self.model.unit))
        self.form.labelForField(self.delta).setText(self._tr("delta_"+self.model.unit))
        for group, title in self.group_titles.items():
            title.setText("— " + self._tr("group_"+group)+" —")
        for name, field in self.fields.items():
            self.form.labelForField(field).setText(self._tr("param_"+name))
            if isinstance(field, W.QComboBox):
                for i in range(field.count()):
                    field.setItemText(i, self._tr(field.itemData(i)))
            elif name == "average_deg_s":
                field.setSpecialValueText(self._tr("unmeasured"))
        unit = "°" if self.model.unit == "deg" else self.model.unit
        for i in range(self.metric_box.count()):
            self.metric_box.setItemText(i, self._tr("metric_"+self.metric_box.itemData(i)).format(unit))
        for i, spec in enumerate(self.model.modes.values()):
            self.mode.setItemText(i, self._tr(spec["title"]))
        self.preset_form.labelForField(self.mode).setText(self._tr("mode"))
        self.preset_form.labelForField(self.preset).setText(self._tr("preset"))
        self.description.setText(self.model.description[language == "en"]+"\n"+self._tr("preview_only"))
        self._preset_labels()
        self._refresh()

    def _preset_labels(self):
        if not self.model.modes:
            return
        mode = self.model.modes[self.mode.currentData()]
        for i, (_, detail, curve) in enumerate(mode["options"]):
            self.preset.setItemText(i, detail + " · " + self._tr(curve))
        for key, field in self.preview_fields.items():
            self.params.labelForField(field).setText(self._tr(key))

    def _change_mode(self):
        while self.params.rowCount():
            self.params.removeRow(0)
        self.preview_fields = {}
        mode = self.model.modes.get(self.mode.currentData())
        with C.QSignalBlocker(self.preset):
            self.preset.clear()
            if not mode:
                return
            for index, detail, curve in mode["options"]:
                self.preset.addItem(detail, index)
        self.preset_form.setRowVisible(self.preset, bool(mode["options"]))
        for key, spec in mode["fields"].items():
            field = make_field(key, spec, self._tr)
            self.preview_fields[key] = field
            self.params.addRow(self._tr(key), field)
            signal = field.currentIndexChanged if isinstance(field, W.QComboBox) else field.valueChanged
            signal.connect(self._refresh)
        self.angle = self.preview_fields.get("angle")  # V3.2.1 widget compatibility
        self._preset_labels()
        self._refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync()

    def _sync(self):
        if self.profile is not None and not self.isVisible():
            return
        profile = self.service.motion_profile()
        if profile == self.profile:
            if self.model.follows_position and self.tabs.currentIndex() == 1:
                status = self.service.status()
                position = (status["motion_id"], status["state"], status["sample_time_s"])
                if position != getattr(self, "_last_position", None):
                    self._last_position = position
                    self._refresh()
            return
        self._show_profile(profile)

    def _show_profile(self, profile):
        self.updating = True
        change = self.profile is None or profile["device_id"] != self.profile["device_id"] or (
            tuple(profile["joints"]) != tuple(self.profile["joints"]))
        self.profile = deepcopy(profile)
        if change:
            self.model = provider(self.service.capabilities())
            self._build_profile()
        previous = self.axis.currentData()
        with C.QSignalBlocker(self.axis):
            self.axis.clear()
            for key in profile["joints"]:
                self.axis.addItem(key, key)
            self.axis.setCurrentIndex(max(0, self.axis.findData(previous)))
        self._show_axis()

    def _show_axis(self):
        self.updating = True
        entry = self.profile["joints"][self.axis.currentData()]
        for group, keys in self.model.groups.items():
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
        for group, keys in self.model.groups.items():
            for name in keys:
                if self.fields[name] is obj:
                    value = obj.currentData() if isinstance(obj, W.QComboBox) else obj.value()
                    entry[group][name] = None if name == "average_deg_s" and value < 0 else value
        self._apply(profile)

    def _apply(self, profile):
        if self.profile != self.service.motion_profile():
            self._show_profile(self.service.motion_profile())
            self.message.setText(self._tr("profile_stale"))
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
        path = W.QFileDialog.getSaveFileName(self, self._tr("profile_save"), "motion.json", "JSON (*.json)")[0]
        if path:
            try:
                save_profile(path, snapshot)
                self.message.setText(self._tr("profile_saved")+" · "+path)
            except (ValueError, OSError) as exc:
                self.message.setText(str(exc))

    def _load(self):
        snapshot = self.profile
        path = W.QFileDialog.getOpenFileName(self, self._tr("profile_load"), "", "JSON (*.json)")[0]
        if path:
            try:
                if self.profile != snapshot:
                    raise ValueError(self._tr("profile_changed"))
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
        try:
            if page == 0:
                trace = self.model.single(self.profile, name, self.delta.value())
            else:
                params = {key: read_field(field) for key, field in self.preview_fields.items()}
                trace = self.model.synchronized(self.profile, self.mode.currentData(), self.preset.currentData(),
                                                params, self.service.status())
        except ValueError as exc:
            self.plot.display({})
            self.summary.setText(str(exc))
            return
        self.trace = trace
        summary = [f"{self._tr(trace.curve)} · {self._tr('total_time')} {trace.total_s:.7g} s"]
        if hasattr(trace, "edges_s"):
            counts = " / ".join(f"{n} {len(e)}" for n, e in zip(trace.names, trace.edges_s))
            summary.append(f"{counts} STEP · {self._tr('leg_time')} {trace.leg_s:.7g} s")
            if trace.peak_deg_s is not None:
                summary.append(self._tr("peak_info").format(trace.motor_rpm, trace.peak_deg_s, trace.average_deg_s))
                summary.append(self._tr("ramp_info").format(trace.accel_s, trace.decel_s))
            else:
                summary.append(self._tr("synchronized"))
            if page == 0:
                hardware = self.profile["joints"][name]["hardware"]
                summary.append(self._tr("estimate").format(pulses_per_turn(hardware), trace.search_s))
            else:
                summary.append(self._tr("nominal"))
            if trace.curve != "quintic":
                summary.append(self._tr("jerk_note"))
        else:
            summary.append(" · ".join(f"{n} {trace.position[0, i]:g} → {trace.position[-1, i]:g} mm"
                                      for i, n in enumerate(trace.names)))
            summary.append(f"{self._tr('speed_mm_s')} {np.linalg.norm(trace.speed, axis=1).max():.6g} mm/s")
        self.summary.setText("\n".join(summary))
        self._chart()

    def _chart(self):
        if self.updating:
            return
        if self.tabs.currentIndex() == 2:
            name = self.axis.currentData()
            data = observation_series(self.service.records(tail=5000), self.profile["device_id"], name, self.model.unit)
            self.plot.display(data)
            self.summary.setText(f"{name} · {self._tr('observation')} ({self.model.unit})" if data else self._tr("no_sample"))
        elif self.trace is not None:
            metric = self.metric_box.currentData()
            self.plot.display(self.trace.series(metric), metric == "xy")
