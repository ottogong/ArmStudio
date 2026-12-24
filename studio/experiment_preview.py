"""独立只读相机。只在相机变化时重绘，不运行历史算法或推进时钟。"""
from PySide6 import QtCore as C, QtWidgets as W

from .experiments import preview
from .experiment_ui_text import label
from .ui_widgets import Viewport


class Preview(W.QDialog):
    def __init__(self, parent, root, row):
        super().__init__(parent, C.Qt.WindowType.Window)
        self.setAttribute(C.Qt.WidgetAttribute.WA_DeleteOnClose)
        self.case_id = row["case_id"]
        self.resize(855, 660)
        layout = W.QVBoxLayout(self)
        info = W.QLabel(f"{row['algorithm']}    ·    #{row['case_id']}    ·    Seed {row['seed']}")
        info.setTextFormat(C.Qt.TextFormat.PlainText)
        layout.addWidget(info)
        self.view = Viewport()
        layout.addWidget(self.view, 1)
        self.hint = W.QLabel()
        self.set_language(parent.property("uiLanguage") or "zh")
        layout.addWidget(self.hint)
        self.timer = C.QTimer(self,interval=40)
        self.timer.timeout.connect(self.draw)
        self.scene = preview(root, row)
        self.destroyed.connect(lambda *_, scene=self.scene:scene.close())
        self.view.home(self.scene.project.data["scene"],self.scene.engine.framing())
        if not self.scene.engine._joints:
            self.view.azimuth, self.view.elevation = 90., -64.
        self.timer.start()

    def set_language(self, code):
        self.setWindowTitle(label("preview_title", code) + " · " + self.case_id)
        self.hint.setText(label("preview_hint", code))

    def draw(self):
        if self.isVisible() and self.view.dirty:
            try:
                self.view.draw_scene(self.scene.engine, False, True, False)
            except Exception as exc:
                self.timer.stop()
                self.hint.setText(str(exc))


def show_preview(parent,root,row):
    dialog = Preview(parent,root,row)
    dialog.show()
    return dialog
