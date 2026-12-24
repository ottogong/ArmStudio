"""主工作台中的自由布局。Qt 分隔条组成二叉树，区域只借用现场。"""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .interface_resources import caption
from .region_layout import LayoutStore, LIMIT, PRESETS, DEFAULT, validate
from .region_panels import registry
from .tool_areas import TITLES, ToolAreas
from .tool_drag import ToolDrag


def glyph(name, dark=False):
    """与系统缩放一起绘制的分区和还原图标。"""
    pix = G.QPixmap(36, 36)
    pix.fill(C.Qt.GlobalColor.transparent)
    pix.setDevicePixelRatio(2.)
    p = G.QPainter(pix)
    p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
    p.setPen(G.QPen(G.QColor("#e4edf7" if dark else "#345269"), 1.35))
    if name == "float":
        p.drawPolyline([C.QPoint(8,4), C.QPoint(2,4), C.QPoint(2,16), C.QPoint(14,16), C.QPoint(14,10)])
        p.drawLine(7, 11, 16, 2)
        p.drawLine(10, 2, 16, 2)
        p.drawLine(16, 2, 16, 8)
    elif name == "close":
        p.drawLine(4, 4, 14, 14)
        p.drawLine(14, 4, 4, 14)
    elif name == "restore":
        p.drawRect(5, 2, 10, 10)
        p.setBrush(G.QColor("#2b3440" if dark else "#f2f6fa"))
        p.drawRect(2, 5, 10, 10)
    else:
        p.drawRoundedRect(2, 3, 14, 12, 1., 1.)
        if name == "H":
            p.drawLine(9, 3, 9, 15)
        elif name == "V":
            p.drawLine(2, 9, 16, 9)
        else:
            p.drawLine(3, 6, 15, 6)
    p.end()
    return G.QIcon(pix)


class Branch(W.QSplitter):
    def __init__(self, axis, ratio):
        super().__init__(C.Qt.Orientation.Horizontal if axis == "H" else C.Qt.Orientation.Vertical)
        self.axis, self.ratio = axis, ratio
        self.setObjectName("areaSplitter")
        self.setHandleWidth(6)
        self.setChildrenCollapsible(False)
        self.setOpaqueResize(False)
        self.splitterMoved.connect(self.remember)

    def remember(self):
        a, b = self.sizes()
        if a and b:
            self.ratio = a / (a + b)

    def balance(self):
        self.setSizes([round(10000*self.ratio), round(10000*(1-self.ratio))])

    def dump(self):
        return [self.axis, self.ratio, self.widget(0).dump(), self.widget(1).dump()]


