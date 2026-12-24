"""XInput 读端。设备枚举和采样不参与关节映射。"""
import ctypes as ct
from dataclasses import dataclass, field
import sys

from .gamepad_exchange import AXES


@dataclass
class PadState:
    axes: dict = field(default_factory=dict)
    enable: bool = False


class _Pad(ct.Structure):
    _fields_ = [("buttons", ct.c_uint16), ("lt", ct.c_uint8), ("rt", ct.c_uint8),
                ("lx", ct.c_int16), ("ly", ct.c_int16), ("rx", ct.c_int16), ("ry", ct.c_int16)]


class _State(ct.Structure):
    _fields_ = [("packet", ct.c_uint32), ("pad", _Pad)]


class _Capabilities(ct.Structure):
    _fields_ = [("type", ct.c_uint8), ("subtype", ct.c_uint8), ("flags", ct.c_uint16),
                ("pad", _Pad), ("vibration", ct.c_uint16 * 2)]


def decode(sample):
    def signed(raw):
        return raw / (32768 if raw < 0 else 32767)
    axes = {key: signed(getattr(sample, key.lower())) for key in AXES[:4]}
    axes["RT-LT"] = (sample.rt - sample.lt) / 255
    return PadState(axes, bool(sample.buttons & 0x0100))


class XInput:
    def __init__(self):
        self.dll = None
        if sys.platform == "win32":
            for name in ("xinput1_4.dll", "xinput9_1_0.dll"):
                try:
                    dll = ct.WinDLL(name, winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
                except OSError:
                    continue
                dll.XInputGetState.argtypes = [ct.c_uint32, ct.POINTER(_State)]
                dll.XInputGetState.restype = ct.c_uint32
                dll.XInputGetCapabilities.argtypes = [ct.c_uint32, ct.c_uint32, ct.POINTER(_Capabilities)]
                dll.XInputGetCapabilities.restype = ct.c_uint32
                self.dll = dll
                break

    def devices(self):
        if self.dll is None:
            return []
        return [index for index in range(4)
                if self.dll.XInputGetCapabilities(index, 1, ct.byref(_Capabilities())) == 0]

    def read(self, index):
        data = _State()
        if self.dll is None or self.dll.XInputGetState(index, ct.byref(data)) != 0:
            return None
        return decode(data.pad)
