"""Viewport navigation and edit fields shared by the desktop workspace."""
from itertools import product
from math import cos, exp, radians, sin, tan
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W


class Viewport(W.QWidget):
    navigated = C.Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("viewport")
        self.setMinimumSize(250, 96)
        self.setSizePolicy(W.QSizePolicy.Policy.Expanding, W.QSizePolicy.Policy.Expanding)
        self.image = G.QImage()
        self.show_axes = True
        self.dirty = True
        self.anchor = None
        self.guidance = None
        self.home([])
        from .viewport_tools import ViewTools
        self.tools = ViewTools(self)

    def home(self, scene, bounds=None):
        if hasattr(self,"tools"):
            self.tools.phase.stop()
        table = next((obj for obj in scene if obj["kind"] == "table"), None)
        self.center = list(table["pos"]) if table else [0., 0., 0.]
        self.center[2] += .025
        self.distance = max(table["size"]) * 1.52 if table else .65
        self.azimuth, self.elevation = 315., -40.
        if bounds:
            self.fit_bounds(bounds)
            self.distance = max(.08,self.distance)
        self.dirty = True

    def fit_bounds(self, bounds):
        center, extent = bounds
        self.center = list(center)
        az, el = radians(self.azimuth), radians(self.elevation)
        aspect = self.width() / max(self.height(), 1)
        fov = tan(radians(22.5))
        fit = 0.
        for signs in product((-1, 1), repeat=3):
            x, y, z = (s*v*.5 for s, v in zip(signs, extent))
            along = cos(az)*x + sin(az)*y
            right = sin(az)*x - cos(az)*y
            up = -sin(el)*along + cos(el)*z
            depth = cos(el)*along + sin(el)*z
            fit = max(fit, abs(right)/(fov*max(.01,aspect)*.75) - depth, abs(up)/(fov*.76) - depth)
        self.distance = max(.015,fit)
        self.dirty = True

    def draw_scene(self, engine, collision, axes, trail):
        width, height = self.width(), self.height()
        scale = min(1., 800 / max(width, height, 1))
        w, h = max(48, round(width * scale)), max(48, round(height * scale))
        if self.guidance:
            engine.viewport_overlay = self.guidance.ghosts
        try:
            rgb = engine.render(w, h, self.azimuth, self.elevation, self.distance,
                                self.center, collision=collision, axes=axes, trail=trail)
        finally:
            if self.guidance:
                engine.viewport_overlay = None
        self.image = G.QImage(rgb.data, w, h, rgb.strides[0], G.QImage.Format.Format_RGB888).copy()
        self.tools.rendered(engine,collision)
        if self.guidance and self.tools.frame is not None:
            self.guidance.draw(self.image, self.tools.frame)
        self.show_axes = axes
        self.dirty = False
        self.update()

    def resizeEvent(self, event):
        self.dirty = True
        super().resizeEvent(event)

    def paintEvent(self, event):
        painter = G.QPainter(self)
        if self.image.isNull():
            painter.fillRect(self.rect(), G.QColor("#202931"))
        else:
            painter.setRenderHint(G.QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(self.rect(), self.image)
            if self.show_axes:
                self._orientation_axes(painter)
            self.tools.paint(painter)

    def _orientation_axes(self, painter):
        # Screen projections of the fixed world axes, also visible when the base covers the origin.
        az, el = radians(self.azimuth), radians(self.elevation)
        center = C.QPointF(47, self.height() - 43)
        vectors = [(sin(az), cos(az)*sin(el), "X", "#ff9c8d"),
                   (-cos(az), sin(az)*sin(el), "Y", "#82e4a7"),
                   (0., -cos(el), "Z", "#8dbfff")]
        painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        for dx, dy, label, color in vectors:
            painter.setPen(G.QPen(G.QColor(color), 2))
            end = center + C.QPointF(dx*25, dy*25)
            painter.drawLine(center, end)
            painter.drawText(end + C.QPointF(dx*7 - 3, dy*7 + 4), label)

    def mousePressEvent(self, event):
        self.tools.phase.stop()
        self.press_pos = event.position()
        self.anchor = event.position()
        self.setCursor(C.Qt.CursorShape.ClosedHandCursor)

    def mouseReleaseEvent(self, event):
        if (self.tools.measuring and event.button()==C.Qt.MouseButton.LeftButton and self.anchor is not None
                and (event.position()-self.press_pos).manhattanLength() <= W.QApplication.startDragDistance()):
            self.tools.pick(event.position())
        self.anchor = None
        self.setCursor(C.Qt.CursorShape.CrossCursor if self.tools.measuring else C.Qt.CursorShape.ArrowCursor)

    def mouseDoubleClickEvent(self,event):
        if event.button()==C.Qt.MouseButton.LeftButton and not self.tools.measuring:
            self.tools.pick(event.position(),focus=True)
            self.anchor = None
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        if self.anchor is None:
            return
        delta = event.position() - self.anchor
        if delta.manhattanLength():
            self.navigated.emit()
        self.anchor = event.position()
        if event.buttons() & (C.Qt.MouseButton.RightButton | C.Qt.MouseButton.MiddleButton):
            az = radians(self.azimuth)
            scale = self.distance / max(self.height(), 1)
            el = radians(self.elevation)
            self.center[0] -= (sin(az)*delta.x() + cos(az)*sin(el)*delta.y()) * scale
            self.center[1] += (cos(az)*delta.x() - sin(az)*sin(el)*delta.y()) * scale
            self.center[2] += cos(el)*delta.y()*scale
        else:
            self.azimuth = (self.azimuth - .4 * delta.x()) % 360
            self.elevation = max(-89., min(89., self.elevation + .35 * delta.y()))
        self.dirty = True

    def wheelEvent(self, event):
        self.navigated.emit()
        self.tools.phase.stop()
        self.distance = max(.015, min(1000., self.distance * exp(-event.angleDelta().y() / 900)))
        self.dirty = True
        event.accept()


class Fields:
    def __init__(self, form):
        self.form = form
        self.widgets = {}

    def clear(self):
        self.widgets.clear()
        while self.form.rowCount():
            self.form.removeRow(0)

    def add(self, key, label, value, choices=None):
        if choices is None:
            if isinstance(value, (list, tuple)):
                value = " ".join(f"{v:.10g}" for v in value)
            widget = W.QLineEdit(str(value))
            widget.setCursorPosition(0)
            widget.setToolTip(str(value))
            widget.textChanged.connect(widget.setToolTip)
        else:
            widget = W.QComboBox()
            widget.addItems(choices)
            widget.setCurrentText(value)
        widget.setObjectName("prop_" + key)
        widget.setMinimumWidth(75)
        self.form.addRow(label, widget)
        self.widgets[key] = widget
        return widget

    def value(self, key):
        widget = self.widgets[key]
        return widget.currentText() if isinstance(widget, W.QComboBox) else widget.text().strip()

    def numbers(self, key, count):
        text = self.value(key).replace(",", " ").replace("，", " ")
        try:
            values = [float(x) for x in text.split()]
        except ValueError:
            values = []
        if len(values) != count:
            raise ValueError(f"{key} 需要 {count} 个用空格分隔的数字")
        return values


class FormDialog(W.QDialog):
    def __init__(self, title, parent):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(380)
        layout = W.QVBoxLayout(self)
        form = W.QFormLayout()
        layout.addLayout(form)
        self.fields = Fields(form)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Ok |
                                     W.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


STYLE = """
QWidget { font-family: 'Segoe UI', 'Microsoft YaHei UI'; font-size: 13px; color: #202124;
          selection-color: #ffffff; selection-background-color: #185ca6; }
QMainWindow, QWidget#workspace, QDialog, QDockWidget { background: #f0f0f0; }
QMenuBar, QStatusBar, QToolBar { background: #f7f7f7; }
QMenuBar { border-bottom: 1px solid #cecece; }
QMenuBar::item { padding: 4px 9px; }
QMenuBar::item:selected, QMenu::item:selected { background: #dbeaff; color: #112f52; }
QMenu { background: #fff; border: 1px solid #a8a8a8; }
QStatusBar { border-top: 1px solid #c4c4c4; }
QToolBar { spacing: 4px; padding: 4px; border: 0; border-bottom: 1px solid #c2c2c2; }
QToolButton { padding: 4px 8px; border: 1px solid transparent; border-radius: 1px; }
QToolButton:hover, QPushButton:hover { background: #e5f1fb; border-color: #0078d4; }
QToolButton:checked, QToolButton:pressed, QPushButton:pressed, QPushButton:checked {
    background: #d9e9fc; border-color: #5594d4; color: #073f7d; }
QFrame#panel { background: #fff; border: 1px solid #ccc; }
QLabel#heading { font-size: 14px; font-weight: 600; color: #1c2228; }
QLabel#muted { color: #555b63; font-size: 12px; }
QLabel#brand { font-size: 20px; color: #184979; font-weight: 700; padding: 0px 10px 0px 3px; }
QSplitter::handle, QMainWindow::separator { background: #ececec; width: 5px; height: 5px; }
QSplitter::handle:hover, QMainWindow::separator:hover { background: #7faade; }
QLineEdit, QComboBox {
    background: white; border: 1px solid #a4a7ac; border-radius: 1px; padding: 4px; }
QDoubleSpinBox, QSpinBox { min-height: 24px; }
QPushButton { padding: 5px 9px; background: #f3f3f3; border: 1px solid #abafb3; border-radius: 1px; }
QLineEdit:focus, QComboBox:focus,
QPushButton:focus, QToolButton:focus { border-color: #0067c0; }
QPushButton:disabled, QToolButton:disabled, QComboBox:disabled, QLineEdit:disabled {
    color: #777; background: #efefef; border-color: #d4d4d4; }
QPushButton#sendGoal:enabled, QPushButton#runScript:enabled, QPushButton#moveTip:enabled,
QPushButton#armPad:enabled { background: #145da5; color: white; border-color: #104f8f; }
QPushButton#sendGoal:enabled:hover, QPushButton#runScript:enabled:hover, QPushButton#moveTip:enabled:hover,
QPushButton#armPad:enabled:hover { background: #104a87; }
QTreeWidget { background: white; border: none; outline: none; }
QTreeWidget::item { padding: 4px 0px; }
QTreeWidget::item:selected { background: #d6e8fc; color: #093d73; }
QPlainTextEdit#console { font-family: 'Cascadia Mono', 'Consolas', 'Microsoft YaHei UI'; font-size: 12px;
                         background: #fafafa; border: 1px solid #c6c6c6; }
QDockWidget::title { padding: 5px; background: #e3e3e3; color: #1f2630; }
"""
