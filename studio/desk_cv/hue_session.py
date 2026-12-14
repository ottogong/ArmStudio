"""USB 桌面的三色采样会话。采集和普通识别共享同一条 USB 流。"""
import json
from pathlib import Path

import cv2 as cv
import numpy as np
from ..hue_calibration import HueCalibration, hue_ranges, validate_profile


def read_profile(path):
    if path is None:
        return None, ""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return (validate_profile(data) if data is not None else None), ""
    except FileNotFoundError:
        return None, ""
    except (KeyError, TypeError, ValueError, OSError, OverflowError):
        return None, "已保存的色相数据无效，正在使用默认配色，请重新校准。"


class HueSession:
    def __init__(self, detector, tracker, path=None):
        self.detector, self.tracker, self.path = detector, tracker, path
        self.guide = None
        self.reload()

    def reload(self):
        self.profile, self.warning = read_profile(self.path)
        self.detector.set_hue_profile(self.profile)
        self.suspect_since = None
        self.alert_until = 0.

    def command(self, action):
        if action in ("H", "T"):
            self.guide = HueCalibration()
        elif action == "U" and self.guide:
            self.guide.undo()
        elif action in ("C", "P"):
            self.guide = None
            if action == "P":
                self.reload()
        # 禁止将上一套色相下的方块历史带入校准后的连续帧判定。
        self.tracker.previous.clear()
        self.suspect_since = None
        self.alert_until = 0.

    def sample(self, image, stamp):
        guide = self.guide
        size = image.shape[1::-1]
        if size != (1920, 1080):
            guide.interrupt()
            return image, {"message": "请使用横屏 1920 × 1080 的 USB 摄像头模式"}
        data = guide.process(image, stamp)
        if data["profile"] is not None:
            data["ranges"] = hue_ranges(data["profile"])
        # 先取原始 BGR，后画外框，采样避开文字、定位线和 JPEG 压缩。
        x0, y0, x1, y1 = guide.box(size)
        preview = image.copy()
        border = (79, 244, 173) if data["progress"] > 0 else (49, 221, 255)
        for pad, width, color in ((7, 12, (37, 35, 28)), (7, 6, border)):
            cv.rectangle(preview, (x0-pad, y0-pad), (x1+pad-1, y1+pad-1), color, width, cv.LINE_AA)
        return preview, data

    def hint(self, image, rows, stamp):
        """在实测顶面持续接近蓝绿分界时提示。缺少某种颜色本身不触发。"""
        if self.warning:
            return self.warning
        gb = self.detector.hue_limits
        boundary = (max(b for _, b in gb["G"]) + min(a for a, _ in gb["B"])) / 2
        valid = [r for r in rows if r["color"] in ("G", "B")]
        ambiguous = False
        if valid and self.detector.plane is not None:
            centers = self.detector.plane.pixels([[r["x_mm"], r["y_mm"]] for r in valid])
            for x, y in np.rint(centers).astype(int):
                if not (9 <= x < image.shape[1]-9 and 9 <= y < image.shape[0]-9):
                    continue
                patch = cv.cvtColor(image[y-9:y+9, x-9:x+9], cv.COLOR_BGR2HSV)
                hue, sat, val = np.median(patch, axis=(0, 1))
                if sat >= 93 and val >= 33 and abs(hue-boundary) <= 3.5:
                    ambiguous = True
                    break
        if ambiguous:
            if self.suspect_since is None:
                self.suspect_since = stamp
            if stamp - self.suspect_since >= 1.:
                self.alert_until = stamp + 3.
        else:
            self.suspect_since = None
        if stamp < self.alert_until:
            return "方块颜色接近蓝绿分界，若颜色显示有误，请点「三色校准」。"
        return ""
