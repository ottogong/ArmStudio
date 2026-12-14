"""同机标准输入上的工具中心点（TCP）反馈。桌码坐标为 mm，采样时刻为 monotonic 秒。"""
from math import isfinite
from numbers import Real
import os
import re
from threading import Lock
from time import monotonic

import numpy as np


_MAX_LINE = 160
_DECIMAL = rb"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?"
_SAMPLE = re.compile(rb"@tcp " + b" ".join([b"(" + _DECIMAL + b")"] * 3))
_LEGACY = (b"R", b"L", b"S", b"H", b"T", b"U", b"C", b"P", b"F")


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError("末端坐标与时间必须是有限实数")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError("数值超过浮点范围") from exc
    if not isfinite(number):
        raise ValueError("末端坐标与时间必须是有限实数")
    return number


def _time(value):
    stamp = monotonic() if value is None else _finite(value)
    if stamp < 0:
        raise ValueError("需要同机单调时钟的采样时刻")
    return stamp


def encode_tcp(x_mm=None, y_mm=None, stamp=None) -> bytes:
    """不传坐标即关闭优先。转发已有反馈时应传原采样时间，避免把旧测量当成新测量。"""
    if x_mm is None and y_mm is None:
        return b"@tcp off\n"
    return f"@tcp {_time(stamp)!r} {_finite(x_mm)!r} {_finite(y_mm)!r}\n".encode("ascii")


def iter_commands(stream):
    """从 fd（建议 0）或原始二进制流按行读命令。丢弃超长或截断行，绝不执行其后缀。"""
    line = bytearray()
    dropping = False
    while True:
        chunk = os.read(stream, 256) if isinstance(stream, int) else stream.read(256)
        if not chunk:
            if line:
                yield b"@tcp off"
            return
        for char in chunk:
            if char == 10:
                if not dropping and line:
                    yield bytes(line).removesuffix(b"\r")
                line.clear()
                dropping = False
            elif not dropping:
                if len(line) == _MAX_LINE:
                    line.clear()
                    dropping = True
                    yield b"@tcp off"
                else:
                    line.append(char)


class TcpInput:
    """输入线程只更新最近一次有效反馈。每次识别时检查时效，无需排队。"""
    def __init__(self, timeout_s=0.3):
        self.timeout_s = _finite(timeout_s)
        if self.timeout_s <= 0:
            raise ValueError("反馈的有效时间必须大于零")
        self._lock = Lock()
        self._sample = None
        self._latest = None

    def feed(self, line: bytes, now=None):
        """输入一条命令，返回本次是否接收了有效坐标。坏数据立即撤销动态优先。"""
        with self._lock:
            if isinstance(line, bytes) and len(line) <= _MAX_LINE + 2:
                command = line.removesuffix(b"\n").removesuffix(b"\r")
                if command in _LEGACY:
                    return False
                match = _SAMPLE.fullmatch(command)
                if match:
                    try:
                        stamp, x, y = (_finite(float(token)) for token in match.groups())
                        sample = (stamp, x, y)
                        # 同一采样原样重发不延长有效期，也不能复活已撤销的测量。
                        newer = self._latest is None or stamp > self._latest
                        if (newer or sample == self._sample) and 0 <= stamp <= _time(now) <= stamp + self.timeout_s:
                            self._sample = sample
                            self._latest = stamp
                            return True
                    except ValueError:
                        pass
            self._sample = None
            return False

    def current(self, now=None):
        """返回新的 [x_mm, y_mm] 数组。无数据、过期或时钟不一致时返回 None。"""
        with self._lock:
            if self._sample is not None:
                stamp, x, y = self._sample
                try:
                    if stamp <= _time(now) <= stamp + self.timeout_s:
                        return np.array((x, y), dtype=np.float64)
                except ValueError:
                    pass
                self._sample = None
            return None
