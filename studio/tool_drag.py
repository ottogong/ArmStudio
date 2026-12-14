"""独立工具拖入布局。仅观察本工作台登记的窗口，不接管系统移动或缩放。"""
import ctypes as ct
from ctypes import wintypes as wt
from weakref import WeakValueDictionary, ref

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from shiboken6 import isValid

from .region_layout import LIMIT


_LABEL = {"left": "放到左侧", "right": "放到右侧", "top": "放到上方",
          "bottom": "放到下方", "center": "替换此区域"}


class _Preview(W.QWidget):
    """独立于被拖动的窗口，鼠标可穿透，保持原窗口的焦点与系统捕获。"""
    def __init__(self, parent):
        flags = C.Qt.WindowType
        super().__init__(parent, flags.Tool | flags.FramelessWindowHint | flags.WindowTransparentForInput |
                         flags.WindowDoesNotAcceptFocus | flags.NoDropShadowWindowHint)
        self.setObjectName("toolDropPreview")
        self.setAttribute(C.Qt.WA_TranslucentBackground)
        self.setAttribute(C.Qt.WA_ShowWithoutActivating)
        self.setAttribute(C.Qt.WA_TransparentForMouseEvents)
        self.side = None

    def present(self, rect, side):
        target = C.QRect(rect)
        if side in ("left", "right"):
            target.setWidth(rect.width() // 2)
            if side == "right":
                target.moveRight(rect.right())
        elif side in ("top", "bottom"):
            target.setHeight(rect.height() // 2)
            if side == "bottom":
                target.moveBottom(rect.bottom())
        target.adjust(2, 2, -2, -2)
        if self.isVisible() and self.side == side and self.geometry() == target:
            return
        self.side = side
        self.setGeometry(target)
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, event):
        p = G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        p.setPen(G.QPen(G.QColor("#1378c2"), 2))
        p.setBrush(G.QColor(49, 158, 232, 68))
        p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 6, 6)
        p.setPen(C.Qt.NoPen)
        p.setBrush(G.QColor("#084e84"))
        label = _LABEL[self.side]
        width = self.fontMetrics().horizontalAdvance(label) + 18
        box = C.QRect(0, 0, width, self.fontMetrics().height()+12)
        box.moveCenter(self.rect().center())
        p.drawRoundedRect(box, 5, 5)
        p.setPen(C.Qt.white)
        p.drawText(box, C.Qt.AlignCenter, label)


