"""In-process arbitration complements the OS exclusive serial handle."""
import os
from threading import Lock
from .contracts import DeviceError

_lock = Lock()
_active = set()


class PortLease:
    def __init__(self, port):
        name = str(port).strip()
        self.key = name.upper().removeprefix("\\\\.\\").rstrip(":") if "://" not in name else ""
        self.owned = False

    def acquire(self):
        if self.key:
            if os.environ.get("ARMSTUDIO_EXPERIMENT_WORKER") == "1":
                raise DeviceError("experiment_offline")
            with _lock:
                if self.key in _active:
                    raise DeviceError("port_busy", self.key)
                _active.add(self.key)
                self.owned = True

    def release(self):
        with _lock:
            if self.owned:
                _active.remove(self.key)
                self.owned = False
