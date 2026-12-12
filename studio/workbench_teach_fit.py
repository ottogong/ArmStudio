"""示教目标、提取路点与逐物理步误差对照。"""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .teach_keyframes import TeachingModel
from .teach_keyframes_draft import DraftStorage
from .workbench_teach_edit import FrameEditor, FrameHistory


def _display_samples(values, width):
    """较长的记录每列保留原始极值，避免跳过短促尖峰。误差统计仍使用全量。"""
    block = len(values)//max(1, width)
    if block < 3:
        return np.arange(len(values))
    n = len(values)//block
    matrix = values[:n*block].reshape(n, block)
    base = np.arange(n)*block
    return np.unique(np.r_[0, base+matrix.argmin(1), base+matrix.argmax(1),
                           np.arange(n*block, len(values)), len(values)-1])


class ComparisonPlot(W.QWidget):
    picked = C.Signal(int)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(138)
        self.setAccessibleName("示教原始目标与关键帧目标逐步对照")
        self.lines = None
        self.index = 0
        self.selected = 0

    def show_axis(self, preview, name):
        if preview is None or not name:
            self.lines = None
        else:
            axis = list(preview.stats).index(name)
            unit = preview.stats[name]["unit"]
            scale = 180/np.pi if unit == "°" else 1000.
            raw = preview.take.raw[:, axis]*scale
            fitted = preview.fitted[:, axis]*scale
            self.lines = raw, fitted
            self.keys = preview.keys
            self.dt = preview.take.model["timestep"]
            self.unit = unit
            self.bounds = min(raw.min(), fitted.min()), max(raw.max(), fitted.max())
            self.sample_width = None
        self.update()

    def mousePressEvent(self, event):
        if self.lines is not None and event.button() == C.Qt.LeftButton:
            x = event.position().x()
            end = self.width()-15
            if 80 <= x <= end and end > 80:
                tick = (x-80)/(end-80)*(len(self.lines[0])-1)
                index = min(range(len(self.keys)), key=lambda i: abs(self.keys[i]-tick))
                self.picked.emit(index)
                event.accept()
                return
        super().mousePressEvent(event)

    def paintEvent(self, event):
        p = G.QPainter(self)
        p.fillRect(self.rect(), G.QColor("#ffffff"))
        p.setPen(G.QColor("#525252"))
        if self.lines is None:
            p.drawText(self.rect(), C.Qt.AlignCenter, "选择一段已结束的示教记录")
            return
        p.setRenderHint(G.QPainter.Antialiasing)
        raw, fitted = self.lines
        n = len(raw)-1
        low, high = self.bounds
        margin = max((high-low)*.1, .01)
        low -= margin
        high += margin
        x0, x1, y0, y1 = 80, self.width()-15, 24, self.height()-26

        def xy(i, v):
            return C.QPointF(x0+(x1-x0)*i/n, y1-(y1-y0)*(v-low)/(high-low))

        for y, v in ((y0, high), ((y0+y1)//2, (low+high)/2), (y1, low)):
            p.setPen(G.QColor("#525252"))
            p.drawText(C.QRect(0, y-10, x0-5, 20), C.Qt.AlignRight | C.Qt.AlignVCenter, f"{v:.3f}")
            p.setPen(G.QColor("#e0e0e0"))
            p.drawLine(x0, y, x1, y)
        p.setPen(G.QColor("#525252"))
        p.drawText(x0, y1+19, "0 s")
        p.drawText(x1-80, y1+19, f"{n*self.dt:.4g} s")
        p.drawText(10, 16, self.unit)
        p.drawText(x0, 16, "原始目标")
        p.setPen(G.QColor("#0f62fe"))
        p.drawText(x0+88, 16, "关键帧目标  ·  圆点为可编辑路点")
        if self.sample_width != x1-x0:
            self.sample_width = x1-x0
            self.samples = [_display_samples(line, self.sample_width) for line in self.lines]
        for values, indices, color in zip(self.lines, self.samples, ("#525252", "#0f62fe")):
            path = G.QPainterPath(xy(0, values[0]))
            for i in indices[1:]:
                path.lineTo(xy(i, values[i]))
            p.setPen(G.QPen(G.QColor(color), 1.7))
            p.drawPath(path)
        p.setBrush(G.QColor("#ffffff"))
        for i in self.keys:
            p.drawEllipse(xy(i, fitted[i]), 2.6, 2.6)
        selected = self.keys[self.selected]
        p.setBrush(G.QColor("#0f62fe"))
        p.drawEllipse(xy(selected, fitted[selected]), 4.6, 4.6)
        p.setPen(G.QPen(G.QColor("#161616"), 1, C.Qt.DashLine))
        x = int(xy(min(n, self.index), 0).x())
        p.drawLine(x, y0, x, y1)


def _calculate(base, take, recording, snapshot, segment, settings, changes, signature, stop):
    if base is None:
        if take is None:
            take = recording.take(snapshot, segment, stop)
        base = take.extract(**settings, cancelled=stop)
    if signature and signature != base.signature:
        return base, None, "提取关键帧与草稿的指纹不一致"
    try:
        return base, base.revise(changes, stop), ""
    except ValueError as exc:
        return base, None, str(exc)


class FitPanel(W.QWidget):
    inputPending = C.Signal(bool)

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.cache = host.__dict__.setdefault("_teach_fit_drafts", {})
        self.storage = DraftStorage(host.project)
        self.cache_key = None
        self.base = None
        self.signature = None
        self.conflict = False
        self.history = FrameHistory()
        self.selected = 0
        self.typing = False
        self.pending_fields = None
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="teach-fit")
        self.pending = self.stop = self.recording = self.take = self.preview = None
        self.delay = C.QTimer(self, interval=160, singleShot=True)
        self.delay.timeout.connect(self.compute)
        self.poll = C.QTimer(self, interval=35)
        self.poll.timeout.connect(self.receive)
        layout = W.QVBoxLayout(self)
        opts = W.QGridLayout()
        layout.addLayout(opts)

        def setting(label, value, maximum, suffix, row, column, tooltip, minimum=.001):
            control = W.QDoubleSpinBox()
            control.setDecimals(3)
            control.setRange(minimum, maximum)
            control.setSuffix(suffix)
            control.setValue(value)
            control.setToolTip(tooltip)
            control.setKeyboardTracking(False)
            control.valueChanged.connect(self.schedule)
            opts.addWidget(W.QLabel(label), row, column)
            opts.addWidget(control, row, column+1)
            return control

        self.radius = setting("平滑半径", 40, 5000, " ms", 0, 0,
                              "前后各取这段时间作平均，0 为关闭。首尾目标保持不变。", 0)
        self.radius.setSingleStep(10)
        self.lead = setting("入场时间", .5, 600, " s", 0, 2,
                            "先由执行时的目标过渡到示教起点，时间对齐物理步。")
        self.lead.setSingleStep(.1)
        self.angle = setting("转轴提取容差", .5, 360, " °", 1, 0,
                             "相对平滑后目标的允许偏差。增大容差通常可减少路点。")
        self.angle.setSingleStep(.1)
        self.slide = setting("滑轨提取容差", .25, 1000, " mm", 1, 2,
                             "约束平滑后的滑轨目标，与转轴共用同一组路点时刻。")
        self.slide.setSingleStep(.05)
        self.holds = W.QCheckBox("保留各轴长停顿（≥ 0.5 s）")
        self.holds.setChecked(True)
        self.holds.setToolTip("单轴目标至少连续 0.5 仿真秒不变时，保留该轴的停顿首末时刻与角度或位移。其他轴可同时运动。")
        self.holds.toggled.connect(self.schedule)
        opts.addWidget(self.holds,2,0,1,4)
        self.summary = W.QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.plot = ComparisonPlot()
        self.plot.picked.connect(self.select_frame)
        layout.addWidget(self.plot, 1)
        bar = W.QHBoxLayout()
        layout.addLayout(bar)
        self.axis = W.QComboBox()
        self.axis.currentTextChanged.connect(self.show_axis)
        self.slider = W.QSlider(C.Qt.Horizontal)
        self.slider.setAccessibleName("示教相对物理步")
        self.slider.valueChanged.connect(self.cursor)
        self.readout = W.QLabel()
        bar.addWidget(self.axis)
        bar.addWidget(self.slider, 1)
        bar.addWidget(self.readout)
        self.edit = FrameEditor()
        self.edit.select.connect(self.select_frame)
        self.edit.changed.connect(self.input_changed)
        self.edit.apply.connect(self.apply_edit)
        self.edit.cancel.connect(self.cancel_edit)
        self.edit.history.connect(self.move_history)
        self.edit.reset.connect(self.reset_edits)
        layout.addWidget(self.edit)
        self.metrics = W.QTableWidget(0, 5)
        self.metrics.setHorizontalHeaderLabels(["关节", "总峰值", "均方根", "峰值时刻", "平滑后拟合峰值"])
        self.metrics.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.metrics.setSelectionBehavior(W.QAbstractItemView.SelectRows)
        self.metrics.setSelectionMode(W.QAbstractItemView.SingleSelection)
        self.metrics.horizontalHeader().setSectionResizeMode(W.QHeaderView.Stretch)
        self.metrics.verticalHeader().hide()
        self.metrics.verticalHeader().setDefaultSectionSize(24)
        self.metrics.setFixedHeight(93)
        self.metrics.cellClicked.connect(self.inspect_peak)
        layout.addWidget(self.metrics)
        note = W.QLabel("点击曲线选最近关键帧，点击表格定位误差峰值。提取容差仅用于自动提取。"
                        "微调后各列按新目标重算，误差不含入场和机械跟踪偏差。")
        note.setWordWrap(True)
        layout.addWidget(note)
        row = W.QHBoxLayout()
        layout.addLayout(row)
        self.send = W.QPushButton("导入关节路点…")
        self.generate = W.QPushButton("生成并打开 Python（F5）")
        self.generate.setToolTip("保存当前预览，打开生成脚本。若编辑器使用固定 F5 入口，将入口设为该脚本。")
        row.addStretch()
        row.addWidget(self.generate)
        row.addWidget(self.send)
        self.clear()

    def clear(self):
        self.delay.stop()
        self.poll.stop()
        if self.stop is not None:
            self.stop.set()
        if self.pending is not None:
            self.pending.cancel()
        self.preview = None
        self.edit.setEnabled(False)
        self.plot.show_axis(None, None)
        self.readout.clear()
        self.metrics.setRowCount(0)
        self.slider.setEnabled(False)
        self.send.setEnabled(False)
        self.generate.setEnabled(False)
        self.summary.clear()

    def bind(self, recording=None, segment=0):
        self.remember()
        self.clear()
        self.take = None
        self.base = None
        self.signature = None
        self.conflict = False
        self.recording = recording
        self.segment = segment
        self.cache_key = None
        self.history = FrameHistory()
        self.selected = 0
        self.typing = False
        self.pending_fields = None
        self.inputPending.emit(False)
        self.axis.clear()
        if recording is None:
            return
        self.snapshot = TeachingModel.capture(self.host.session)
        drives = self.snapshot.model["drives"]
        self.cache_key = (str(self.host.project.root), str(recording.path.resolve()), segment,
                          *recording.stamp, recording.meta["sha256"])
        state = self.cache.get(self.cache_key)
        if state is not None:
            self.storage.revisions[self.cache_key] = state.get("revision")
        if state is None:
            try:
                state = self.storage.load_frame(self.cache_key, drives)
            except (OSError, KeyError, TypeError, ValueError, RecursionError) as exc:
                self.host.log(f"示教微调草稿读取失败 · {exc}")
                state = {}
        for control, value in zip(self.settings(), state.get("settings", (40., .5, .5, .25))):
            with C.QSignalBlocker(control):
                control.setValue(value)
        with C.QSignalBlocker(self.holds):
            self.holds.setChecked(state.get("preserve_holds",not state))
        self.axis.addItems(list(drives))
        self.axis.setCurrentText(state.get("axis", next(iter(drives), "")))
        self.history = state.get("history", FrameHistory())
        for index, row in state.get("changes", {}).items():
            self.history.set(index, row)
        self.selected = state.get("selected", 0)
        self.pending_fields = state.get("fields")
        if self.history.changes or self.pending_fields:
            self.signature = state.get("signature")
        self.queue()

    def settings(self):
        return self.radius, self.lead, self.angle, self.slide

    def remember(self):
        if self.cache_key is None:
            return
        fields = self.pending_fields
        if self.typing:
            fields = (self.edit.time.text(), self.edit.target.text())
        state = dict(settings=tuple(c.value() for c in self.settings()),
                     preserve_holds=self.holds.isChecked(),
                     axis=self.axis.currentText(), selected=self.selected,
                     history=self.history, fields=fields, signature=self.signature,
                     revision=self.storage.revisions.get(self.cache_key))
        self.cache[self.cache_key] = state
        try:
            self.storage.save_frame(self.cache_key, state)
            state["revision"] = self.storage.revisions[self.cache_key]
        except (OSError, ValueError) as exc:
            self.host.log(f"示教微调草稿保存在当前窗口，无法写入个人设置 · {exc}")

    def schedule(self):
        if self.history.changes or self.typing:
            return
        self.base = None
        self.signature = None
        self.history = FrameHistory()
        self.queue()

    def queue(self):
        self.clear()
        if self.recording is not None:
            self.enable_controls()
            self.summary.setText("正在按物理步计算各轴误差…")
            self.delay.start()

    def compute(self):
        self.stop = Event()
        options = dict(degrees=self.angle.value(), millimetres=self.slide.value(),
                       radius_ms=self.radius.value(), lead_s=self.lead.value(), preserve_holds=self.holds.isChecked())
        self.pending = self.pool.submit(_calculate, self.base, self.take, self.recording, self.snapshot,
                                        self.segment, options, self.history.changes.copy(), self.signature, self.stop)
        self.poll.start()

    def receive(self):
        if not self.pending.done():
            return
        self.poll.stop()
        try:
            self.base, self.preview, error = self.pending.result()
        except Exception as exc:
            self.summary.setText(str(exc))
            return
        if error:
            self.conflict = True
            self.summary.setText(f"草稿待核对 · {error}。选择“恢复自动提取”可从原记录重新开始。")
            self.edit.setEnabled(True)
            self.edit.status.setText("未应用不匹配的草稿。")
            self.enable_controls()
            return
        self.signature = self.base.signature
        result = self.preview
        self.take = result.take
        n = len(self.take.raw)-1
        dt = self.take.model["timestep"]
        extra = "　末次改动未推进，另加 1 步。" if self.take.tail else ""
        label = f"手动微调 {len(self.history.changes)} 帧" if self.history.changes else "自动提取"
        self.summary.setText(f"{label}　·　{n} 步 → {len(result.keys)} 个路点　·　实际半径 {result.radius_ms:g} ms"
                             f"　·　入场 {result.plan.points[0][0]:g} s ＋ 动作 {n*dt:g} s{extra}")
        self.metrics.setRowCount(len(result.stats))
        for row, (name, stats) in enumerate(result.stats.items()):
            unit = stats["unit"]
            labels = [name, f"{stats['peak']:.4g} {unit}", f"{stats['rms']:.4g} {unit}",
                      f"{stats['peak_s']:.10g} s", f"{stats['fit_peak']:.4g} {unit}"]
            for col, text in enumerate(labels):
                self.metrics.setItem(row, col, W.QTableWidgetItem(text))
        self.slider.setRange(0, n)
        self.slider.setEnabled(True)
        self.selected = min(self.selected, len(result.keys)-1)
        self.plot.selected = self.selected
        self.show_axis()
        self.select_frame(self.selected)
        self.edit.setEnabled(True)
        if self.pending_fields is not None:
            when, target = self.pending_fields
            self.pending_fields = None
            self.edit.time.setText(when)
            self.edit.target.setText(target)
            self.input_changed()
        self.enable_controls()

    def enable_controls(self):
        available = self.preview is not None
        locked = self.typing or self.conflict or bool(self.history.changes)
        for control in self.settings():
            control.setEnabled(not locked)
        self.holds.setEnabled(not locked)
        kinds = {drive[0] for drive in self.snapshot.model["drives"].values()}
        self.angle.setEnabled(not locked and "hinge" in kinds)
        self.slide.setEnabled(not locked and "slide" in kinds)
        self.axis.setEnabled(available and not self.typing)
        self.edit.frame.setEnabled(available and not self.typing)
        self.edit.time.setEnabled(available)
        self.edit.target.setEnabled(available)
        self.edit.undo.setEnabled(available and not self.typing and bool(self.history.past))
        self.edit.redo.setEnabled(available and not self.typing and bool(self.history.future))
        self.edit.restore.setEnabled(not self.typing and (self.conflict or bool(self.history.changes)))
        self.edit.apply_btn.setEnabled(self.typing)
        self.edit.cancel_btn.setEnabled(self.typing)
        self.send.setEnabled(available and not self.typing)
        self.generate.setEnabled(available and not self.typing)

    def select_frame(self, index):
        if self.preview is None or self.typing:
            return
        self.selected = index
        self.plot.selected = index
        self.edit.display(self.preview, index, self.axis.currentText())
        self.edit.status.setText("微调草稿 · 恢复自动提取后可重设平滑和容差。" if self.history.changes
                                 else "选中一帧，修改时刻或所选关节的目标。")
        self.slider.setValue(self.preview.keys[index])
        self.plot.update()

    def input_changed(self):
        self.typing = True
        self.edit.status.setText("输入待应用。应用或取消后可切换帧、关节与记录。")
        self.inputPending.emit(True)
        self.enable_controls()

    def finish_input(self):
        self.typing = False
        self.inputPending.emit(False)
        self.enable_controls()

    def cancel_edit(self):
        self.finish_input()
        self.select_frame(self.selected)

    def apply_edit(self):
        if not self.typing or self.preview is None:
            return
        index, axis = self.selected, self.axis.currentText()
        try:
            when = float(self.edit.time.text())
            target = float(self.edit.target.text())
        except ValueError:
            self.edit.status.setText("未应用 · 时间和目标须为有限数值。")
            return
        try:
            tick, pose = self.preview.edit_row(index, when, axis, target,
                                               keep_target=self.edit.target.text() == self.edit.displayed_target)
        except ValueError as exc:
            self.edit.status.setText(f"未应用 · {exc}")
            return
        row = (tick, pose)
        original = (self.base.keys[index], self.base.plan.points[index][1])
        self.history.set(index, None if row == original else row)
        self.finish_input()
        self.queue()

    def move_history(self, forward):
        index = self.history.move(forward)
        if index is not None:
            self.selected = index
            self.queue()

    def reset_edits(self):
        if self.conflict:
            self.conflict = False
            self.history = FrameHistory()
            self.signature = None
            self.pending_fields = None
            self.selected = 0
        else:
            self.history.reset()
        self.queue()

    def show_axis(self):
        name = self.axis.currentText()
        self.plot.show_axis(self.preview, name)
        if self.preview is not None and name:
            self.metrics.selectRow(self.axis.currentIndex())
            self.edit.display(self.preview, self.selected, name)
            self.cursor()

    def inspect_peak(self, row, col):
        if self.typing or self.preview is None:
            return
        self.axis.setCurrentIndex(row)
        stat = self.preview.stats[self.axis.currentText()]
        self.slider.setValue(round(stat["peak_s"]/self.take.model["timestep"]))

    def cursor(self):
        if self.preview is None or self.plot.lines is None:
            return
        i = self.slider.value()
        self.plot.index = i
        self.plot.update()
        raw, fitted = self.plot.lines
        self.readout.setText(f"{i*self.plot.dt:.10g} s   原 {raw[i]:.3f}   计划 {fitted[i]:.3f}"
                             f"   差 {fitted[i]-raw[i]:+.3f} {self.plot.unit}")

    def shutdown(self):
        self.remember()
        self.clear()
        self.pool.shutdown(wait=False, cancel_futures=True)
