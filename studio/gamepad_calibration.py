"""Per-axis normalization of already decoded controller inputs, before the jog dead zone."""
from dataclasses import dataclass
from math import isfinite
from statistics import median

from .gamepad_exchange import AXES


@dataclass(frozen=True)
class AxisCalibration:
    center: float
    low: float
    high: float
    mode: str

    def __post_init__(self):
        if (self.mode not in ("both", "positive", "negative")
                or not all(type(x) in (float, int) and isfinite(x) for x in (self.center, self.low, self.high))
                or not -1 <= self.low <= self.center <= self.high <= 1):
            raise ValueError("校准范围无效")
        if self.mode != "positive" and self.center-self.low < .15:
            raise ValueError("负向行程不足 0.15")
        if self.mode != "negative" and self.high-self.center < .15:
            raise ValueError("正向行程不足 0.15")

    def value(self, raw):
        if raw > self.center and self.mode != "negative":
            return min(1., (raw-self.center)/(self.high-self.center))
        if raw < self.center and self.mode != "positive":
            return max(-1., (raw-self.center)/(self.center-self.low))
        return 0.


class AxisCapture:
    def __init__(self, identity, axis, mode):
        if axis not in AXES or not identity:
            raise ValueError("请选择有效的来源与轴")
        self.identity, self.axis, self.mode = identity, axis, mode
        self.stage = "center"
        self.samples = []
        self.first_stamp = self.last_stamp = None

    def add(self, sample, stamp):
        if self.last_stamp is not None and stamp <= self.last_stamp:
            return
        value = sample.axes.get(self.axis, 0.)
        if not -1 <= value <= 1 or not isfinite(value):
            raise ValueError("输入无效")
        if len(self.samples) >= 3000:
            raise ValueError("采样已超过一分钟，请重新采集")
        self.samples.append(value)
        if self.first_stamp is None:
            self.first_stamp = stamp
        self.last_stamp = stamp

    def finish(self):
        count = len(self.samples)
        span = (self.last_stamp - self.first_stamp) / 1e9 if count else 0.
        if self.stage == "center":
            if count < 10 or span < .25:
                raise ValueError("请保持中位至少 0.25 秒，并取得 10 个新样本")
            ordered = sorted(self.samples)
            if ordered[-2]-ordered[1] > .08:
                raise ValueError("中位不稳定，请取消后重新采样")
            self.center = median(ordered)
            self.samples.clear()
            self.first_stamp = None
            self.stage = "range"
            return None
        if count < 20 or span < .6:
            raise ValueError("请扫遍所选方向至少 0.6 秒，并取得 20 个新样本")
        ordered = sorted(self.samples)
        # 两端各需至少两次观测，避免单个异常样本决定全行程。
        lo = min(self.center, ordered[1]) if self.mode != "positive" else self.center
        hi = max(self.center, ordered[-2]) if self.mode != "negative" else self.center
        return AxisCalibration(self.center, lo, hi, self.mode)


def calibrate(axes, profile):
    return {axis: profile[axis].value(axes.get(axis, 0.)) if axis in profile else axes.get(axis, 0.)
            for axis in AXES}