class Header(W.QFrame):
    def __init__(self, area):
        super().__init__()
        self.area = area
        self.drag_origin = None
        self.setObjectName("areaHeader")
        row = W.QHBoxLayout(self)
        row.setContentsMargins(3, 2, 3, 2)
        row.setSpacing(1)
        self.chooser = W.QToolButton()
        self.chooser.setObjectName("areaKind")
        self.chooser.setPopupMode(W.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.chooser.setToolTip("切换区域内容 · 已打开的独占面板会交换位置")
        self.menu = W.QMenu(self.chooser)
        self.menu.aboutToShow.connect(self.populate)
        self.chooser.setMenu(self.menu)
        self.chooser.setSizePolicy(W.QSizePolicy.Policy.Preferred, W.QSizePolicy.Policy.Fixed)
        row.addWidget(self.chooser)
        row.addStretch()
        self.setToolTip("双击空白处最大化或还原 · 右键管理分区")
        self.actions = {}
        self.buttons = {}
        for key, text, func in [
                ("float", "移到独立窗口", self.float_tool),
                ("H", "左右拆分", lambda: area.board.split(area, "H")),
                ("V", "上下拆分", lambda: area.board.split(area, "V")),
                ("maximize", "最大化区域", lambda: area.board.maximize(area)),
                ("close", "关闭区域，合并到相邻区域", self.close_area)]:
            action = G.QAction(glyph(key), text, self)
            action.triggered.connect(area.board.host._guard(func))
            button = W.QToolButton()
            button.setObjectName("area_" + key)
            button.setDefaultAction(action)
            row.addWidget(button)
            self.actions[key], self.buttons[key] = action, button

    def update_state(self, count, enlarged):
        tool = self.area.kind in TITLES
        self.actions["float"].setVisible(tool)
        self.buttons["float"].setVisible(tool)
        self.setCursor(C.Qt.CursorShape.OpenHandCursor if tool else C.Qt.CursorShape.ArrowCursor)
        self.actions["close"].setEnabled(tool or (count > 1 and not enlarged))
        self.actions["close"].setText("关闭工具" if tool else "关闭区域，合并到相邻区域")
        for key in ("H", "V"):
            self.actions[key].setEnabled(not enlarged and count < LIMIT)
        zoom = self.actions["maximize"]
        zoom.setEnabled(count > 1)
        zoom.setText("还原区域" if enlarged else "最大化区域")
        zoom.setIcon(glyph("restore" if enlarged else "maximize"))
        self.retranslate()
        self.setToolTip("拖动空白处移出工具 · 双击最大化或还原" if tool else "双击空白处最大化或还原 · 右键管理分区")
        self.fit_buttons(self.width())

    def retranslate(self):
        board = self.area.board
        self.chooser.setText(board.panel_title(self.area.kind))
        for key, source in (("float","移到独立窗口"), ("H","左右拆分"), ("V","上下拆分"),
                            ("close", "关闭工具" if self.area.kind in TITLES else "关闭区域，合并到相邻区域"),
                            ("maximize", "还原区域" if board.enlarged else "最大化区域")):
            self.actions[key].setText(caption(source, board.host.property("uiLanguage")))
            icon = "restore" if key == "maximize" and board.enlarged else key
            self.actions[key].setIcon(glyph(icon, board.host.property("uiTheme") == "dark"))

    def close_area(self):
        if self.area.kind in TITLES:
            self.area.board.tools.close_area(self.area)
        else:
            self.area.board.merge(self.area)

    def float_tool(self, point=None):
        self.area.board.host.show_tool(self.area.kind, floating=True, drop_point=point)

    def mousePressEvent(self, event):
        if self.area.kind in TITLES and event.button() == C.Qt.MouseButton.LeftButton:
            self.drag_origin = event.globalPosition().toPoint()
            self.setCursor(C.Qt.CursorShape.ClosedHandCursor)
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        origin, self.drag_origin = self.drag_origin, None
        self.unsetCursor()
        point = event.globalPosition().toPoint()
        if origin is not None and (point-origin).manhattanLength() > W.QApplication.startDragDistance():
            self.area.board.host._guard(lambda: self.float_tool(point))()
        else:
            super().mouseReleaseEvent(event)

    def populate(self):
        self.menu.clear()
        board = self.area.board
        if board.enlarged:
            switch = self.menu.addMenu(caption("转到其他区域",board.host.property("uiLanguage")))
            for i, area in enumerate(board.leaves(), 1):
                if area is not self.area:
                    switch.addAction(f"{i}   {board.panel_title(area.kind)}",
                                     board.host._guard(lambda a=area: board.focus_area(a)))
            self.menu.addSeparator()
        for key, spec in board.panels.items():
            if key == "editor":
                self.menu.addSeparator()
            swap = spec.shared and key != self.area.kind and board.find(key)
            action = self.menu.addAction(board.panel_title(key) + ("   ·   "+caption("交换位置",board.host.property("uiLanguage")) if swap else ""))
            action.setData(key)
            action.setCheckable(True)
            action.setChecked(key == self.area.kind)
            action.triggered.connect(board.host._guard(lambda k=key: board.change(self.area, k)))
        self.menu.addSeparator()
        self.menu.addActions(list(self.actions.values()))

    def contextMenuEvent(self, event):
        self.menu.popup(event.globalPos())

    def mouseDoubleClickEvent(self, event):
        if event.button() == C.Qt.MouseButton.LeftButton:
            self.actions["maximize"].trigger()

    def resizeEvent(self, event):
        self.fit_buttons(event.size().width())
        super().resizeEvent(event)

    def fit_buttons(self, width):
        for key in ("H", "V"):
            self.buttons[key].setVisible(width >= (285 if self.area.kind in TITLES else 222))
        self.buttons["close"].setVisible(width >= (215 if self.area.kind in TITLES else 158))


class Region(W.QFrame):
    def __init__(self, board, kind):
        super().__init__()
        self.board, self.kind = board, kind
        self.previous_kind = None
        self.setObjectName("workspaceArea")
        self.setMinimumSize(148, 96)
        self.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Ignored)
        col = W.QVBoxLayout(self)
        col.setContentsMargins(1, 1, 1, 1)
        col.setSpacing(0)
        self.header = Header(self)
        col.addWidget(self.header)
        self.body = W.QScrollArea()
        self.body.setWidgetResizable(True)
        self.body.setFrameShape(W.QFrame.Shape.NoFrame)
        self.body.setMinimumSize(0, 0)
        self.body.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Ignored)
        col.addWidget(self.body, 1)
        self.failed = False

    def dump(self):
        return self.kind

    def mount(self, kind, widget):
        self.kind, self.failed = kind, False
        self.body.setWidget(widget)
        widget.show()
        self.board.tools.ensure(self)

    def take(self):
        current = self.body.widget()
        if current is not None and current.focusWidget() is not None:
            self.board.tools.release_focus(current)
        widget = self.body.takeWidget()
        if widget is not None:
            widget.hide()
            widget.setParent(self.board.parking)
        return widget

    def release(self):
        widget = self.take()
        if widget is not None and not self.board.panels[self.kind].shared:
            widget.deleteLater()


