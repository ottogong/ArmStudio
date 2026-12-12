"""Calibrate the hardware input before one normalized snapshot is published to either sandbox."""
from dataclasses import asdict, dataclass
from math import isfinite
from statistics import median

from .gamepad_calibration import AxisCalibration


@dataclass(frozen=True)
class RawCalibration:
    center: float
    low: float
    high: float
    mode: str
    noise: float

    def __post_init__(self):
        AxisCalibration(self.center,self.low,self.high,self.mode)
        if type(self.noise) not in (float,int) or not isfinite(self.noise) or not 0<=self.noise<=.08:
            raise ValueError("原始轴中位抖动范围无效")

    def value(self,x):
        positive,negative=self.center+self.noise,self.center-self.noise
        if self.mode!="negative" and x>positive:
            return min(1.,(x-positive)/(self.high-positive))
        if self.mode!="positive" and x<negative:
            return max(-1.,(x-negative)/(negative-self.low))
        return 0.


def rule(data):
    if not isinstance(data,dict) or data.keys()!={"center","low","high","mode","noise"}:
        raise ValueError("原始轴标定字段不完整")
    return RawCalibration(**data)


class GuidedAxis:
    """Stages collect independent raw samples in the bridge's monotonic clock."""
    def __init__(self, token, index, mode):
        if not token or mode not in ("both","positive","negative"):
            raise ValueError("请选择设备与校准方向")
        self.token,self.index,self.mode=token,index,mode
        self.stages=["center"]+([mode] if mode!="both" else ["positive","negative"])
        self.centers=self.noises=None
        self.ends={}
        self.samples=[]
        self.stamps=[]

    def add(self, event):
        if event.get("token")!=self.token:
            raise ValueError("连接已更换，重新选择设备后再校准")
        stamp=event.get("sampled_ns")
        values=event.get("raw_axes")
        if type(stamp) is not int or (self.stamps and stamp<=self.stamps[-1]):
            return
        if (not isinstance(values,list) or not values or
                any(type(x) not in (float,int) or not isfinite(x) or not -1<=x<=1 for x in values)):
            raise ValueError("原始采样无效")
        size=len(self.centers) if self.centers else len(self.samples[0]) if self.samples else len(values)
        if len(values)!=size:
            raise ValueError("设备轴数发生变化")
        self.samples.append(tuple(values))
        self.stamps.append(stamp)
        # Keep a rolling hold window so that the hand can settle before clicking.
        while self.stamps and self.stamps[-1]-self.stamps[0]>650_000_000:
            self.samples.pop(0)
            self.stamps.pop(0)

    def finish_stage(self):
        if len(self.samples)<4 or self.stamps[-1]-self.stamps[0]<300_000_000:
            raise ValueError("请保持该位置至少 0.4 秒，等待四个独立的新采样")
        channels=list(zip(*self.samples))
        centers=[median(v) for v in channels]
        spread=[max(v)-min(v) for v in channels]
        stage=self.stages[0]
        if stage=="center":
            if self.index is not None and (not 0<=self.index<len(centers) or spread[self.index]>.08):
                raise ValueError("所选轴中位不稳定，请松开并保持")
            self.centers=centers
            self.noises=[max(abs(x-mid) for x in values)+.005 for values,mid in zip(channels,centers)]
            self.center_spread=spread
        else:
            if self.index is None:
                moved=[i for i,x in enumerate(centers) if abs(x-self.centers[i])>=.15]
                if len(moved)!=1:
                    raise ValueError("请只拨动一个原始轴，或先在映射中明确选择轴号")
                idx=moved[0]
            else:
                idx=self.index
            if self.center_spread[idx]>.08 or self.noises[idx]>.08:
                raise ValueError("该轴的中位样本不稳定，请取消后重新采集中位")
            if spread[idx]>.10 or abs(centers[idx]-self.centers[idx])<.15:
                raise ValueError("所选方向的行程不足或端点尚未稳定")
            if self.ends and (next(iter(self.ends.values()))-self.centers[idx])*(centers[idx]-self.centers[idx])>=0:
                raise ValueError("正、负端须在中位两侧，请拨向相反方向")
            self.index=idx
            self.ends[stage]=centers[idx]
        self.stages.pop(0)
        self.samples.clear()
        self.stamps.clear()
        if self.stages:
            return None
        c=self.centers[self.index]
        vals=[c,*self.ends.values()]
        low,high=min(vals),max(vals)
        physical="both" if low<c<high else "positive" if high>c else "negative"
        inverted=self.ends["positive"]<c if "positive" in self.ends else self.ends["negative"]>c
        return dict(index=self.index,invert=inverted,
                    calibration=asdict(RawCalibration(c,low,high,physical,self.noises[self.index])))
