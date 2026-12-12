"""Modeless guided measurement; a calibration is applied only when all requested ends pass."""
from time import monotonic_ns
from PySide6 import QtCore as C, QtWidgets as W

from .joystick_calibration import GuidedAxis


class RawAxisDialog(W.QDialog):
    measured=C.Signal(dict)
    cleared=C.Signal()

    def __init__(self, parent, axis, index, token):
        super().__init__(parent)
        self.setWindowTitle(f"校准 USB 原始轴 · {axis}")
        self.setWindowModality(C.Qt.WindowModality.WindowModal)
        self.resize(450,230)
        self.axis,self.index,self.token=axis,index,token
        self.capture=None
        self.latest=None
        layout=W.QVBoxLayout(self)
        self.mode=W.QComboBox()
        self.mode.addItem("双向摇杆（负端 / 中位 / 正端）","both")
        self.mode.addItem("单向，按下时输出正值","positive")
        self.mode.addItem("单向，按下时输出负值","negative")
        self.mode.currentIndexChanged.connect(self.begin)
        layout.addWidget(self.mode)
        self.hint=W.QLabel()
        self.hint.setWordWrap(True)
        self.readout=W.QLabel()
        self.readout.setWordWrap(True)
        layout.addWidget(self.hint)
        layout.addWidget(self.readout)
        self.status=W.QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row=W.QHBoxLayout()
        self.accept_stage=W.QPushButton()
        self.accept_stage.clicked.connect(self.finish_stage)
        self.clear=W.QPushButton("清除此轴标定")
        self.clear.setVisible(axis in parent.axis_rules)
        self.clear.clicked.connect(self.clear_calibration)
        cancel=W.QPushButton("取消")
        cancel.clicked.connect(self.reject)
        row.addWidget(self.accept_stage)
        row.addWidget(self.clear)
        row.addWidget(cancel)
        layout.addLayout(row)
        self.begin()

    def clear_calibration(self):
        self.cleared.emit()
        self.accept()

    def begin(self):
        self.capture=GuidedAxis(self.token,self.index,self.mode.currentData())
        self.status.clear()
        self.prompt()

    def prompt(self):
        stage=self.capture.stages[0]
        instructions={"center":("松开摇杆或扳机，保持自然中位。","取当前中位"),
                      "positive":(f"单独拨到希望 {self.axis} 输出 +1 的端点并保持。","取正向端点"),
                      "negative":(f"单独拨到希望 {self.axis} 输出 −1 的端点并保持。","取负向端点")}
        text,button=instructions[stage]
        self.hint.setText(text+"  每个位置保持至少 0.4 秒。")
        self.accept_stage.setText(button)
        self.accept_stage.setEnabled(False)

    def sample(self,event):
        self.latest=event
        try:
            self.capture.add(event)
        except ValueError as exc:
            self.status.setText(str(exc))
            self.accept_stage.setEnabled(False)
            return
        self.readout.setText("   ".join(f"轴 {i}  {v:+.3f}" for i,v in enumerate(event["raw_axes"])))
        self.accept_stage.setEnabled(len(self.capture.samples)>=4 and
                                     self.capture.stamps[-1]-self.capture.stamps[0]>=300_000_000)

    def finish_stage(self):
        try:
            if not self.capture.stamps or monotonic_ns()-self.capture.stamps[-1]>350_000_000:
                raise ValueError("当前没有新鲜设备采样")
            result=self.capture.finish_stage()
            if result is not None:
                self.measured.emit(result)
                self.accept()
            else:
                self.status.clear()
                self.prompt()
        except ValueError as exc:
            self.status.setText(str(exc))
