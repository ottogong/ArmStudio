"""对照动画的源为两份已校验归档，横轴始终使用对齐后的秒数。"""
from bisect import bisect_left, bisect_right
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from types import SimpleNamespace

import cv2 as cv
import numpy as np
from PySide6 import QtCore as C, QtGui as G

from .experiment_movie import _film_font
from .motion_export import encode_frames, frame_count
from .motion_replay import MotionReplay
from .run_compare import _Series, load_run, options
from .workbench_compare_replay import locate


@dataclass(frozen=True)
class CompareAnimation:
    start: float
    end: float
    fps: int
    speed: float
    width: int
    height: int
    views: tuple
    smooth: bool
    segments: tuple
    analysis_segments: tuple
    anchors: tuple
    overlap: tuple
    stamps: tuple
    hashes: tuple
    signal: str
    field: str
    alignment: str

    def frames(self):
        if (self.width,self.height) not in ((960,540),(1280,720)):
            raise ValueError("对照片支持 960 × 540 或 1280 × 720。")
        if self.start < self.overlap[0]-1e-9 or self.end > self.overlap[1]+1e-9 or self.end <= self.start:
            raise ValueError("片段须位于共同区间内，且结束时间应晚于起始时间。")
        return frame_count(self.start,self.end,self.fps,self.speed)


def collect_side(series, times, gap, relative, anchor, smooth, field):
    t = relative + anchor
    pose = locate(times,t,gap,smooth)
    row = series.at(round(relative,12))
    value = row[field]
    reading=("显式缺测" if row["observed"] else "缺采") if value is None else ("采样" if row["observed"] else "插值")
    return dict(time=t, pose=pose, value=value, reading=reading)


