"""从原始画面中心依次标定红、绿、蓝方块顶面。H 使用 OpenCV 的 0–179 色相环。"""
from copy import deepcopy
from time import monotonic

import cv2 as cv
import numpy as np


_NAMES = {"R": "红色", "G": "绿色", "B": "蓝色"}
_COLORS = tuple(_NAMES)
_MIN_GAP = 8


def _distance(h1, h2):
    return abs((h1 - h2 + 90) % 180 - 90)


def _median_h(hues):
    # 先以红色为中心展开，避免 178、179、0、1 的中位数落到青色。
    values = np.asarray(hues, dtype=np.int16)
    return int(np.rint(np.median((values + 30) % 180 - 30))) % 180


def _matches(color, h, s, v):
    # 采集门槛独立于旧掩膜，允许青绿色和天蓝色分别落在 H=84、98。
    if s < 93 or v < 33:
        return False
    if color == "R":
        # 暖肤色和木纹容易误作偏橙的红块，朝橙色方向收紧。
        return h >= 160 or (h <= 5 and s >= 130 + 10 * h and v >= 55)
    if color == "G":
        return 38 <= h <= 89
    return 90 <= h <= 136


def validate_profile(data):
    """验证保存的中心色。丢弃外部附带的阈值，使用实测中心重新计算。"""
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("不支持的色相标定格式")
    records = data.get("samples")
    if not isinstance(records, list) or len(records) != 3:
        raise ValueError("色相标定需要红、绿、蓝三组样本")
    samples = []
    for color, record in zip(_COLORS, records):
        if not isinstance(record, dict) or record.get("color") != color:
            raise ValueError("请按红、绿、蓝的顺序标定")
        rgb = record.get("rgb")
        h, s, v = (record.get(key) for key in ("h", "s", "v"))
        if (not isinstance(rgb, list) or len(rgb) != 3 or type(h) is not int or not 0 <= h < 180
                or not all(type(n) is int and 0 <= n <= 255 for n in [*rgb, s, v])
                or not _matches(color, h, s, v)):
            raise ValueError(f"{_NAMES[color]}样本无效，请重新采集")
        if any(_distance(h, old["h"]) < _MIN_GAP for old in samples):
            raise ValueError("两个样本色相太接近，请检查光线和方块颜色")
        samples.append(dict(color=color, rgb=rgb.copy(), h=h, s=s, v=v))
    return dict(version=1, samples=samples)


def hue_ranges(profile):
    """返回包含端点的 H 区间，红色跨零时拆成两段。检测时仍要求 S≥93、V≥33。"""
    red, green, blue = (sample["h"] for sample in validate_profile(profile)["samples"])
    red = red - 180 if red > 90 else red
    # 用相邻中心的中点截断各自的容差。中点只归一侧，绿色不会吞掉天蓝色。
    rg, gb, br = (red + green) // 2, (green + blue) // 2, (blue + red + 180) // 2
    lo, hi = max(red - 13, br + 1 - 180), min(red + 13, rg)
    reds = [(0, hi), (lo + 180, 179)] if lo < 0 <= hi else [(lo % 180, hi % 180)]
    return {"R": reds,
            "G": [(max(green - 18, rg + 1), min(green + 18, gb))],
            "B": [(max(blue - 22, gb + 1), min(blue + 22, br))]}


class HueCalibration:
    def __init__(self):
        self.samples = []
        self.interrupt()

    @property
    def profile(self):
        if len(self.samples) == 3:
            return validate_profile(dict(version=1, samples=self.samples))
        return None

    def interrupt(self):
        self._stable = []
        self._last = None

    def undo(self):
        if self.samples:
            self.samples.pop()
        self.interrupt()

    @staticmethod
    def box(size):
        """原图切片 [y0:y1, x0:x1]，左上角对齐检测器的 2×2 面积缩放网格。"""
        w, h = size
        if min(w, h) < 56:
            raise ValueError("画面过小，无法采集中心色块")
        x, y = (w - 56) // 4 * 2, (h - 56) // 4 * 2
        return x, y, x + 56, y + 56

    def process(self, bgr, now=None):
        """每个新画面调用一次，返回可直接传给预览界面的 JSON 数据。"""
        now = monotonic() if now is None else now

        def status(message, progress=0., captured=False):
            return dict(message=message, progress=float(progress), samples=deepcopy(self.samples),
                        profile=self.profile, rgb=rgb, h=h, captured=captured)

        def reject(message):
            self.interrupt()
            return status(message)

        x, y, right, bottom = self.box(bgr.shape[1::-1])
        patch = cv.resize(bgr[y:bottom, x:right], None, fx=.5, fy=.5, interpolation=cv.INTER_AREA)
        rgb = np.rint(np.median(patch.reshape(-1, 3), axis=0)).astype(int)[::-1].tolist()
        hues, sat, val = cv.split(cv.cvtColor(patch, cv.COLOR_BGR2HSV))
        valid = (sat >= 93) & (val >= 33)
        h = _median_h(hues[valid]) if valid.mean() >= .5 else None
        if len(self.samples) == 3:
            return status("三色已采集完成", 1.)
        color = _COLORS[len(self.samples)]
        name = _NAMES[color]
        if h is None or valid.mean() < .90:
            return reject(f"请用{name}方块顶面盖满中心框，避开反光和阴影")
        s, v = int(np.median(sat[valid])), int(np.median(val[valid]))
        uniform = (valid & (_distance(hues.astype(np.int16), h) <= 4)
                   & (np.abs(sat.astype(np.int16) - s) <= 38)
                   & (np.abs(val.astype(np.int16) - v) <= 42))
        if uniform.mean() < .90:
            return reject("框内颜色不均匀，请避开方块边缘和手指")
        if not _matches(color, h, s, v):
            return reject(f"请换成{name}方块，把手移出中心框")
        if any(_distance(h, sample["h"]) < _MIN_GAP for sample in self.samples):
            return reject(f"与已采颜色太接近，请确认{name}方块和光线")

        # 与这一段的第一帧比较，缓慢漂移、手遮挡或断流均重新计时。
        if self._stable:
            ah, a_s, av = self._stable[0][:3]
            if (not 0 < now - self._last <= .6 or _distance(h, ah) > 4
                    or abs(s - a_s) > 24 or abs(v - av) > 24):
                self.interrupt()
        if not self._stable:
            self._start = now
        self._last = now
        self._stable.append((h, s, v, *rgb))
        progress = min(1., round(now - self._start, 9) / .8, len(self._stable) / 5)
        if progress < 1:
            return status(f"{name}已对准，请保持不动", progress)

        frames = np.asarray(self._stable)
        s, v, *channels = np.rint(np.median(frames[:, 1:], axis=0)).astype(int).tolist()
        center = _median_h(frames[:, 0])
        if (not _matches(color, center, s, v)
                or any(_distance(center, sample["h"]) < _MIN_GAP for sample in self.samples)):
            return reject(f"请稳住{name}方块，检查光线")
        self.samples.append(dict(color=color, rgb=channels, h=center, s=s, v=v))
        self.interrupt()
        if len(self.samples) == 3:
            return status("三色已采集完成", 1., True)
        next_name = _NAMES[_COLORS[len(self.samples)]]
        return status(f"{name}已采好，请换{next_name}方块", 1., True)
