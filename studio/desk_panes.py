"""视觉清洗区的两幅预览和方块表。预览使用独立的静止桌面，不推动主工程时钟。"""
import math
from pathlib import Path

import mujoco as mj
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .control import Session
from .desk_frame import DEPTH_MM, OPPOSITE_EDGE
from .project import Project
from .ui_widgets import Viewport

ROOT = Path(__file__).resolve().parents[1]
COLORS = {"R": ("红", [.9,.065,.04,1]), "G": ("绿", [.04,.72,.16,1]),
          "B": ("蓝", [.04,.2,.94,1])}


class DeskPanes:
    def table_session(self, edge):
        project = Project.open(ROOT / "examples/vision_table")
        project.data["scene"] = [x for x in project.data["scene"] if x["kind"] == "table"]
        if edge == OPPOSITE_EDGE:
            # 独立预览里的四张桌码是同一个模型，桌板中心保持不动。
            project.data["base"].update(pos=[0., DEPTH_MM/1000, 0.], euler=[0., 0., math.pi])
        session = Session(project)
        session.engine.viewport_overlay = self.overlay
        return session

    def build_panes(self, root):
        self.session = self.table_session(self.base_edge)
        self.pix = G.QPixmap()
        self.focused = self.press = None
        self.stack = W.QSplitter(C.Qt.Vertical)
        self.stack.setChildrenCollapsible(False)
        root.addWidget(self.stack, 1)
        self.panes = W.QSplitter(C.Qt.Horizontal)
        self.panes.setChildrenCollapsible(False)
        self.stack.addWidget(self.panes)
        self.feed = W.QLabel("等待图像", alignment=C.Qt.AlignCenter, objectName="feed")
        self.feed.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Ignored)
        self.view = Viewport()
        self.view.home(self.session.project.data["scene"])
        self.view.azimuth, self.view.elevation, self.view.distance = 90., -67., .72
        self.headers = {}
        for pane, title, tip in (
                (self.feed, "相机画面", "绿实线定位，黄虚线沿用。白点为原点。"),
                (self.view, "清洗后桌面", "拖动旋转，滚轮缩放。只同步这里已显示的方块。")):
            container = W.QWidget()
            body = W.QVBoxLayout(container)
            body.setContentsMargins(0, 0, 0, 0)
            body.setSpacing(4)
            header = W.QHBoxLayout()
            label = W.QLabel(title, objectName="paneTitle")
            label.setToolTip(tip)
            header.addWidget(label)
            header.addStretch()
            expand = W.QPushButton("放大", objectName="expand")
            expand.clicked.connect(lambda checked=False, p=pane: self.toggle_pane(p))
            header.addWidget(expand)
            self.headers[pane] = container, expand, label
            body.addLayout(header)
            body.addWidget(pane, 1)
            pane.setMinimumSize(205, 132)
            pane.setFocusPolicy(C.Qt.FocusPolicy.ClickFocus)
            pane.installEventFilter(self)
            self.panes.addWidget(container)
        self.feed.setCursor(C.Qt.PointingHandCursor)
        self.panes.setSizes([500, 500])
        self.escape = G.QShortcut(G.QKeySequence("Esc"), self)
        self.escape.setContext(C.Qt.WidgetWithChildrenShortcut)
        self.escape.setEnabled(False)
        self.escape.activated.connect(lambda: self.set_pane(None))
        lower = W.QWidget()
        below = W.QVBoxLayout(lower)
        below.setContentsMargins(0, 2, 0, 0)
        below.setSpacing(5)
        self.rates = W.QLabel(objectName="rates")
        self.rates.setWordWrap(True)
        self.rates.hide()
        below.addWidget(self.rates)
        self.state = W.QLabel("待连接    ·    可用历史实拍试跑，预览不会改变当前工程", objectName="state")
        self.state.setTextFormat(C.Qt.PlainText)
        self.state.setWordWrap(True)
        below.addWidget(self.state)
        self.grid = W.QTableWidget(0, 6)
        self.grid.setHorizontalHeaderLabels(["方块", "X (mm)", "Y (mm)", "角度 (°)", "采用 / 实测", "上次实测"])
        self.grid.horizontalHeaderItem(3).setToolTip("正方形朝向，按 90° 取模")
        self.grid.horizontalHeaderItem(4).setToolTip("近 5 秒内，按距坐标中位点的距离取最近一半求均值。")
        self.grid.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.grid.horizontalHeader()
        header.setMinimumSectionSize(72)
        header.setSectionResizeMode(W.QHeaderView.ResizeMode.Stretch)
        self.grid.verticalHeader().hide()
        self.grid.verticalHeader().setDefaultSectionSize(23)
        self.grid.setAlternatingRowColors(True)
        self.grid.setShowGrid(False)
        self.grid.setMinimumHeight(82)
        below.addWidget(self.grid, 1)
        self.stack.addWidget(lower)
        self.stack.setSizes([320, 265])

    def eventFilter(self, pane, event):
        kind = event.type()
        if kind == C.QEvent.Type.Resize and pane is self.feed:
            self.show_image()
        elif kind == C.QEvent.Type.MouseButtonPress:
            pane.setFocus(C.Qt.MouseFocusReason)
            self.press = None
            if event.button() == C.Qt.LeftButton and not (pane is self.view and self.view.tools.measuring):
                self.press = pane, event.position()
        elif kind == C.QEvent.Type.MouseMove and self.press:
            source, pos = self.press
            if source is pane and (event.position()-pos).manhattanLength() < W.QApplication.startDragDistance():
                return True
            self.press = None
        elif kind == C.QEvent.Type.MouseButtonRelease and self.press:
            source, pos = self.press
            self.press = None
            if (source is pane and event.button() == C.Qt.LeftButton and pane.rect().contains(event.position().toPoint())
                    and (event.position()-pos).manhattanLength() < W.QApplication.startDragDistance()):
                self.toggle_pane(pane)
        return super().eventFilter(pane, event)

    def toggle_pane(self, pane):
        self.set_pane(None if self.focused is pane else pane)

    def set_pane(self, selected):
        if self.focused is selected:
            return
        if self.focused is None:
            self.pair_sizes, self.stack_sizes = self.panes.sizes(), self.stack.sizes()
        self.focused = selected
        self.escape.setEnabled(selected is not None)
        for pane, (container, button, _title) in self.headers.items():
            container.setVisible(selected is None or pane is selected)
            button.setText("返回并排" if pane is selected else "放大")
        self.hint.setVisible(selected is None)
        self.grid.setVisible(selected is None)
        self.footer.setVisible(selected is None)
        if selected is None:
            self.panes.setSizes(self.pair_sizes)
            self.stack.setSizes(self.stack_sizes)
        else:
            self.stack.setSizes([1000, 1])
            selected.setFocus()
        self.view.dirty = True
        self.show_image()
        self.request_resolution()

    def show_image(self):
        if not self.pix.isNull() and not self.feed.isHidden():
            self.feed.setPixmap(self.pix.scaled(self.feed.contentsRect().size(), C.Qt.AspectRatioMode.KeepAspectRatio,
                                                C.Qt.TransformationMode.SmoothTransformation))

    def fill_grid(self):
        self.grid.setRowCount(len(self.rows))
        for i, r in enumerate(self.rows):
            name = f"{COLORS[r['color']][0]}  {r['id']}"
            if not self.demo and not r["stable"]:
                name += " · 复核中"
            stats = ["—", "单帧"] if self.demo else [
                f"{r['used']} / {r['samples']}", f"{r['age_s']:.2f} s" if not r["fresh"] else "本帧"]
            vals = [name, *[f"{r[k]:.1f}" for k in ("x_mm","y_mm","theta_deg")], *stats]
            for j, val in enumerate(vals):
                cell = self.grid.item(i, j)
                if cell is None:
                    cell = W.QTableWidgetItem()
                    self.grid.setItem(i, j, cell)
                cell.setText(val)
                cell.setForeground(G.QColor("#203b50" if r["fresh"] else "#955313"))
                if not self.demo:
                    cell.setToolTip(f"最近实测编号 {r['source_id']}，清洗编号 {r['id']}。轮候、跳点与漏检不会增加样本。")
                cell.setTextAlignment(C.Qt.AlignmentFlag.AlignCenter)

    def overlay(self, scene, _options):
        # 坐标和姿态使用与 block_sync 相同的单位。只画覆盖层，避免反复编译模型。
        for row in self.rows:
            if scene.ngeom >= scene.maxgeom:
                break
            angle = math.radians(row["theta_deg"])
            c, s = math.cos(angle), math.sin(angle)
            mj.mjv_initGeom(scene.geoms[scene.ngeom], mj.mjtGeom.mjGEOM_BOX,
                            np.full(3, .025), np.array([row["x_mm"]/1000, row["y_mm"]/1000, .025]),
                            np.array([c,-s,0,s,c,0,0,0,1.]), np.array(COLORS[row["color"]][1], np.float32))
            scene.ngeom += 1