class CompareFilm:
    """渲染每帧的双视口布局；不持有或推进现场 Session。"""
    def __init__(self, paths, settings, cancelled, resources):
        self.settings = s = settings
        s.frames()
        self.paths = tuple(Path(p) for p in paths)
        check = SimpleNamespace(is_set=cancelled)
        runs = [load_run(p,check) for p in self.paths]
        for i,run in enumerate(runs):
            if not run.manifest or run.file_stamp!=s.stamps[i] or run.model_sha256!=s.hashes[i]:
                raise ValueError("源日志或模型已改变，请重新生成运行对照。")
        choices = options(runs[0],s.analysis_segments[0],runs[1],s.analysis_segments[1],check)
        if s.signal not in choices["signals"]:
            raise ValueError("所选信号在两份归档中不兼容。")
        if s.field not in ("feedback","target","error") or (s.field!="feedback" and not s.signal.startswith("joint:")):
            raise ValueError("此信号没有所选读数。")
        self.title = choices["signals"][s.signal]
        if s.signal.startswith("contact:"):
            self.title=self.title.replace("↔","与")
        self.field_label = {"feedback":"反馈" if s.signal.startswith("joint:") else "观测",
                            "target":"目标","error":"跟踪误差"}[s.field]
        self.pair, self.series, self.times, self.gaps = [],[],[],[]
        bounds=None
        for i,run in enumerate(runs):
            replay=MotionReplay(run.path,cancelled=cancelled)
            resources.callback(replay.close)
            self.pair.append(replay)
            if replay.info.get("sha256")!=s.hashes[i]:
                raise ValueError("三维归档与已选择的运行不一致。")
            series = _Series(run.segments[s.analysis_segments[i]],s.signal,s.anchors[i],check)
            if not run.unchanged():
                raise ValueError("正在读取的运行文件发生了变化。")
            self.series.append(series)
            times=replay.times(s.segments[i])
            self.times.append(times)
            self.gaps.append(3*median(b-a for a,b in zip(times,times[1:])) if len(times)>1 else 0.)
            lo=max(0,bisect_left(series.times,s.start)-1)
            hi=bisect_right(series.times,s.end)+1
            for j in range(lo,min(hi,len(series.values))):
                if j % 4096 == 0 and cancelled():
                    raise InterruptedError("已取消对照影片")
                target,feedback=series.values[j]
                if s.field=="error":
                    value=target-feedback if target is not None and feedback is not None else None
                else:
                    value=feedback if s.field=="feedback" else target
                if value is not None:
                    bounds=(value,value) if bounds is None else (min(value,bounds[0]),max(value,bounds[1]))
        self.unit=self.series[0].unit or "未标单位"
        scripts=[p.info.get("script") for p in self.pair]
        self.subject=Path(scripts[0]).name if scripts[0] and scripts[0]==scripts[1] else self.title
        self.low,self.high = bounds or (0.,1.)
        if self.low==self.high:
            offset=max(abs(self.low)*.05,.01)
            self.low-=offset
            self.high+=offset
        self.app=G.QGuiApplication.instance() or G.QGuiApplication([])
        self.family=_film_font(self.app)

    def side(self,i,t):
        s=self.settings
        return collect_side(self.series[i],self.times[i],self.gaps[i],t,s.anchors[i],s.smooth,s.field)

    def image_rect(self,i):
        k=self.settings.width/1280
        return C.QRect(round((24+628*i)*k),round(149*k),round(604*k),round(326*k))

    def frame(self,t):
        s=self.settings
        img=G.QImage(s.width,s.height,G.QImage.Format.Format_RGB888)
        img.fill(G.QColor("#10212c"))
        painter=G.QPainter(img)
        k=s.width/1280
        painter.scale(k,k)
        painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        def text(x,y,w,h,msg,size=20,color="#e8f2f7",bold=False):
            font=G.QFont(self.family)
            font.setPixelSize(size)
            font.setBold(bold)
            painter.setFont(font)
            painter.setPen(G.QColor(color))
            short=painter.fontMetrics().elidedText(msg,C.Qt.TextElideMode.ElideRight,w)
            painter.drawText(C.QRect(x,y,w,h),C.Qt.AlignmentFlag.AlignLeft|C.Qt.AlignmentFlag.AlignVCenter,short)
        colors=("#70dfc6","#ffd28c")
        stamp=f"对齐时间   {t:+.3f} s"
        rows=[self.side(i,t) for i in range(2)]
        try:
            text(24,10,860,42,"两次运行对照     "+self.subject,30,bold=True)
            text(910,10,345,42,stamp,25)
            text(25,56,1210,31,f"{s.alignment}    ·    基准 A {s.anchors[0]:.3f} s  /  B {s.anchors[1]:.3f} s    ·    {s.speed:g}×",20,"#a8bfcd")
            for i,row in enumerate(rows):
                x=24+628*i
                painter.fillRect(C.QRect(x,99,604,438),G.QColor("#203440"))
                text(x+14,102,36,43,"AB"[i],26,colors[i],True)
                text(x+54,102,549,43,self.paths[i].name,21)
                if row["pose"] is not None:
                    pose,inter=row["pose"]
                    self.pair[i].seek(s.segments[i],pose,inter)
                    v=s.views[i]
                    rect=self.image_rect(i)
                    rgb=self.pair[i].render(rect.width(),rect.height(),v.azimuth,v.elevation,v.distance,v.center,
                                            collision=v.collision,axes=v.axes,trail=v.trail)
                    q=G.QImage(rgb.data,rect.width(),rect.height(),rgb.strides[0],G.QImage.Format.Format_RGB888)
                    painter.save()
                    painter.resetTransform()
                    painter.drawImage(rect,q)
                    painter.restore()
                    note="姿态插值" if inter else ("采样姿态" if abs(pose-row["time"])<1e-9 else f"保持 {pose:.3f} s 姿态")
                else:
                    note="缺少姿态"
                    text(x+190,271,320,50,"此时刻处于采样缺口",22)
                text(x+14,481,580,48,f"仿真时间  {row['time']:.3f} s     ·     {note}",19,"#cbdae2")
            text(24,550,535,38,f"{self.field_label}    {self.title}   ({self.unit})",23,bold=True)
            values=[r["value"] for r in rows]
            labels=["—" if v is None else f"{v:.3f}" for v in values]
            delta="—" if None in values else f"{values[1]-values[0]:+.3f} {self.unit}"
            text(829,548,423,40,"B − A    "+delta,27,"#e3f0ff",True)
            for i,(row,label) in enumerate(zip(rows,labels)):
                y=605+i*47
                text(24,y-9,350,38,f"{'AB'[i]}    {label} {self.unit}    ·    {row['reading']}",21,colors[i],True)
                painter.setPen(G.QPen(G.QColor("#36505d"),3))
                painter.drawLine(379,y+12,1232,y+12)
                if row["value"] is not None:
                    x=379+853*np.clip((row["value"]-self.low)/(self.high-self.low),0,1)
                    painter.setPen(G.QPen(G.QColor(colors[i]),3))
                    painter.drawLine(C.QPointF(379,y+12),C.QPointF(x,y+12))
                    painter.setBrush(G.QColor(colors[i]))
                    painter.drawEllipse(C.QPointF(x,y+12),5,5)
            text(379,678,310,31,f"{self.low:.3g} {self.unit}",16,"#adc4d0")
            text(1075,678,180,31,f"上限   {self.high:.3g} {self.unit}",16,"#adc4d0")
        finally:
            painter.end()
        raw=np.frombuffer(img.bits(),np.uint8).reshape(s.height,img.bytesPerLine())[:,:s.width*3]
        return cv.cvtColor(raw.reshape(s.height,s.width,3),cv.COLOR_RGB2BGR)


def render_comparison(paths, staged_path, settings, cancelled, progress):
    with ExitStack() as resources:
        movie=CompareFilm(paths,settings,cancelled,resources)
        return encode_frames(staged_path,settings,cancelled,progress,movie.frame)
