"""把归档运动、原始采样曲线与间歇观测绘到同一仿真时钟上。"""
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from dataclasses import dataclass
from math import degrees, isfinite
import os
from pathlib import Path

import cv2 as cv
import numpy as np
from PySide6 import QtCore as C, QtGui as G

from .contact_analysis import _forces
from .replay_observations import ObservationPixels, camera_tracks, event_groups, latest, measurement_text


@dataclass(frozen=True)
class ExperimentLayout:
    signal: tuple
    observations: bool = False
    recording_id: str | None = None


def channel_title(signal):
    kind, first, second = signal
    if kind == "force":
        return f"{first} ↔ {second}   接触力 (N)"
    if kind == "effort":
        return f"{first}   驱动输出 ({'N·m' if second == 'hinge' else 'N'})"
    if kind == "power":
        return f"{first}   机械功率 (W)"
    return f"{first}   关节位置 ({'°' if second == 'hinge' else 'mm'})"


def signal_values(row, signal):
    kind, first, second = signal
    if kind == "force":
        force = _forces(row.get("contacts"), first, {second})
        return force["normal_n"], force["tangent_sum_n"]
    joint = (row.get("joints") or {}).get(first) or {}
    if joint.get("kind") != second:
        return None, None
    if kind in ("effort","power"):
        drive = joint.get("drive") or {}
        fields = ("joint_effort","actuator_effort") if kind=="effort" else ("power_w",None)
        return tuple(v if type(v) in (int,float) and isfinite(v) else None for v in (drive.get(k) for k in fields))
    values = []
    for key in ("target", "value"):
        n = joint.get(key)
        if type(n) in (int, float) and isfinite(n):
            values.append(degrees(n) if second == "hinge" else 1000*n)
        else:
            values.append(None)
    return tuple(values)


def _qimage(rgb):
    arr = np.ascontiguousarray(rgb)
    return G.QImage(arr.data, arr.shape[1], arr.shape[0], arr.strides[0],
                    G.QImage.Format.Format_RGB888).copy()


class _ObservationTiles:
    """顺序编码时只保留最近两张缩略图，倒退寻址仍可读回原始帧。"""
    def __init__(self, index, cancelled):
        self.frames = index["frames"]
        self.pixels = ObservationPixels(index)
        self.cache = OrderedDict()
        shape = C.QSize(index["width"], index["height"]).scaled(286,216,C.Qt.AspectRatioMode.KeepAspectRatio)
        self.size = shape.toTuple()
        self.low = self.high = None
        # 片段共用色标。长录像均布抽取至多 32 张定量程，超量程颜色饱和。
        try:
            for i in np.linspace(0,len(self.frames)-1,min(32,len(self.frames)),dtype=int):
                if cancelled():
                    raise InterruptedError("已取消读取相机观测")
                depth = self._small_depth(self.frames[i])
                if depth is not None:
                    valid = depth[np.isfinite(depth) & (depth>0)]
                    if valid.size:
                        lo, hi = float(valid.min()), float(valid.max())
                        self.low = lo if self.low is None else min(self.low, lo)
                        self.high = hi if self.high is None else max(self.high, hi)
        except BaseException:
            self.close()
            raise

    def _small_depth(self, frame):
        depth = self.pixels.depth(frame)
        if depth is not None:
            return cv.resize(depth,self.size,interpolation=cv.INTER_NEAREST)
        return None

    def read(self, i):
        if i not in self.cache:
            frame = self.frames[i]
            rgb = cv.cvtColor(self.pixels.color(frame),cv.COLOR_BGR2RGB)
            color = _qimage(rgb).scaled(*self.size,C.Qt.AspectRatioMode.IgnoreAspectRatio,
                                       C.Qt.TransformationMode.SmoothTransformation)
            depth = self._small_depth(frame)
            tile = None
            if depth is not None and self.low is not None:
                ok = np.isfinite(depth) & (depth>0)
                u8 = np.zeros(depth.shape,np.uint8)
                u8[ok] = np.clip((depth[ok]-self.low)*255/max(1e-6,self.high-self.low),0,255).astype(np.uint8)
                rgb = cv.cvtColor(cv.applyColorMap(u8,cv.COLORMAP_VIRIDIS),cv.COLOR_BGR2RGB)
                rgb[~ok] = (32,40,47)
                tile = _qimage(rgb)
            self.cache[i] = color, tile
            if len(self.cache)>2:
                self.cache.popitem(last=False)
        return self.cache[i]

    def close(self):
        self.pixels.close()
        self.cache.clear()


LIT = "#ebf2f7"
MUTED = "#a9bfcb"
CYAN = "#55dfc0"
GOLD = "#ffc76a"
PANEL = "#182935"
ALIGN = C.Qt.AlignmentFlag


