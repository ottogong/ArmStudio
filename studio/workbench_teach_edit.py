"""示教页内的单帧数值编辑。历史仅保存被编辑的行，不保存长记录的逐步数组。"""
from dataclasses import dataclass, field
from math import degrees

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W


@dataclass
class FrameHistory:
    changes: dict = field(default_factory=dict)
    past: list = field(default_factory=list)
    future: list = field(default_factory=list)

    def set(self, index, value):
        previous = self.changes.get(index)
        if value == previous:
            return
        self.past.append((index, previous, value))
        self.future.clear()
        self._write(index, value)

    def _write(self, index, value):
        if value is None:
            self.changes.pop(index, None)
        else:
            self.changes[index] = value

    def move(self, forward):
        source, dest = (self.future, self.past) if forward else (self.past, self.future)
        if not source:
            return None
        change = source.pop()
        dest.append(change)
        if isinstance(change, dict):
            self.changes = {} if forward else change.copy()
            return next(iter(change))
        index, before, after = change
        self._write(index, after if forward else before)
        return index

    def reset(self):
        if self.changes:
            self.past.append(self.changes.copy())
            self.future.clear()
            self.changes.clear()


class FrameEditor(W.QWidget):
    select = C.Signal(int)
    changed = C.Signal()
    apply = C.Signal()
    cancel = C.Signal()
    history = C.Signal(bool)
    reset = C.Signal()

    def __init__(self):
        super().__init__()
        layout = W.QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.frame = W.QSpinBox()
        self.frame.setAccessibleName("选中关键帧编号")
        self.frame.setKeyboardTracking(False)
        self.frame.valueChanged.connect(lambda value: self.select.emit(value-1))
        self.time = W.QLineEdit()
        self.time.setAccessibleName("动作内关键帧时刻（秒）")
        self.time.setToolTip("相对入场结束的秒数。应用时取最近的物理步，首末时刻固定。")
        self.target = W.QLineEdit()
        self.target.setAccessibleName("所选轴的关键帧目标")
        self.target_label = W.QLabel()
        for field in (self.time, self.target):
            field.setMaxLength(64)
            field.textEdited.connect(lambda text: self.changed.emit())
            field.returnPressed.connect(self.apply)
        layout.addWidget(W.QLabel("关键帧"), 0, 0)
        layout.addWidget(self.frame, 0, 1)
        layout.addWidget(W.QLabel("动作时刻 (s)"), 0, 2)
        layout.addWidget(self.time, 0, 3)
        layout.addWidget(self.target_label, 0, 4)
        layout.addWidget(self.target, 0, 5)
        self.apply_btn = W.QPushButton("应用微调")
        self.cancel_btn = W.QPushButton("取消输入")
        self.undo = W.QPushButton("撤销")
        self.redo = W.QPushButton("重做")
        self.undo.setShortcut(G.QKeySequence.StandardKey.Undo)
        self.redo.setShortcut(G.QKeySequence.StandardKey.Redo)
        self.undo.setToolTip(f"撤销微调（{self.undo.shortcut().toString()}）")
        self.redo.setToolTip(f"重做微调（{self.redo.shortcut().toString()}）")
        self.restore = W.QPushButton("恢复自动提取")
        bar = W.QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        for button, handler in ((self.apply_btn, self.apply.emit), (self.cancel_btn, self.cancel.emit),
                                (self.undo, lambda: self.history.emit(False)),
                                (self.redo, lambda: self.history.emit(True)), (self.restore, self.reset.emit)):
            button.setAutoDefault(False)
            button.clicked.connect(lambda checked=False, f=handler: f())
            bar.addWidget(button)
        bar.addStretch()
        layout.addLayout(bar, 1, 0, 1, 6)
        self.status = W.QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status, 2, 0, 1, 6)

    def display(self, preview, index, axis):
        with C.QSignalBlocker(self.frame):
            self.frame.setRange(1, len(preview.keys))
            self.frame.setValue(index+1)
        self.time.setText(f"{preview.keys[index]*preview.take.model['timestep']:.12g}")
        self.time.setReadOnly(index in (0, len(preview.keys)-1))
        kind = preview.plan.model["drives"][axis][0]
        value = preview.plan.points[index][1][axis]
        unit = "°" if kind == "hinge" else "mm"
        self.target_label.setText(f"{axis} ({unit})")
        self.target.setText(f"{degrees(value) if kind == 'hinge' else 1000*value:.12g}")
        self.displayed_target = self.target.text()
