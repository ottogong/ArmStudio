"""区域内容注册表。工厂每次产生一个局部视图，shared 只借用一个已有控件。"""
from dataclasses import dataclass
from math import degrees
from time import monotonic
from typing import Callable
from weakref import ref

from PySide6 import QtCore as C, QtWidgets as W

from .ui_widgets import Viewport


@dataclass(frozen=True)
class Panel:
    title: str
    create: Callable
    shared: bool = False


class CameraView(Viewport):
    """可独立旋转、测距的观察视图，不装入主视图的拖动或执行控件。"""
    def __init__(self, host):
        super().__init__()
        self.setObjectName("regionCamera")
        self.setMinimumSize(98, 60)
        self._root = self._last = None
        self._next = 0.
        self._engine = None
        self.setToolTip("独立视角 · 左拖旋转，右拖平移，滚轮缩放。摆放和末端拖动在三维主视图中操作。")

    def refresh_region(self, host, state):
        engine = host.session.engine
        if self._engine is None or self._engine() is not engine:
            self.tools.bind(host.project.root)
            if self._root != host.project.root:
                self.azimuth, self.elevation = 90., -89.9
                self.fit_bounds(engine.framing())
                self.center = list(self.center)
                self._root = host.project.root
            self._engine = ref(engine)
            self.dirty = True
        flags = tuple(c.isChecked() for c in host.overlays)
        key = state["time"], flags, host.session.reset_generation, engine.rect_revision
        now = monotonic()
        if self.dirty or (self._last != key and now >= self._next):
            self.draw_scene(engine, *flags)
            self._last, self._next = key, now + .095


class Readout(W.QTableWidget):
    def __init__(self, objects):
        super().__init__()
        self.objects = objects
        self.setObjectName("regionObjects" if objects else "regionJoints")
        labels = (["物体", "X", "Y", "Z"] if objects else ["关节", "反馈", "目标", "单位"])
        self.setColumnCount(len(labels))
        self.setHorizontalHeaderLabels(labels)
        self.setToolTip("世界坐标 · 物体中心 · 毫米" if objects else "当前仿真关节反馈与目标")
        self.verticalHeader().hide()
        self.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Stretch)
        self.horizontalHeader().setSectionResizeMode(0, W.QHeaderView.ResizeMode.ResizeToContents)
        self.horizontalHeader().setMinimumSectionSize(72)
        self.setAlternatingRowColors(True)
        self.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        self.setFrameShape(W.QFrame.Shape.NoFrame)
        self._rows = None
        self._next = 0.

    def refresh_region(self, host, state):
        now = monotonic()
        if now < self._next:
            return
        self._next = now + .12
        rows = []
        if self.objects:
            for name, pos in state["objects"].items():
                rows.append([name, *(f"{x*1000:.1f}" for x in pos)])
        else:
            for name, joint in state["joints"].items():
                turn = joint["kind"] == "hinge"
                scale = degrees(1.) if turn else 1000.
                values = ["—" if joint[k] is None else f"{joint[k]*scale:.2f}" for k in ("value", "target")]
                rows.append([name, *values, "°" if turn else "mm"])
        if rows == self._rows:
            return
        self._rows = rows
        self.clearSpans()
        self.setRowCount(max(1, len(rows)))
        if not rows:
            rows = [["暂无物体" if self.objects else "当前工程没有可动关节"]]
            self.setSpan(0, 0, 1, self.columnCount())
        for i, row in enumerate(rows):
            for j, text in enumerate(row):
                cell = self.item(i, j)
                if cell is None:
                    cell = W.QTableWidgetItem()
                    self.setItem(i, j, cell)
                cell.setText(text)
                cell.setToolTip(text)
                cell.setTextAlignment(C.Qt.AlignmentFlag.AlignCenter)


def registry(workspace):
    return {
        "view": Panel("三维主视图", lambda host: workspace.view, True),
        "camera": Panel("三维观察", CameraView),
        "tree": Panel("项目结构", lambda host: workspace.tree, True),
        "right": Panel("关节与属性", lambda host: workspace.right, True),
        "log": Panel("脚本与日志", lambda host: workspace.log, True),
        "objects": Panel("物体坐标 · mm", lambda host: Readout(True)),
        "joints": Panel("关节监视", lambda host: Readout(False)),
    }
