"""Dockable, read-only hardware observer and experiment player."""
from bisect import bisect_right
from collections import deque
import json
from pathlib import Path
from time import monotonic

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .hardware.d2f_model import ELBOW_ID
from .hardware.feedback import MAX_SAMPLES, SOURCES, Observer, Projection, Trace, positions, units
from .hardware.feedback import expand_d2f7
from .hardware.feedback_io import load_trace, save_trace
from .hardware_text import tr
from .interface_resources import text as ui_text, theme
from .ui_widgets import Viewport
from .viewport_ghosts import PosePreview


LABELS = {"target": "目标", "simulation": "仿真", "commanded": "指令推算", "measured": "测量"}
COLORS = {"target": "#9665ed", "simulation": "#3185c5", "commanded": "#d97812", "measured": "#079571"}
METRICS = {"angle": "角度 (°)", "velocity": "角速度 (°/s)", "acceleration": "角加速度 (°/s²)",
           "pulses": "累计脉冲 (次)", "error": "测量 − 指令 (°)", "xy": "末端 XY (mm)"}


def _format(value):
    return "—" if value is None else f"{value:.3f}"


def _label():
    label = W.QLabel()
    label.setWordWrap(True)
    label.setTextFormat(C.Qt.PlainText)
    return label


class Curves(W.QWidget):
    """Plot A/B on independent elapsed time bases, without pairing experimental samples."""

    seek = C.Signal(float)
    colors = theme()
    language = "zh"

    def __init__(self):
        super().__init__()
        self.setMinimumSize(220, 140)
        self.series = []
        self.cursor = None
        self.bounds = None
        self.key = None

    def prepare(self, traces, sources, axis, metric, projection, unit, caption):
        key = (traces, sources, axis, metric, projection, unit, caption)
        if key == self.key:
            return
        self.key, self.series = key, []
        self.xy = metric == "xy"
        self.units = caption
        for secondary, trace in enumerate(traces):
            if trace is None:
                continue
            for source in sources:
                if metric in ("pulses", "error", "sensor") and source != ("commanded" if metric == "pulses" else "measured"):
                    continue
                if self.xy:
                    # Bound FK work on long experiments. A break or an absent observation ends a stroke.
                    stride = max(1, len(trace.frames)//1200)
                    points = [projection.xy(frame, source) if i % stride == 0 or i == len(trace.frames)-1
                              else False if positions(frame, source) else None
                              for i, frame in enumerate(trace.frames)]
                else:
                    points = [None if value is None else (time, value)
                              for time, value in zip(trace.times, trace.values(source, axis, metric, unit))]
                self.series.append((source, secondary, points, trace.breaks))
        valid = [point for _, _, points, _ in self.series for point in points if point]
        self.bounds = None
        if valid:
            x, y = zip(*valid)
            x0, x1 = (min(x), max(x)) if self.xy else (0., max(t.times[-1] for t in traces if t))
            self.bounds = x0, x1, min(y), max(y)
        self.update()

    def mousePressEvent(self, event):
        if self.bounds and hasattr(self, "box") and not self.xy:
            fraction = (event.position().x() - self.box.left()) / self.box.width()
            self.seek.emit(max(0., min(1., fraction)) * self.bounds[1])

    def paintEvent(self, event):
        with G.QPainter(self) as p:
            p.fillRect(self.rect(), G.QColor(self.colors["surface"]))
            p.setPen(G.QColor(self.colors["foreground"]))
            if self.bounds is None:
                p.drawText(self.rect(), C.Qt.AlignCenter, ui_text("feedback.empty", self.language))
                return
            p.setRenderHint(G.QPainter.Antialiasing)
            box = self.box = C.QRectF(self.rect()).adjusted(68, 32, -36, -30)
            x0, x1, y0, y1 = self.bounds
            dx, dy = max(1e-6, x1-x0), max(1e-6, y1-y0)
            if self.xy:
                scale = max(dx/box.width(), dy/box.height())
                dx, dy = box.width()*scale, box.height()*scale
            x0, y0 = (x1+x0-dx)/2, (y1+y0-dy)/2

            def screen(x, y):
                return C.QPointF(box.left() + (x-x0)*box.width()/dx, box.bottom() - (y-y0)*box.height()/dy)

            for i in range(5):
                fraction = i/4
                x, y = x0+fraction*dx, y0+fraction*dy
                point = screen(x, y)
                p.setPen(G.QColor(self.colors["border"]))
                p.drawLine(C.QPointF(box.left(), point.y()), C.QPointF(box.right(), point.y()))
                p.setPen(G.QColor(self.colors["foreground"]))
                p.drawText(C.QRectF(0, point.y()-9, 62, 18), C.Qt.AlignRight | C.Qt.AlignVCenter, f"{y:.5g}")
                if i % 2 == 0:
                    p.drawText(C.QRectF(point.x()-45, box.bottom()+4, 90, 22), C.Qt.AlignCenter, f"{x:.5g}")
            p.drawText(8, 15, self.units + (" · X / Y" if self.xy else " · "+ui_text("feedback.elapsed", self.language)))
            for source, secondary, points, breaks in self.series:
                pen = G.QPen(G.QColor(self.colors["feedback"][source]), 1.8, C.Qt.DashLine if secondary else C.Qt.SolidLine)
                p.setPen(pen)
                path = G.QPainterPath()
                active = False
                for i, point in enumerate(points):
                    if i in breaks or point is None:
                        active = False
                    if not point:
                        continue
                    pixel = screen(*point)
                    if active:
                        path.lineTo(pixel)
                    else:
                        path.moveTo(pixel)
                        p.drawPoint(pixel)
                    active = True
                p.drawPath(path)
                if not secondary and self.cursor is not None and self.cursor < len(points) and points[self.cursor]:
                    p.drawEllipse(screen(*points[self.cursor]), 3, 3)


class HardwareFeedbackDialog(W.QDialog):
    """An observer. Its lifespan has no effect on port ownership or motion authority."""

    def __init__(self, service, session, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("hardware_feedback") + " · ArmStudio")
        self.resize(790, 735)
        self.language = "zh"
        self.service = service
        self.preview = None
        self.a = self.b = self.playing = self.capture = None
        self._engaged = False
        self.recent = deque(maxlen=400)  # ~32 s, a full S90 round trip at the 80 ms display cadence
        root = W.QVBoxLayout(self)

        def buttons(*entries):
            row = W.QHBoxLayout()
            root.addLayout(row)
            for key, title, callback in entries:
                button = W.QPushButton(title, objectName="feedback_"+key, autoDefault=False)
                row.addWidget(button)
                button.clicked.connect(callback)
                setattr(self, key, button)

        buttons(("live", "回到实时", self.go_live), ("record", "开始录制", self.record_toggle),
                ("history", "取设备记录", self.from_service))
        buttons(("open_a", "打开 A…", lambda: self.choose(False)),
                ("open_b", "对比 B…", lambda: self.choose(True)),
                ("clear_b", "移除 B", self.remove_b), ("save", "导出 A…", self.export))
        self.mode, self.message = _label(), _label()
        root.addWidget(self.mode)
        root.addWidget(self.message)
        self.message.hide()
        legends = W.QHBoxLayout()
        root.addLayout(legends)
        self.layers = {}
        for source in SOURCES:
            toggle = self.layers[source] = W.QCheckBox(LABELS[source], objectName="layer_"+source, checked=True)
            toggle.setStyleSheet(f"QCheckBox {{color: {COLORS[source]}; font-weight: bold}}")
            legends.addWidget(toggle)
            toggle.toggled.connect(self.refresh)
        self.tabs = W.QTabWidget()
        root.addWidget(self.tabs, 1)
        self.view = Viewport()
        self.view.show_axes = True
        self.view.setToolTip("左键旋转，右键平移，滚轮缩放。未覆盖轴沿用参考姿态。")
        self.tabs.addTab(self.view, "三维叠加")
        page = W.QWidget()
        layout = W.QVBoxLayout(page)
        row = W.QHBoxLayout()
        layout.addLayout(row)
        self.axis, self.metric_box = W.QComboBox(), W.QComboBox()
        for key, text in METRICS.items():
            self.metric_box.addItem(text, key)
        for combo in (self.axis, self.metric_box):
            combo.currentIndexChanged.connect(self.refresh)
            row.addWidget(combo)
        self.curves = Curves()
        self.curves.seek.connect(self.seek)
        layout.addWidget(self.curves, 1)
        self.tabs.addTab(page, "运动曲线")
        self.details = W.QPlainTextEdit(readOnly=True)
        self.details.setLineWrapMode(W.QPlainTextEdit.NoWrap)
        self.tabs.addTab(self.details, "状态与回执")
        self.tabs.currentChanged.connect(self.refresh)
        self.timeline = W.QWidget()
        row = W.QHBoxLayout(self.timeline)
        row.setContentsMargins(0, 0, 0, 0)
        self.play = W.QPushButton("播放", autoDefault=False)
        self.play.clicked.connect(self.play_toggle)
        self.slider = W.QSlider(C.Qt.Horizontal)
        self.slider.sliderPressed.connect(self.pause)
        self.slider.valueChanged.connect(self.refresh)
        self.position = W.QLabel()
        self.position.setMinimumWidth(140)
        for w in (self.play, self.slider, self.position):
            row.addWidget(w)
        root.addWidget(self.timeline)
        self.info = _label()
        root.addWidget(self.info)
        self.table = W.QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["轴", "目标", "仿真", "指令", "测量", "误差", "脉冲"])
        self.table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setMinimumSectionSize(40)
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(23)
        self.table.setMaximumHeight(123)
        self.table.setMinimumHeight(78)
        root.addWidget(self.table)
        self.note = _label()
        root.addWidget(self.note)
        self.timer = C.QTimer(self, interval=80)
        self.timer.timeout.connect(self.tick)
        self.rebind(session)

    def label(self, key, **values):
        return ui_text("feedback."+key, self.language, **values)

    def set_language(self, language):
        self.language = self.curves.language = language
        self.setWindowTitle(tr("hardware_feedback", language) + " · ArmStudio")
        for key in ("live", "history", "open_a", "open_b", "clear_b", "save"):
            getattr(self, key).setText(self.label(key))
        for source, toggle in self.layers.items():
            toggle.setText(self.label(source))
        for i, key in enumerate(("overlay", "chart", "details")):
            self.tabs.setTabText(i, self.label(key))
        self.table.setHorizontalHeaderLabels([self.label(k) for k in
            ("axis", "target", "simulation", "command", "measured", "error", "pulse")])
        self.play.setText(ui_text("ui.play" if self.playing is None else "ui.pause", language))
        self.view.tools.retranslate()
        self.controls()
        self.refresh()

    def set_theme(self, name):
        tokens = self.curves.colors = theme(name)
        for key, toggle in self.layers.items():
            color = tokens["feedback"][key]
            toggle.setStyleSheet(f"QCheckBox {{color: {color}; font-weight: bold}}")
        self.curves.update()
        self.view.dirty = True

    def rebind(self, session):
        if self.preview is not None:
            self.preview.close()
        self.observer = Observer(self.service, session)
        self.projection = Projection(session.engine)
        self.preview = PosePreview(session.engine)
        self.view.home(session.project.data["scene"], session.engine.framing())
        self.view.image = G.QImage()
        self.last_poses = None
        self.capture = None
        self.go_live()

    def showEvent(self, event):
        super().showEvent(event)
        self.tick()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        self.pause()
        self.preview.close()
        self.view.dirty = True
        super().hideEvent(event)

    def controls(self):
        reviewing = self.a is not None
        recording = self.capture is not None
        self.live.setEnabled(reviewing)
        self.history.setEnabled(not recording)
        self.record.setEnabled(not reviewing)
        self.record.setText(self.label("finish" if recording else "record"))
        self.open_a.setEnabled(not recording)
        self.open_b.setEnabled(reviewing)
        self.save.setEnabled(reviewing)
        self.clear_b.setEnabled(self.b is not None)
        self.timeline.setVisible(reviewing)

    def go_live(self):
        self.pause()
        self.a = self.b = None
        self.recent.clear()
        self.message.hide()
        self.controls()
        self.tick()

    def record_toggle(self):
        if self.capture is None:
            self.raw_start = (self.service.record_count() if
                              self.service.status()["telemetry"].get("firmware") == "D2F7" else None)
            self.capture = []
            self.message.hide()
            self.controls()
            self.tick()
        elif self.capture:
            frames = self.capture
            self.capture = None
            self.controls()
            if self.raw_start is not None:
                self._device_trace(self.raw_start, self.label("memory"))
            else:
                self.set_trace(Trace(frames), self.label("memory"))
        else:
            self.capture = None
            self.controls()

    def report(self, exc):
        self.message.setText(str(exc))
        self.message.show()

    def from_service(self):
        self._device_trace(0, self.label("history_title"))

    def _device_trace(self, since, title):
        try:
            rows = self.service.records(tail=self.service.record_count()-since if since else None)
            # A 120 s hold fits even after several minutes of idle telemetry.
            if any((r.get("telemetry") or {}).get("firmware") == "D2F7" for r in rows):
                recent = deque(maxlen=MAX_SAMPLES+1)
                for row in expand_d2f7(rows):
                    if row.get("event") in ("sample", "fault", "disconnected"):
                        recent.append(row)
                if len(recent) > MAX_SAMPLES:
                    recent.popleft()
                    title += " · " + tr("d2f_last_frames", self.language).format(MAX_SAMPLES)
                rows = recent
            self.set_trace(Trace(rows), title)
        except (ValueError, OSError) as exc:
            self.report(exc)

    def choose(self, secondary):
        self.pause()
        file, _ = W.QFileDialog.getOpenFileName(self, self.label("open"), "", "JSONL (*.jsonl)")
        if file:
            try:
                self.set_trace(load_trace(file), Path(file).name, secondary)
            except (ValueError, OSError) as exc:
                self.report(exc)

    def set_trace(self, trace, title, secondary=False):
        self.pause()
        self.message.hide()
        if secondary:
            self.b, self.b_name = trace, title
            self.tabs.setCurrentIndex(1)
        else:
            self.a, self.a_name, self.b = trace, title, None
            self.slider.setRange(0, len(trace.frames)-1)
            self.slider.setValue(0)
        self.controls()
        self.refresh()

    def remove_b(self):
        self.b = None
        self.controls()
        self.refresh()

    def export(self):
        self.pause()
        file, _ = W.QFileDialog.getSaveFileName(self, self.label("export"), "feedback.jsonl", "JSONL (*.jsonl);;CSV (*.csv)")
        if file:
            try:
                save_trace(file, self.a)
                self.report(self.label("saved", path=file))
            except (ValueError, OSError) as exc:
                self.report(exc)

    def pause(self):
        self.playing = None
        self.play.setText(ui_text("ui.play", self.language))

    def play_toggle(self):
        if self.playing is not None:
            self.pause()
        elif self.a:
            if self.slider.value() == self.slider.maximum():
                self.slider.setValue(0)
            self.playing = monotonic() - self.a.times[self.slider.value()]
            self.play.setText(ui_text("ui.pause", self.language))

    def seek(self, t):
        if self.a:
            self.pause()
            self.slider.setValue(max(0, bisect_right(self.a.times, t)-1))

    def tick(self):
        if self.observer.engine is not self.observer.session.engine:
            self.rebind(self.observer.session)
            return
        if self.a is not None:
            current = self.service.status()
            engaged = not current["is_mock"] and bool(current["active_drives"])
            if self._engaged != engaged:
                self.refresh()
        if self.a is None:
            frame = self.observer.snapshot(first=self.capture == [])
            self.recent.append(frame)
            if self.capture is not None:
                self.capture.append(frame)
                if len(self.capture) >= MAX_SAMPLES:
                    self.record_toggle()
        elif self.playing is not None:
            i = max(0, bisect_right(self.a.times, monotonic()-self.playing)-1)
            self.slider.setValue(i)
            if i == self.slider.maximum():
                self.pause()
        elif not self.view.dirty or self.tabs.currentIndex() != 0:
            return
        self.refresh()

    def refresh(self, *_):
        if self.a is None and not self.recent:
            return
        if self.a is None:
            frame, index = self.recent[-1], len(self.recent)-1
            axis_units = units(frame)
            names = sorted(axis_units.keys() | frame["pulses"].keys(), key=lambda n: (n not in frame.get("axis_units", {}), n))
            title = self.label("observer") if self.capture is None else self.label("recording", n=len(self.capture))
        else:
            index = self.slider.value()
            frame = self.a.frames[index]
            axis_units = (self.b.axis_units if self.b else {}) | self.a.axis_units
            names = sorted(set(self.a.joints) | set(self.b.joints if self.b else ()))
            title = self.label("replay", name=self.a_name)
            if self.b:
                title += "    "+self.label("compare", name=self.b_name)
            self.position.setText(f"{index+1}/{len(self.a.frames)} · {self.a.times[index]:.3f} s")
        if [self.axis.itemText(i) for i in range(self.axis.count())] != names:
            current = self.axis.currentText()
            with C.QSignalBlocker(self.axis):
                self.axis.clear()
                self.axis.addItems(names)
                self.axis.setCurrentText(current)
        unit = axis_units.get(self.axis.currentText(), "deg")
        sensors = (any(t.has_sensors for t in (self.a, self.b) if t) if self.a else
                   self.service.capabilities().get("diagnostic") == "mt6701_pair")
        with C.QSignalBlocker(self.metric_box):
            sensor_index = self.metric_box.findData("sensor")
            if sensors and sensor_index < 0:
                self.metric_box.addItem(self.label("sensor"), "sensor")
            elif not sensors and sensor_index >= 0:
                if self.metric_box.currentIndex() == sensor_index:
                    self.metric_box.setCurrentIndex(0)
                self.metric_box.removeItem(sensor_index)
            for i in range(self.metric_box.count()):
                metric = self.metric_box.itemData(i)
                key = "diff" if metric == "error" else metric
                suffix = "_mm" if unit == "mm" and metric not in ("pulses", "xy", "sensor") else ""
                self.metric_box.setItemText(i, self.label(key + suffix))
        state = tr(frame["state"], self.language)
        phase = frame["telemetry"].get("phase", "")
        if self.a is not None:
            current = self.service.status()
            self._engaged = not current["is_mock"] and bool(current["active_drives"])
            if self._engaged:
                title = tr("d2f_caution", self.language)+"\n"+title
        self.mode.setText(f"{title}    {tr(frame['device_id'], self.language)} · {state} {tr(frame['action'], self.language)} {phase}")
        board = frame.get("board_ms")
        clock = self.label("relative" if frame.get("clock") == "host_elapsed" else "host")
        self.info.setText(f"{clock} {_format(frame['host_s'])} s    {self.label('simulation')} {_format(frame.get('sim_s'))} s    "
                          f"{self.label('board')} {board if board is not None else '—'} ms    {frame['timestamp']}")
        sources = tuple(name for name, layer in self.layers.items() if layer.isChecked())
        poses = {s: self.projection.pose(frame, s) for s in sources}
        hidden = [self.label(s) for s, pose in poses.items() if not pose and positions(frame, s)]
        reasons = [self.label("units")]
        if not positions(frame, "commanded"):
            reasons.append(self.label("unknown"))
        if frame["measurement_source"] == "mock":
            reasons.append(self.label("mock"))
        elif frame.get("sensor_deg"):
            reasons.append(self.label("sensor_elbow_note" if frame["device_id"] == ELBOW_ID else "sensor_note"))
        elif frame["measurement_source"]:
            reasons.append(self.label("encoder", source=frame["measurement_source"]))
        if not positions(frame, "measured"):
            reasons.append(self.label("no_measurement"))
        reasons.append(self.label("aligned" if positions(frame, "error") else "unaligned"))
        if hidden:
            reasons.append(self.label("hidden", sources=", ".join(hidden)))
        if frame.get("planar_axes"):
            reasons.append(self.label("planar"))
        if not frame.get("sensor_deg"):
            reasons.append(self.label("projection"))
        self.note.setText(" ".join(reasons))
        if self.table.rowCount() != len(names):
            self.table.setRowCount(len(names))
        for i, name in enumerate(names):
            row_unit = axis_units.get(name, "deg")
            values = [name+(" (mm)" if row_unit == "mm" else " (°)"),
                      *(_format(frame[s+"_"+row_unit].get(name)) for s in SOURCES),
                      _format(frame["error_"+row_unit].get(name)), str(frame["pulses"].get(name, "—"))]
            for column, value in enumerate(values):
                cell = self.table.item(i, column)
                if cell is None:
                    cell = W.QTableWidgetItem()
                    self.table.setItem(i, column, cell)
                cell.setText(value)
                cell.setToolTip(value)
        if self.tabs.currentIndex() == 0:
            if self.isVisible() and (self.view.dirty or self.last_poses != poses):
                self.draw(poses)
        elif self.tabs.currentIndex() == 1:
            self.curves.cursor = index
            self.curves.prepare((self.a or Trace(self.recent), self.b), sources, self.axis.currentText(),
                                self.metric_box.currentData(), self.projection, unit, self.metric_box.currentText())
            self.curves.update()
        else:
            scroll = self.details.verticalScrollBar()
            y = scroll.value()
            self.details.setPlainText(json.dumps(frame, ensure_ascii=False, indent=2))
            scroll.setValue(y)

    def draw(self, poses):
        layers = [(pose, (*G.QColor(self.curves.colors["feedback"][s]).getRgbF()[:3], .54)) for s, pose in poses.items() if pose]
        view = self.view
        scale = min(1., 760 / max(1, view.width(), view.height()))
        w, h = max(48, round(view.width()*scale)), max(48, round(view.height()*scale))
        try:
            rgb = self.preview.render(w, h, view.azimuth, view.elevation, view.distance, view.center, layers)
            view.image = G.QImage(rgb.data, w, h, rgb.strides[0], G.QImage.Format_RGB888).copy()
        except (RuntimeError, ValueError) as exc:
            view.image = G.QImage()
            self.report(exc)
        self.last_poses = poses
        view.dirty = False
        view.update()
