"""Dockable, read-only hardware observer and experiment player."""
from bisect import bisect_right
from collections import deque
import json
from pathlib import Path
from time import monotonic

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .hardware.feedback import MAX_SAMPLES, SOURCES, Observer, Projection, Trace
from .hardware.feedback_io import load_trace, save_trace
from .hardware_text import tr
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

    def __init__(self):
        super().__init__()
        self.setMinimumSize(220, 140)
        self.series = []
        self.cursor = None
        self.bounds = None
        self.key = None

    def prepare(self, traces, sources, axis, metric, projection):
        key = (traces, sources, axis, metric, projection)
        if key == self.key:
            return
        self.key, self.series = key, []
        self.xy = metric == "xy"
        self.units = METRICS[metric]
        for secondary, trace in enumerate(traces):
            if trace is None:
                continue
            for source in sources:
                if metric in ("pulses", "error") and source != ("commanded" if metric == "pulses" else "measured"):
                    continue
                if self.xy:
                    # Bound FK work on long experiments. A break or an absent observation ends a stroke.
                    stride = max(1, len(trace.frames)//1200)
                    points = [projection.xy(frame, source) if i % stride == 0 or i == len(trace.frames)-1
                              else False if frame[source+"_deg"] else None
                              for i, frame in enumerate(trace.frames)]
                else:
                    points = [None if value is None else (time, value)
                              for time, value in zip(trace.times, trace.values(source, axis, metric))]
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
            p.fillRect(self.rect(), self.palette().base())
            p.setPen(self.palette().text().color())
            if self.bounds is None:
                p.drawText(self.rect(), C.Qt.AlignCenter, "无有效样本 · 检查数据来源和图层")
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
                p.setPen(self.palette().mid().color())
                p.drawLine(C.QPointF(box.left(), point.y()), C.QPointF(box.right(), point.y()))
                p.setPen(self.palette().text().color())
                p.drawText(C.QRectF(0, point.y()-9, 62, 18), C.Qt.AlignRight | C.Qt.AlignVCenter, f"{y:.5g}")
                if i % 2 == 0:
                    p.drawText(C.QRectF(point.x()-45, box.bottom()+4, 90, 22), C.Qt.AlignCenter, f"{x:.5g}")
            p.drawText(8, 15, self.units + (" · X / Y" if self.xy else " · 相对主机时间 (s)"))
            for source, secondary, points, breaks in self.series:
                pen = G.QPen(G.QColor(COLORS[source]), 1.8, C.Qt.DashLine if secondary else C.Qt.SolidLine)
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
                if not secondary and self.cursor is not None and points[self.cursor]:
                    p.drawEllipse(screen(*points[self.cursor]), 3, 3)


class HardwareFeedbackDialog(W.QDialog):
    """An observer. Its lifespan has no effect on port ownership or motion authority."""

    def __init__(self, service, session, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("hardware_feedback") + " · ArmStudio")
        self.resize(790, 735)
        self.service = service
        self.preview = None
        self.a = self.b = self.playing = self.capture = None
        self.recent = deque(maxlen=160)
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
        self.record.setText("停止录制" if recording else "开始录制")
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
            self.capture = []
            self.message.hide()
            self.controls()
            self.tick()
        elif self.capture:
            trace = Trace(self.capture)
            self.capture = None
            self.set_trace(trace, "对照录制 · 仅在内存，导出后保留")
        else:
            self.capture = None
            self.controls()

    def report(self, exc):
        self.message.setText(str(exc))
        self.message.show()

    def from_service(self):
        try:
            self.set_trace(Trace(self.service.records()), "设备记录")
        except (ValueError, OSError) as exc:
            self.report(exc)

    def choose(self, secondary):
        self.pause()
        file, _ = W.QFileDialog.getOpenFileName(self, "打开对照或设备记录", "", "JSONL (*.jsonl)")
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
        file, _ = W.QFileDialog.getSaveFileName(self, "导出 A 到新文件", "feedback.jsonl", "JSONL (*.jsonl);;CSV (*.csv)")
        if file:
            try:
                save_trace(file, self.a)
                self.report("已保存 " + file)
            except (ValueError, OSError) as exc:
                self.report(exc)

    def pause(self):
        self.playing = None
        self.play.setText("播放")

    def play_toggle(self):
        if self.playing is not None:
            self.pause()
        elif self.a:
            if self.slider.value() == self.slider.maximum():
                self.slider.setValue(0)
            self.playing = monotonic() - self.a.times[self.slider.value()]
            self.play.setText("暂停")

    def seek(self, t):
        if self.a:
            self.pause()
            self.slider.setValue(max(0, bisect_right(self.a.times, t)-1))

    def tick(self):
        if self.observer.engine is not self.observer.session.engine:
            self.rebind(self.observer.session)
            return
        if self.a is None:
            frame = self.observer.snapshot()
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
            names = sorted(set().union(*(frame[s+"_deg"] for s in SOURCES), frame["pulses"]))
            title = "实时观察" if self.capture is None else f"录制对照 · {len(self.capture)} 帧"
        else:
            index = self.slider.value()
            frame = self.a.frames[index]
            names = sorted(set(self.a.joints) | set(self.b.joints if self.b else ()))
            title = f"只读回放 A · {self.a_name}"
            if self.b:
                title += f"    B · {self.b_name}（虚线，按各自起点展示）"
            self.position.setText(f"{index+1}/{len(self.a.frames)} · {self.a.times[index]:.3f} s")
        if [self.axis.itemText(i) for i in range(self.axis.count())] != names:
            current = self.axis.currentText()
            with C.QSignalBlocker(self.axis):
                self.axis.clear()
                self.axis.addItems(names)
                self.axis.setCurrentText(current)
        state = tr(frame["state"])
        phase = frame["telemetry"].get("phase", "")
        self.mode.setText(f"{title}    {tr(frame['device_id'])} · {state} {tr(frame['action'])} {phase}")
        board = frame.get("board_ms")
        clock = "主机相对" if frame.get("clock") == "host_elapsed" else "主机"
        self.info.setText(f"{clock} {_format(frame['host_s'])} s    仿真 {_format(frame.get('sim_s'))} s    "
                          f"下位机 {board if board is not None else '—'} ms    {frame['timestamp']}")
        sources = tuple(name for name, layer in self.layers.items() if layer.isChecked())
        poses = {s: self.projection.pose(frame, s) for s in sources}
        hidden = [LABELS[s] for s, pose in poses.items() if not pose and frame[s+"_deg"]]
        reason = "角度单位 °，脉冲为累计上升沿。"
        if not frame["commanded_deg"]:
            reason += " 指令位置未知。"
        if frame["measurement_source"] == "mock":
            reason += " 反馈为压缩时间的模拟数据。"
        elif frame["measurement_source"]:
            reason += " 独立编码器来源 " + frame["measurement_source"] + "。"
        if not frame["measured_deg"]:
            reason += " 无有效测量。"
        if not frame["error_deg"]:
            reason += " 缺少时间和坐标均对齐的成对观测，不计算误差。"
        else:
            reason += " 模拟同帧误差为测量减指令。"
        if hidden:
            reason += " 轴不全、超限或模型不匹配，未投影 " + "、".join(hidden) + "。"
        self.note.setText(reason + " 三维与末端 XY 按当前模型推算，未覆盖轴沿用参考姿态。")
        if self.table.rowCount() != len(names):
            self.table.setRowCount(len(names))
        for i, name in enumerate(names):
            values = [name, *(_format(frame[s+"_deg"].get(name)) for s in SOURCES),
                      _format(frame["error_deg"].get(name)), str(frame["pulses"].get(name, "—"))]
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
                                self.metric_box.currentData(), self.projection)
            self.curves.update()
        else:
            scroll = self.details.verticalScrollBar()
            y = scroll.value()
            self.details.setPlainText(json.dumps(frame, ensure_ascii=False, indent=2))
            scroll.setValue(y)

    def draw(self, poses):
        layers = [(pose, (*G.QColor(COLORS[s]).getRgbF()[:3], .54)) for s, pose in poses.items() if pose]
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