class ToolDrag(C.QObject):
    def __init__(self, board):
        super().__init__(board)
        self.board = board
        self.windows = WeakValueDictionary()
        self.preview = _Preview(board.host)
        self.source = self.pending = self.hwnd = None
        self.moved = False
        app = W.QApplication.instance()
        if app.platformName() == "windows":
            native = _WindowsMove(self)
            app.installNativeEventFilter(native)
            self.destroyed.connect(lambda *_: app.removeNativeEventFilter(native))

    def watch(self, window, key):
        self.windows[key] = window
        window.installEventFilter(self)

    def _floating(self, key, window):
        return (self.board.workspace.mode == "layout" and self.board.isVisible()
                and not self.board.host.isMinimized() and self.windows.get(key) is window
                and self.board.host.workbenches.get(key) is window and window is not None and isValid(window)
                and window.isWindow() and window.isVisible() and not window.isMinimized())

    def _arm(self, key, window, hwnd=None):
        self.cancel()
        if not self._floating(key, window):
            return False
        self.source = (key, window)
        self.hwnd = hwnd
        return True

    def begin(self, key, global_point):
        if not self._arm(key, self.windows.get(key)):
            return False
        self.move(global_point)
        return True

    def _hit(self, global_point):
        if not self.source or not self._floating(*self.source):
            return None
        point = global_point.toPoint() if isinstance(global_point, C.QPointF) else global_point
        clip = self.board.viewport() if isinstance(self.board, W.QAbstractScrollArea) else self.board
        visible = C.QRect(clip.mapToGlobal(C.QPoint()), clip.size())
        areas = self.board.leaves()
        for area in areas:
            if not area.isVisible():
                continue
            rect = C.QRect(area.mapToGlobal(C.QPoint()), area.size()).intersected(visible)
            if not rect.contains(point) or rect.width() < 24 or rect.height() < 24:
                continue
            x = (point.x() - rect.left()) / rect.width()
            y = (point.y() - rect.top()) / rect.height()
            distance, side = min((x, "left"), (1-x, "right"), (y, "top"), (1-y, "bottom"))
            if distance > .23 or self.board.enlarged or len(areas) >= LIMIT:
                side = "center"
            return area, side, rect
        return None

    def move(self, global_point):
        self.moved = self.source is not None
        hit = self._hit(global_point)
        if not hit:
            self.preview.hide()
            return False
        _, side, rect = hit
        self.preview.present(rect, side)
        return True

    def finish(self, global_point):
        hit = self._hit(global_point) if self.moved else None
        source = self.source
        self.cancel()
        if not hit:
            return False
        self.pending = (*source, *hit[:2])
        # 系统尚在退出移动循环，此时不可直接改变 HWND 的父级。
        C.QTimer.singleShot(0, self, self._apply)
        return True

    def _apply(self):
        if not self.pending:
            return
        key, window, area, side = self.pending
        self.pending = None
        if self._floating(key, window) and isValid(area) and area in self.board.leaves() and area.isVisible():
            self.board.dock_tool(key, area, side)

    def cancel(self):
        self.source = self.pending = self.hwnd = None
        self.moved = False
        self.preview.hide()

    def eventFilter(self, watched, event):
        current = self.source or self.pending
        if current and watched is current[1]:
            if event.type() == C.QEvent.KeyPress and event.key() == C.Qt.Key_Escape:
                self.cancel()
                return True
            if event.type() in (C.QEvent.Hide, C.QEvent.Close, C.QEvent.ParentChange):
                self.cancel()
        return False


class _WindowsMove(C.QAbstractNativeEventFilter):
    """窗体句柄可能因重挂变化，仅在系统进入移动循环时匹配当前顶层句柄。"""
    def __init__(self, drag):
        super().__init__()
        self.owner = ref(drag)
        self.key_state = ct.WinDLL("user32").GetKeyState
        self.key_state.restype = wt.SHORT

    def nativeEventFilter(self, event_type, message):
        drag = self.owner()
        if drag is None or event_type != b"windows_generic_MSG":
            return False, 0
        msg = wt.MSG.from_address(int(message))
        if msg.message == 0x0231:  # WM_ENTERSIZEMOVE，待移动时再显示提示
            for key, window in list(drag.windows.items()):
                if drag._floating(key, window) and int(window.internalWinId()) == msg.hWnd:
                    self.dpi_change = False
                    drag._arm(key, window, msg.hWnd)
                    break
        elif drag.hwnd and drag.hwnd == msg.hWnd:
            # Qt 6 的 Windows 插件有时只分发已提交的 WM_MOVE / WM_SIZE。
            if msg.message in (0x0216, 0x0003):  # WM_MOVING / WM_MOVE
                drag.move(G.QCursor.pos())
            elif msg.message == 0x02E0:  # WM_DPICHANGED，跨屏时系统会按比例调整尺寸
                self.dpi_change = True
            elif msg.message == 0x0005 and self.dpi_change:
                self.dpi_change = False
            elif msg.message == 0x0232:  # WM_EXITSIZEMOVE，系统可能自行消费 Esc
                if self.key_state(0x1B) & 0x8000:
                    drag.cancel()
                else:
                    drag.finish(G.QCursor.pos())
            elif (msg.message in (0x0214, 0x0005, 0x001F)  # WM_SIZING / WM_SIZE / WM_CANCELMODE
                  or msg.message == 0x001C and not msg.wParam  # WM_ACTIVATEAPP(FALSE)
                  or msg.message == 0x0100 and msg.wParam == 0x1B):
                drag.cancel()
        return False, 0
