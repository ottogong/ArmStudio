"""Receive Windows session changes on a stable, hidden HWND across gamepad docking."""
import ctypes
from ctypes import wintypes

from PySide6 import QtWidgets as W


class SessionNotifications(W.QWidget):
    def __init__(self, host, changed):
        super().__init__(host)
        self.hide()
        self.changed = changed
        self.hwnd = int(self.winId())
        self.registered = False
        try:
            self.wts = ctypes.WinDLL("wtsapi32", winmode=0x800)
        except OSError:
            return  # Ordinary Qt focus and minimize handling still runs.
        self.wts.WTSRegisterSessionNotification.argtypes = [wintypes.HWND, wintypes.DWORD]
        self.wts.WTSUnRegisterSessionNotification.argtypes = [wintypes.HWND]
        self.registered = bool(self.wts.WTSRegisterSessionNotification(self.hwnd, 0))  # This session.

    def nativeEvent(self, event_type, message):
        if event_type == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x02b1 and msg.wParam in (7, 8):  # WTS_SESSION_LOCK / UNLOCK
                self.changed(msg.wParam == 7)
                return True, 0
        return super().nativeEvent(event_type, message)

    def shutdown(self):
        if self.registered:
            self.wts.WTSUnRegisterSessionNotification(self.hwnd)
            self.registered = False
