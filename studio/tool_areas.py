"""同一个工具实例在主窗口区域和独立窗口之间迁移。业务逻辑仍由各工具管理。"""
from PySide6 import QtCore as C, QtWidgets as W
from shiboken6 import isValid

from .region_layout import LIMIT
from .region_panels import Panel
from .hardware_text import tr


TITLES = {
    "editor": "Python 编辑器", "instruments": "虚拟仪器", "vision": "视觉实验室",
    "runs": "运行分析", "replay": "三维回放", "gamepad": "手柄控制",
    "planning": "路径试算", "encoder_live": "编码器实时对照",
    "waypoints": "关节路点编排", "arduino": "Arduino 工作台",
    "desk_cv": "计算机视觉数据清洗",
    "experiments": "批量实验",
    "drive_lab": "传动与控制实验室",
    "python_tools": "Python 工程工具",
    **{key: tr(key) for key in ("hardware", "hardware_motion", "hardware_profile", "hardware_feedback",
                                 "hardware_records", "hardware_log")},
}


class ToolAreas(C.QObject):
    def __init__(self, board):
        super().__init__(board)
        self.board, self.ws, self.host = board, board.workspace, board.host
        self.slots = {}
        self.working = False
        for key, title in TITLES.items():
            board.panels[key] = Panel(title, lambda host, k=key: self.slot(k), True)

    def slot(self, key):
        # 只在真正选择某类工具时才创建窗口及其后台任务。
        if key not in self.slots:
            slot = W.QScrollArea(self.board.parking)
            slot.setFrameShape(W.QFrame.Shape.NoFrame)
            slot.setWidgetResizable(True)
            slot.setObjectName("toolArea_" + key)
            self.slots[key] = slot
        return self.slots[key]

    def owns(self, key, window):
        if window is None:
            return False
        if key == "editor":
            return self.ws.embedded(window)
        return key in self.slots and self.slots[key].widget() is window

    def watch(self, key, window):
        if key in TITLES:
            window._tool_key = key
            window._tool_flags = window.windowFlags()
            window._tool_size = window.size()
            window.installEventFilter(self)
            self.board.drag.watch(window, key)

    def eventFilter(self, obj, event):
        if self.working and event.type() == C.QEvent.Type.Hide and obj._tool_key in ("vision", "instruments", "replay"):
            # setParent 的瞬时隐藏无需停掉图像源、录像或回放。正常隐藏和关闭仍走工具原逻辑。
            return True
        if event.type() == C.QEvent.Type.Hide and not self.working:
            # Esc、工具自己的“独立”、“折叠”按钮以及异步关闭可能从内部移走内容。
            key = obj._tool_key
            C.QTimer.singleShot(0, self, lambda: self._hidden(key, obj))
        if event.type() == C.QEvent.Type.Show and obj._tool_key == "vision" and not obj.timer.isActive():
            obj.timer.start()
        return False

    def _hidden(self, key, obj):
        if self.host.workbenches.get(key) is not obj or not isValid(obj):
            return
        if obj.isWindow() and not obj.isHidden() and key == "gamepad":
            self.release_area(key)
        elif obj.isHidden() and self.owns(key, obj):
            self.release_area(key)
            if key != "waypoints" or not obj.retained:
                self.discard(key, obj)
        self.shortcuts()

    def editor_save_key(self):
        interface = getattr(self.host, "interface", None)
        return interface.commands.current("editor.save") if interface else "Ctrl+S"

    def shortcuts(self, *_):
        if self.ws.mode != "layout":
            return
        editor = self.host.workbenches.get("editor")
        arduino = self.host.workbenches.get("arduino")
        firmware = self.owns("arduino", arduino) and arduino.isVisible()
        editing = self.owns("editor", editor) and editor.isVisible()
        focus = W.QApplication.focusWidget()
        sketch = firmware and (not editing or (focus and arduino.isAncestorOf(focus)))
        if editing:
            editor.actions["save"].setShortcut("" if sketch else self.editor_save_key())
        if firmware:
            arduino.shortcut.setEnabled(bool(sketch))
        for action, original in self.ws.project_shortcuts.items():
            blocked = editing or (firmware and action.objectName() == "action_save")
            action.setShortcut("" if blocked else original)

    def leave(self):
        code = self.slots.get("editor")
        if code and code.widget() is self.ws.code:
            code.takeWidget()
            self.ws.split.insertWidget(0, self.ws.code)
        editor = self.host.workbenches.get("editor")
        if self.ws.embedded(editor):
            editor.actions["save"].setShortcut(self.editor_save_key())

    def release_focus(self, window):
        # Qt 会在父窗口保存最后一个焦点控件。切换顶层窗口前必须先移出编辑器
        # 等输入控件的焦点，否则下一次重排分隔条可能访问已销毁的子控件。
        child = window.focusWidget()
        if child is not None:
            child.clearFocus()
        self.ws.layouts.setFocus(C.Qt.FocusReason.OtherFocusReason)

    def attach(self, key, window):
        slot = self.slot(key)
        if window.isWindow():
            self.release_focus(window)
            if window.isMinimized() or window.isMaximized():
                window.setWindowState(C.Qt.WindowState.WindowNoState)
            window._tool_size = window.size()
        if key == "editor":
            if slot.widget() is not self.ws.code:
                slot.setWidget(self.ws.code)
            self.ws.code.show()
            self.ws.dock_editor(window)
        elif key == "gamepad":
            self.host.gamepad_dock.attach_region(window, slot)
        elif slot.widget() is not window:
            window.hide()
            window.setParent(slot.viewport(), C.Qt.WindowType.Widget)
            slot.setWidget(window)
            if isinstance(window, W.QMainWindow):
                window.statusBar().setSizeGripEnabled(False)
        window.show()

    def ensure(self, area):
        key = area.kind
        if key not in TITLES or self.working:
            return
        self.working = True
        try:
            window = self.host.workbenches.get(key) or self.host._tool_instance(key)
            self.attach(key, window)
        except Exception as exc:
            # 保存的布局可能在没有相应设备、工具链或驱动关节的其他工程中打开。
            self.host.log(f"{TITLES[key]} 打开失败 · {exc}")
            self.host.statusBar().showMessage(f"{TITLES[key]} 打开失败 · {exc}", 10000)
        finally:
            self.working = False
            self.shortcuts()

    def restore(self):
        if self.ws.mode == "layout":
            for area in self.board.leaves():
                if area.kind in TITLES and area.kind not in self.host.workbenches:
                    self.ensure(area)

    def discard(self, key, window):
        """调用者必须已经通过工具的 close() 确认。避免销毁下次复用的区域。"""
        if self.host.workbenches.get(key) is not window:
            return
        self.host.workbenches.pop(key, None)
        if key in self.slots and self.slots[key].widget() is window:
            self.slots[key].takeWidget()
        if key == "editor" and self.ws.embedded(window):
            self.ws.codebox.removeWidget(window)
        window.deleteLater()

    def close_area(self, area):
        key = area.kind
        window = self.host.workbenches.get(key)
        if self.owns(key, window):
            self.release_focus(window)
            if not window.close():
                return
            self.discard(key, window)
        self.release_area(key)

    def release_area(self, key):
        board = self.board
        area = board.find(key)
        if area is None:
            return
        if self.ws.mode != "layout":
            # 已切回传统工作区，此时不能从主窗口取走正在使用的三维面板。
            area.kind = "objects"
            area.previous_kind = None
            area.mount("objects", board.panels["objects"].create(self.host))
            board.changed()
            return
        old = area.previous_kind
        area.previous_kind = None
        if old and old not in TITLES and (not board.panels[old].shared or not board.find(old)):
            board.change(area, old)
        elif board.root is area or board.enlarged:
            board.change(area, "view" if board.find("view") is None else "objects")
        else:
            board.merge(area)
        self.shortcuts()

    def open(self, key, window):
        board = self.board
        area = board.find(key)
        if area is None:
            # 菜单优先复用工具区。只有一个画面时并排打开，避免挤掉主视图。
            existing = next((a for a in board.leaves() if a.kind in TITLES), None)
            target = board.enlarged or existing or max(board.leaves(), key=lambda a: a.width()*a.height())
            if target is board.root and target.kind == "view" and not self.ws.compact:
                self.dock(key, target, "right")
            else:
                self.dock(key, target, "center")
        else:
            if board.enlarged and area is not board.enlarged:
                board.focus_area(area)
            self.ensure(area)
        window.raise_()
        self.host.activateWindow()
        return window

    def dock(self, key, area, side):
        board = self.board
        if self.ws.mode != "layout" or key not in TITLES or area not in board.leaves():
            return
        current = board.find(key)
        if current:
            if board.enlarged and current is not board.enlarged:
                board.focus_area(current)
            self.ensure(current)
            return
        if side == "center" or board.enlarged or len(board.leaves()) >= LIMIT:
            board.change(area, key)
        else:
            board.split(area, "H" if side in ("left", "right") else "V",
                        kind=key, before=side in ("left", "top"))
        self.host.statusBar().showMessage(f"{TITLES[key]} 已放入布局 · 拖动区域标题栏空白处可移出", 4500)

    def floating(self, key, window, point=None):
        """取出原窗口，保留文档、曲线和各类工具内部状态。"""
        if self.ws.mode == "program" and key == "editor":
            self.ws.select("layout")
        self.working = True
        try:
            if not window.isWindow():
                self.release_focus(window)
            if key == "gamepad" and self.host.gamepad_dock.contains(window):
                self.host.gamepad_dock.detach()
            elif not window.isWindow():
                if key == "editor":
                    self.ws.codebox.removeWidget(window)
                    window.windowTitleChanged.disconnect(self.ws.filename.setText)
                    window.layout_tools.header = None
                    window.layout_tools.menu.removeAction(self.ws.files_menu.menuAction())
                    window.actions["save"].setShortcut(self.editor_save_key())
                else:
                    self.slots[key].takeWidget()
                window.setParent(self.host, window._tool_flags)
                if isinstance(window, W.QMainWindow):
                    window.statusBar().setSizeGripEnabled(True)
                window.resize(window._tool_size)
            if key == "arduino":
                window.shortcut.setEnabled(True)
            self.release_area(key)
            if window.isMinimized():
                window.showNormal()
            if point is not None:
                screen = W.QApplication.screenAt(point) or self.host.screen()
                rect = screen.availableGeometry()
                x = min(rect.right()-75, max(rect.left(), point.x()-window.width()//2))
                y = min(rect.bottom()-60, max(rect.top(), point.y()-14))
                window.move(x,y)
            window.show()
            window.raise_()
            window.activateWindow()
        finally:
            self.working = False
            self.shortcuts()
        return window
