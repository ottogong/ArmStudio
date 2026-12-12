"""Observe the native automatic grab only while a Windows tip gesture owns it."""
import ctypes
from ctypes import wintypes
from PySide6 import QtCore as C, QtWidgets as W


class DragCapture(C.QAbstractNativeEventFilter):
    def __init__(self, cancel):
        super().__init__()
        self.cancel = cancel
        self.hwnd = None
        self.window_hwnd = None
        self.releasing = False
        self.user = ctypes.WinDLL("user32")
        self.user.GetCapture.restype = wintypes.HWND

    def begin(self, view):
        # QtTest can synthesize Qt mouse events without acquiring a Win32 grab.
        # A child widget normally shares the native top-level window.
        owner = self.user.GetCapture()
        if owner and owner == int(view.effectiveWinId()):
            self.hwnd = owner
            self.window_hwnd = int(view.window().winId())
            self.releasing = False
            W.QApplication.instance().installNativeEventFilter(self)

    def end(self, *, cancelled):
        owner = self.hwnd
        if owner is None:
            return
        self.hwnd = None
        self.window_hwnd = None
        W.QApplication.instance().removeNativeEventFilter(self)
        if cancelled and self.user.GetCapture() == owner:
            self.user.ReleaseCapture()

    def nativeEventFilter(self, event_type, message):
        if self.hwnd is None or event_type != b"windows_generic_MSG":
            return False, 0
        msg = wintypes.MSG.from_address(int(message))
        if msg.message == 0x02e0 and msg.hWnd == self.window_hwnd:  # WM_DPICHANGED before Qt remaps pixels.
            self.cancel()
            return False, 0
        if msg.hWnd != self.hwnd:
            return False, 0
        if msg.message == 0x0200 and not (msg.wParam & 1) and not self.releasing:  # Missing MK_LBUTTON.
            self.cancel()
            return False, 0
        if msg.message == 0x0202:  # WM_LBUTTONUP. Qt can release capture before dispatch to QWidget.
            self.releasing = True
        elif (msg.message == 0x001F  # WM_CANCELMODE
              or msg.message == 0x001C and not msg.wParam  # WM_ACTIVATEAPP(FALSE)
              or msg.message == 0x0215 and not self.releasing):  # WM_CAPTURECHANGED
            # Loss of native capture does not necessarily produce a Qt UngrabMouse.
            self.cancel()
        return False, 0