class RegionBoard(W.QScrollArea):
    def __init__(self, workspace):
        super().__init__()
        self.workspace, self.host = workspace, workspace.host
        self.panels = registry(workspace)
        self.store = LayoutStore(self.host.recent.profile)
        self.root = self.enlarged = None
        self.auto_focus = False
        self.setObjectName("regionBoard")
        self.setFrameShape(W.QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.parking = W.QWidget(self)
        self.parking.hide()
        self.drag = ToolDrag(self)
        self.tools = ToolAreas(self)
        W.QApplication.instance().focusChanged.connect(self.tools.shortcuts)
        self.canvas = W.QWidget()
        self.row = W.QVBoxLayout(self.canvas)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSizeConstraint(W.QLayout.SizeConstraint.SetMinimumSize)
        self.setWidget(self.canvas)
        self.hide()

    def panel_title(self, kind):
        from .interface_resources import caption, text
        language = self.host.property("uiLanguage")
        if kind in TITLES:
            return text("tools.float_" + kind, language)
        return caption(self.panels[kind].title, language)

    def leaves(self):
        def walk(node):
            if isinstance(node, Region):
                yield node
            elif isinstance(node, Branch):
                yield from walk(node.widget(0))
                yield from walk(node.widget(1))
        return list(walk(self.root))

    def find(self, kind):
        return next((a for a in self.leaves() if a.kind == kind), None)

    def enter(self):
        ws = self.workspace
        ws.split.hide()
        for key, spec in self.panels.items():
            if spec.shared and key not in TITLES:
                widget = spec.create(self.host)
                widget.hide()
                widget.setParent(self.parking)
        ws.live.hide()
        for widget in (ws.view, ws.tree):
            widget.findChild(W.QLabel, "heading").hide()
        if self.root is None:
            self.load(self.store.initial(self.panels))
            if self.store.warning:
                self.host.statusBar().showMessage(self.store.warning, 9000)
        else:
            for area in self.leaves():
                if self.panels[area.kind].shared:
                    area.mount(area.kind, self.panels[area.kind].create(self.host))
        self.show()
        self.adapt(ws.compact)
        self.tools.shortcuts()
        self.host.viewport.dirty = True

    def leave(self):
        self.drag.cancel()
        self.hide()
        ws = self.workspace
        for area in self.leaves():
            if self.panels[area.kind].shared:
                area.take()
        self.tools.leave()
        ws.middle.insertWidget(0, ws.view)
        ws.middle.insertWidget(1, ws.log)
        ws.split.insertWidget(1, ws.tree)
        ws.split.insertWidget(3, ws.right)
        for widget in (ws.view, ws.tree):
            widget.findChild(W.QLabel, "heading").show()
        ws.split.show()
        self.host.viewport.dirty = True

    def load(self, tree):
        validate(tree, self.panels)

        def build(node):
            if isinstance(node, str):
                leaf = Region(self, node)
                spec = self.panels[node]
                if not spec.shared:
                    leaf.mount(node, spec.create(self.host))
                return leaf
            branch = Branch(node[0], node[1])
            branch.addWidget(build(node[2]))
            branch.addWidget(build(node[3]))
            branch.balance()
            return branch

        replacement = build(tree)
        self.enlarged = None
        self.auto_focus = False
        if self.root is not None:
            for area in self.leaves():
                area.release()
            self.row.removeWidget(self.root)
            self.root.hide()
            self.root.deleteLater()
        self.root = replacement
        self.row.addWidget(replacement)
        for area in self.leaves():
            spec = self.panels[area.kind]
            if spec.shared:
                area.mount(area.kind, spec.create(self.host))
        replacement.show()
        self.changed()
        self.adapt(self.workspace.compact)

    def changed(self):
        areas = self.leaves()
        for area in areas:
            area.header.update_state(len(areas), self.enlarged is not None)
        self.host.viewport.dirty = True
        self.canvas.updateGeometry()
        self.tools.shortcuts()

    def _replace(self, old, new):
        parent = old.parentWidget()
        if old is self.root:
            self.row.removeWidget(old)
            self.row.addWidget(new)
            self.root = new
        else:
            # 保持控件始终归属于同一个窗口，避免 Qt 把被替换的区域短暂升级为顶层窗口。
            index = parent.indexOf(old)
            old.setParent(self.parking)
            parent.insertWidget(index, new)
            parent.balance()
        new.show()

    def dock_tool(self, key, area, side):
        self.host._guard(lambda: self.tools.dock(key, area, side))()

    def split(self, area, axis, *, kind=None, before=False):
        if self.enlarged or len(self.leaves()) >= LIMIT or axis not in ("H", "V"):
            return
        if kind is None:
            if area.kind in ("view", "camera"):
                kind = "camera"
            else:
                kind = next((k for k in ("objects", "joints", "log", "tree", "right")
                             if self.find(k) is None), "camera")
        new = Region(self, kind)
        branch = Branch(axis, .5)
        self._replace(area, branch)
        for child in ((new, area) if before else (area, new)):
            branch.addWidget(child)
        new.mount(kind, self.panels[kind].create(self.host))
        area.show()
        new.show()
        branch.balance()
        self.changed()
        return new

    def merge(self, area):
        if self.enlarged or area is self.root:
            return
        parent = area.parentWidget()
        sibling = parent.widget(1 - parent.indexOf(area))
        area.release()
        sibling.setParent(self.parking)
        self._replace(parent, sibling)
        parent.hide()
        parent.deleteLater()
        self.changed()

    def change(self, area, kind):
        if kind == area.kind:
            return
        spec = self.panels[kind]
        other = self.find(kind) if spec.shared else None
        if other:
            # 交换而非重新创建，保留当前选择、表单编辑和视角。
            area.previous_kind, other.previous_kind = other.previous_kind, area.previous_kind
            widget = other.take()
            other.mount(area.kind, area.take())
        else:
            if kind in TITLES and area.kind not in TITLES:
                area.previous_kind = area.kind
            elif kind not in TITLES:
                area.previous_kind = None
            widget = spec.create(self.host)
            area.release()
        area.mount(kind, widget)
        self.changed()

    def maximize(self, area):
        if self.root is area:
            return
        self.auto_focus = False
        restore = self.enlarged is not None
        node = self.enlarged if restore else area
        self.enlarged = None if restore else node
        while node is not self.root:
            branch = node.parentWidget()
            branch.widget(1 - branch.indexOf(node)).setVisible(restore)
            if restore:
                branch.balance()
            node = branch
        self.changed()

    def focus_area(self, area):
        auto = self.auto_focus
        if self.enlarged:
            self.maximize(self.enlarged)
        self.maximize(area)
        self.auto_focus = auto

    def adapt(self, compact):
        # 窄屏只临时展开一个区域，用户主动还原或最大化时不再替他切换。
        if compact and self.enlarged is None and isinstance(self.root, Branch):
            self.maximize(self.find("desk_cv") or self.find("view") or self.leaves()[0])
            self.auto_focus = True
        elif not compact and self.auto_focus and self.enlarged:
            self.maximize(self.enlarged)

    def zoom_current(self):
        hovered = W.QApplication.widgetAt(G.QCursor.pos())
        areas = self.leaves()
        focus = W.QApplication.focusWidget()
        current = self.enlarged or next((a for w in (hovered, focus) if w is not None for a in areas
                                         if w is a or a.isAncestorOf(w)), None)
        self.maximize(current or self.find("view") or areas[0])

    def refresh(self, state):
        if not self.isVisible():
            return
        for area in self.leaves():
            if not area.isVisible() or area.failed:
                continue
            callback = getattr(area.body.widget(), "refresh_region", None)
            if callback:
                try:
                    callback(self.host, state)
                except Exception as exc:
                    area.failed = True
                    self.host.log(f"{self.panels[area.kind].title} 暂停刷新 · {exc}")

    def save_as(self):
        name, ok = W.QInputDialog.getText(self.host, "保存区域布局", "布局名称　·　保存后下次启动时使用",
                                          text=self.store.active or "我的布局")
        name = name.strip()
        if not ok:
            return
        if name in self.store.saved:
            if W.QMessageBox.question(self.host, "保存区域布局", f"覆盖布局「{name}」？") != W.QMessageBox.Yes:
                return
        self.store.save(name, self.root.dump(), self.panels)
        self.host.statusBar().showMessage(f"已保存布局「{name}」 · 下次启动时使用", 6500)

    def remove(self, name):
        if W.QMessageBox.question(self.host, "移除布局", f"移除保存的布局「{name}」？当前画面保持不变。") == W.QMessageBox.Yes:
            self.store.remove(name)

    def layouts_menu(self, menu):
        menu.clear()
        language = self.host.property("uiLanguage")
        for name, tree in PRESETS.items():
            menu.addAction(caption(name, language), self.host._guard(lambda t=tree: self.load(t)))
        if self.store.saved:
            menu.addSeparator()
            for name, tree in self.store.saved.items():
                action = menu.addAction(name.replace("&", "&&"), self.host._guard(lambda t=tree: self.load(t)))
                if name == self.store.active:
                    action.setText(action.text() + "    ·    启动")
            menu.addSeparator()
            remove = menu.addMenu(caption("移除已存布局", language))
            for name in self.store.saved:
                remove.addAction(name.replace("&", "&&"), self.host._guard(lambda n=name: self.remove(n)))
        menu.addSeparator()
        menu.addAction(self.workspace.save_layout)
        menu.addAction(caption("恢复标准布局", language), self.host._guard(lambda: self.load(DEFAULT)))
