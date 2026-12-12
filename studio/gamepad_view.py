"""手柄窗口复用主视口已渲染的一帧，几何与数值均来自同一仿真步。"""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .viewport_tools import ANGLES


class SceneFrame(W.QWidget):
    def __init__(self):
        super().__init__()
        self.image = G.QImage()
        self.setMinimumHeight(44)
        self.setSizePolicy(W.QSizePolicy.Policy.Expanding, W.QSizePolicy.Policy.Expanding)
        self.setAccessibleName("手柄操控实时三维画面")

    def paintEvent(self, event):
        painter = G.QPainter(self)
        painter.fillRect(self.rect(), G.QColor("#232933"))
        if self.image.isNull():
            painter.setPen(G.QColor("#dce6e9"))
            painter.drawText(self.rect(), C.Qt.AlignCenter, "等待三维画面")
            return
        size = self.image.size().scaled(self.size(), C.Qt.KeepAspectRatio)
        bounds = C.QRect(C.QPoint(), size)
        bounds.moveCenter(self.rect().center())
        painter.setRenderHint(G.QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(bounds, self.image)


class GamepadView(W.QWidget):
    def __init__(self, host):
        super().__init__()
        self.viewport = host.viewport
        self.previous_center = None
        self.frame = SceneFrame()
        self.readout = W.QLabel()
        self.readout.setWordWrap(True)
        self.readout.setTextFormat(C.Qt.PlainText)
        self.camera = W.QToolButton()
        self.camera.setText("视角")
        self.camera.setPopupMode(W.QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = W.QMenu(self.camera)
        for name, (azimuth, elevation) in ANGLES.items():
            menu.addAction(name, lambda _=False,a=azimuth,e=elevation: self.turn(a,e))
        menu.addSeparator()
        self.follow = menu.addAction("跟随末端")
        self.follow.setCheckable(True)
        self.follow.toggled.connect(self.toggle_follow)
        menu.addAction("放大",lambda:self.zoom(.7))
        menu.addAction("缩小",lambda:self.zoom(1/.7))
        def home():
            self.follow.setChecked(False)
            host._home()
        menu.addAction("全景归位",home)
        if hasattr(host,"tip_drag") and host.tip_drag.arm:
            menu.addAction(host.tip_drag.fit_action)
        self.camera.setMenu(menu)
        header = W.QHBoxLayout()
        header.addWidget(self.readout, 1)
        header.addWidget(self.camera)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        layout.addWidget(self.frame, 1)
        layout.addLayout(header)

    def turn(self, azimuth, elevation):
        tools = self.viewport.tools
        tools.move([azimuth, elevation, *tools.snapshot()[2:]])

    def zoom(self, factor):
        values = self.viewport.tools.snapshot()
        values[2] = min(1000.,max(.015,values[2]*factor))
        self.viewport.tools.move(values)

    def toggle_follow(self, enabled):
        self.viewport.tools.phase.stop()
        if enabled:
            self.previous_center = list(self.viewport.center)
        elif self.previous_center is not None:
            self.viewport.center = self.previous_center
            self.previous_center = None
        self.viewport.dirty = True

    def aim(self, state):
        if self.follow.isChecked():
            self.viewport.center = list(state["tip"]["pos"])

    def present(self, image, state):
        self.frame.image = image
        self.frame.update()
        xyz = "   ".join(f"{v*1000:.1f}" for v in state["tip"]["pos"])
        self.readout.setText(f"{state['time']:.3f} s    TCP XYZ   {xyz} mm    接触点 {len(state['contacts'])}")

    def clear(self, reason):
        self.frame.image = G.QImage()
        self.frame.update()
        self.readout.setText(reason)