def _film_font(app):
    options = ("Microsoft YaHei UI","Microsoft YaHei","Noto Sans CJK SC","PingFang SC",
               "SimHei","WenQuanYi Micro Hei",app.font().family())
    def pick(names):
        families = G.QFontDatabase.families()
        return next((name for name in names if name in families
                     and G.QFontMetrics(G.QFont(name)).inFontUcs4(ord("测"))),None)
    family = pick(options)
    if family is None and os.name == "nt":
        # Windows 的 offscreen Qt 平台可能不枚举系统字库；只读取本机已安装的字体。
        for name in ("msyh.ttc","simhei.ttf","simsun.ttc"):
            font = Path(os.environ.get("WINDIR",r"C:\Windows"))/"Fonts"/name
            if font.is_file():
                fid = G.QFontDatabase.addApplicationFont(str(font))
                family = pick(G.QFontDatabase.applicationFontFamilies(fid)) if fid >= 0 else None
                if family:
                    break
    if family is None:
        raise ValueError("实验影片需要中文字体，请安装微软雅黑或 Noto Sans CJK SC 后导出")
    return family


class ExperimentComposer:
    def __init__(self, log, replay, settings, cancelled):
        self.app = G.QGuiApplication.instance() or G.QGuiApplication([])
        self.family = _film_font(self.app)
        self.settings = settings
        self.signal = tuple(settings.experiment.signal)
        if self.signal not in replay.recorded_channels(settings.segment):
            raise ValueError("该复位段没有所选曲线的原始记录")
        self.times = replay.times(settings.segment)
        self.values = []
        for row in replay.recorded_samples(settings.segment, cancelled):
            self.values.append(signal_values(row, self.signal))
        self.index = None
        self.tiles = None
        if settings.experiment.observations:
            tracks, errors = camera_tracks(log,replay,cancelled,segment=settings.segment,
                                          recording_id=settings.experiment.recording_id)
            if not tracks:
                raise ValueError("；".join(errors) or "该复位段没有与日志绑定的相机观测")
            self.index = tracks[0]
            self.tiles = _ObservationTiles(self.index, cancelled)
            self.depth_range = self.tiles.low, self.tiles.high
            self.frame_times = tuple(f["time"] for f in self.index["frames"])
            self.event_times, self.events = event_groups(self.index)
        width = 766 if self.index else 1232
        self.stage = C.QRect(24, 99, width, 351)
        factor = min(1, settings.width/1280, 1024/width)
        self.viewport_size = (round(width*factor), round(self.stage.height()*factor))
        self.plot = C.QRect(85, 556, width-90, 100)
        self.background = G.QImage(settings.width, settings.height, G.QImage.Format.Format_RGB888)
        self.background.fill(G.QColor("#101c26"))
        p = self._painter(self.background)
        try:
            script = Path(replay.info.get("script") or "示教").name
            self._text(p, 24, 12, 200, 42, "实验记录", 30, LIT, True)
            self._text(p, 190, 14, 678, 40, f"{replay.info.get('project_name', '')}   /   {script}", 18)
            self._text(p, 24, 63, width, 30, "归档三维回放", 20, LIT, True)
            p.fillRect(C.QRect(24, 471, width, 224), G.QColor(PANEL))
            self._text(p, 42, 482, width-35, 32, channel_title(self.signal), 22, LIT, True)
            self._draw_chart(p)
            if self.index:
                p.fillRect(C.QRect(807, 63, 449, 632), G.QColor(PANEL))
                self._text(p, 825, 78, 418, 32, f"归档 RGB-D  /  {self.index.get('camera', '')}", 21, LIT, True)
                self._text(p, 825, 123, 270, 26, "彩色观测", 16)
                self._text(p, 1122, 123, 120, 26, "米制深度", 16)
        finally:
            p.end()

    def _painter(self, image):
        p = G.QPainter(image)
        p.scale(image.width()/1280, image.height()/720)
        p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        p.setRenderHint(G.QPainter.RenderHint.SmoothPixmapTransform)
        return p

    def _text(self, p, x, y, w, h, text, size=16, color=MUTED, bold=False, wrap=False):
        font = G.QFont(self.family)
        font.setBold(bold)
        font.setPixelSize(size)
        p.setFont(font)
        p.setPen(G.QColor(color))
        flags = int(ALIGN.AlignLeft | (ALIGN.AlignTop if wrap else ALIGN.AlignVCenter))
        if wrap:
            flags |= int(C.Qt.TextFlag.TextWordWrap)
        p.drawText(C.QRect(x,y,w,h), flags, text)

    def x(self, t):
        s = self.settings
        return self.plot.x()+self.plot.width()*(t-s.start)/max(s.end-s.start, 1e-12)

    def _draw_chart(self, p):
        s = self.settings
        bounds = range(max(0, bisect_left(self.times, s.start)-1),
                       min(len(self.times), bisect_right(self.times, s.end)+1))
        numbers = [v for i in bounds for v in self.values[i] if v is not None]
        if not numbers:
            raise ValueError("导出区间内没有可显示的曲线读数")
        lo, hi = min(numbers), max(numbers)
        margin = .08*max(1., hi-lo)
        lo -= margin
        hi += margin
        r = self.plot
        y = lambda v: r.bottom()-r.height()*(v-lo)/(hi-lo)
        for val in (lo, (hi+lo)/2, hi):
            p.setPen(G.QPen(G.QColor("#38515e"), 1))
            p.drawLine(C.QPointF(r.left(), y(val)), C.QPointF(r.right(), y(val)))
            self._text(p, 32, round(y(val))-13, 52, 25, f"{val:.1f}", 14)
        gap = 3*float(np.median(np.diff(self.times))) if len(self.times)>1 else float("inf")
        for line, color in enumerate((GOLD, CYAN)):
            p.save()
            p.setClipRect(r.adjusted(-1,-1,1,1))
            p.setPen(G.QPen(G.QColor(color), 2.2))
            last = None
            for i in bounds:
                t, value = self.times[i], self.values[i][line]
                if value is None:
                    last = None
                    continue
                point = C.QPointF(self.x(t), y(value))
                if last and t - last[0] <= gap + 1e-9:
                    prior = last[1]
                    if line == 0 and self.signal[0] == "joint":
                        corner = C.QPointF(point.x(), prior.y())
                        p.drawLine(prior, corner)
                        prior = corner
                    p.drawLine(prior, point)
                p.drawPoint(point)
                last = t, point
            p.restore()
        for fraction in (0., .5, 1.):
            t = s.start+(s.end-s.start)*fraction
            self._text(p, round(self.x(t))-35, 658, 72, 28, f"{t:.2f} s", 14)

    def compose(self, rgb, clock, cursor):
        image = self.background.copy()
        p = self._painter(image)
        try:
            p.drawImage(self.stage, _qimage(rgb))
            self._text(p, 937, 10, 318, 42, f"仿真时间    {clock:07.3f} s", 24, CYAN, True)
            index = cursor["sample_index"]
            stamp = self.times[index]
            animated = cursor["interpolated"] and abs(clock-stamp)>1e-8
            pose = "姿态插值" if animated else ("保持采样姿态" if clock-stamp>1e-8 else "采样姿态")
            self._text(p, 221, 64, 560, 28, f"{pose}   ·   最近运动采样 {stamp:.3f} s", 16)
            labels = {"joint":("目标","反馈"), "force":("法向力合计","切向幅值合计"),
                      "effort":("关节实际输出","执行器输出"), "power":("关节机械功率",)}[self.signal[0]]
            for k, (label, color) in enumerate(zip(labels, (GOLD,CYAN))):
                value = self.values[index][k]
                display = f"{value:.2f}" if value is not None else "缺测"
                self._text(p, 43+k*218, 515, 215, 27, f"●  {label}   {display}", 16, color, True)
            self._text(p, 490, 515, 290, 27, f"记录于 {stamp:.3f} s", 15)
            p.setPen(G.QPen(G.QColor("#f4f9fc"), 2))
            p.drawLine(C.QPointF(self.x(clock), self.plot.top()), C.QPointF(self.x(clock), self.plot.bottom()))
            if self.index:
                self._observation(p, clock)
        finally:
            p.end()
        pixels = np.frombuffer(image.bits(), np.uint8).reshape(image.height(), image.bytesPerLine())
        return cv.cvtColor(pixels[:, :image.width()*3].reshape(image.height(), image.width(), 3), cv.COLOR_RGB2BGR)

    def _observation(self, p, clock):
        i = latest(self.frame_times, clock)
        if i < 0:
            self._text(p, 825, 200, 409, 54, "等待首次相机观测", 23, LIT)
        else:
            f = self.index["frames"][i]
            age = max(0., clock-f["time"])
            color, depth = self.tiles.read(i)
            for img, box in ((color, C.QRect(825,154,286,216)), (depth, C.QRect(1122,154,118,89))):
                if img is None:
                    continue
                area = C.QRect(C.QPoint(), img.size().scaled(box.size(), C.Qt.AspectRatioMode.KeepAspectRatio))
                area.moveCenter(box.center())
                p.drawImage(area, img)
            lo, hi = self.depth_range
            depth_label = f"近 {lo:.2f} m\n远 {hi:.2f} m" if depth is not None else "无有效深度"
            self._text(p,1122,255,119,68,depth_label,15)
            center, error = measurement_text(f)
            self._text(p,825,377,412,34,"   ·   ".join(filter(None,(f["label"],error))),22,LIT,True)
            self._text(p,825,416,413,30,"   ·   ".join(filter(None,(f"采集 {f['time']:.2f} s",center))),16)
            self._text(p,825,447,410,28,f"保持上次观测   ·   已过 {age:.3f} s" if age>1e-8 else "当前时刻采集",16,GOLD)
        p.fillRect(C.QRect(825,495,412,1), G.QColor("#38515e"))
        ei = latest(self.event_times, clock)
        if ei >= 0:
            stamp = self.event_times[ei]
            self._text(p,825,508,408,28,f"脚本事件   /   {stamp:.2f} s",18,CYAN,True)
            lines = self.events[stamp]
            details = [line for line in lines if not line.startswith("RGB-D ")]
            self._text(p,825,550,408,141,"\n".join(details or lines),17,LIT,wrap=True)

    def close(self):
        if self.tiles is not None:
            self.tiles.close()
