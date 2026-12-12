"""回放面板中查看每个作用点的世界坐标和目标几何受力。"""
from pathlib import Path

from PySide6 import QtCore as C, QtWidgets as W

from .replay_forces import ForceOverlay, force_sample

ASSETS = Path(__file__).resolve().parents[1]/"assets/motion/r2-grip"
FORCE_LOG = ASSETS/"contact-transfer.jsonl"
FORCE_MOVIE = ASSETS/"contact-vectors.mp4"


class ReplayForcePanel(W.QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.viewer = None
        self.focus_example = False
        layout = W.QVBoxLayout(self)
        self.enabled = W.QCheckBox("在三维画面叠加受力箭头")
        self.enabled.setObjectName("replayForceOverlay")
        layout.addWidget(self.enabled)
        form = W.QFormLayout()
        self.target = W.QComboBox()
        self.target.setObjectName("replayForceTarget")
        self.target.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.target.setMinimumContentsLength(8)
        self.target.setAccessibleName("受力几何")
        form.addRow("受力几何", self.target)
        self.scale = W.QDoubleSpinBox(minimum=.1,maximum=1000,value=75,decimals=1,singleStep=5)
        self.scale.setObjectName("replayForceScale")
        self.scale.setSuffix(" mm/N")
        form.addRow("箭头比例", self.scale)
        layout.addLayout(form)
        note = W.QLabel("圆点标出作用点，箭头指向所选几何受到的世界力，可透过外观查看。显示箭头时，姿态和受力共同停留在原采样。")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.detail = W.QPlainTextEdit()
        self.detail.setObjectName("replayForcePoints")
        self.detail.setReadOnly(True)
        self.detail.setPlaceholderText("打开运行记录后可查看作用点。")
        layout.addWidget(self.detail,1)
        self.focus = W.QPushButton("定位当前作用点")
        self.focus.setObjectName("replayForceFocus")
        self.focus.clicked.connect(self.focus_points)
        self.focus.setEnabled(False)
        layout.addWidget(self.focus)
        row = W.QHBoxLayout()
        self.sample = W.QPushButton("R2 受力记录")
        self.sample.setObjectName("replayForceExample")
        self.sample.clicked.connect(self.example)
        self.film = W.QPushButton("查看标注影片")
        self.film.setObjectName("replayForceFilm")
        self.film.clicked.connect(self.open_movie)
        row.addWidget(self.sample)
        row.addWidget(self.film)
        layout.addLayout(row)
        self.enabled.toggled.connect(self.change)
        self.scale.valueChanged.connect(self.change)
        self.target.currentIndexChanged.connect(self.change)

    def bind(self):
        w = self.window
        names = w.replay.contact_geometries(w.segment) if w.replay else []
        old = self.target.currentText()
        with C.QSignalBlocker(self.target):
            self.target.clear()
            self.target.addItems(names)
            for choice in (old, "cube"):
                if choice and choice in names:
                    self.target.setCurrentText(choice)
                    break
        for field in (self.enabled,self.target,self.scale):
            field.setEnabled(bool(names))
        self.detail.clear()
        self.focus.setEnabled(False)
        if not names and w.replay:
            self.detail.setPlainText("本段没有记录任何具名接触几何。")
        if w.replay:
            w.replay.force_overlay = self.options()

    def options(self):
        if self.enabled.isChecked() and self.target.count():
            return ForceOverlay(self.target.currentText(),self.scale.value())
        return None

    def change(self):
        w = self.window
        if w.replay and w.times:
            w.replay.force_overlay = self.options()
            w.last_readout = None
            w._present(w.time_s)

    def read(self, state):
        target = self.target.currentText()
        if not target:
            return
        sample = force_sample(state,target)
        self.focus.setEnabled(bool(sample.points))
        lines = [f"{state['time']:.3f} s · {target} · {sample.status()}"]
        for i,point in enumerate(sample.points,1):
            lines.extend([f"#{i}   {point.other} → {target}",
                          "位置 / mm   "+"   ".join(f"{v*1000:.2f}" for v in point.position),
                          "受力 / N     "+"   ".join(f"{v:+.4f}" for v in point.force)])
        self.detail.setPlainText("\n\n".join([lines[0]]+["\n".join(lines[i:i+3]) for i in range(1,len(lines),3)]))
        if self.focus_example and self.window.path == FORCE_LOG and state["time"] == 3.512:
            self.focus_example = False
            self.focus_points()

    def focus_points(self):
        import numpy as np
        w = self.window
        if not w.replay:
            return
        sample = force_sample(w.replay.state(), self.target.currentText())
        if sample.points:
            coords = np.array([p for point in sample.points for p in (point.position,point.end(self.scale.value()))])
            low,high = coords.min(axis=0),coords.max(axis=0)
            w.shots.manual()
            w.viewport.fit_bounds(((low+high)/2, np.maximum(.075,(high-low)*1.55)))

    def example(self):
        if self.target.findText("cube") >= 0:
            self.target.setCurrentText("cube")
        self.focus_example = True
        self.enabled.setChecked(True)
        self.window.open_at(FORCE_LOG,1,3.512)
        self.window.info_tabs.setCurrentWidget(self)

    def open_movie(self):
        from .vision_ui import VisionWindow
        if not FORCE_MOVIE.is_file():
            self.window.message.setText("标注影片缺失 · "+str(FORCE_MOVIE))
            return
        if self.viewer is None:
            self.viewer = VisionWindow(self.window.project,self.window)
            self.viewer.setWindowTitle("R2 夹指对方块的逐点受力 · 原始录制影片")
        self.viewer.show()
        self.viewer.timer.start()
        self.viewer.open_source("video",str(FORCE_MOVIE),"raw")
        self.viewer.raise_()

    def close_movie(self):
        if self.viewer is not None:
            self.viewer.close()
