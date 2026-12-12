"""从真实双沙盒联调导出 MP4；仅指定输出目录时生成随包示例的慢放影片。"""
import argparse
import ast
from bisect import bisect_right
from functools import lru_cache
from hashlib import file_digest
import json
from math import ceil, degrees, isclose, isfinite
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

import cv2 as cv
import mujoco as mj
import numpy as np
from PySide6 import QtCore as C, QtGui as G

from studio.paired_gamepad import read_pairs
from studio.gamepad_exchange import MAX_AGE_NS
from studio.experiment_movie import _film_font
from studio.project import Project
from studio.simulation import Engine


SIZE, FPS = (1440, 810), 60
VIEW = (668, 304)
BLUE, AMBER = "#60cce1", "#ffbd6d"
TEXT, MUTED = "#edf4f5", "#a6b9c1"
BG, PANEL = "#102029", "#1b303a"
BASENAME = "双沙盒同帧回放"


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def source_angles(row, side):
    return [row[f"{side}_{joint}_feedback_deg"] for joint in ("J1","J2")]


class Cancellation:
    def __init__(self, path=None):
        self.path = path

    def is_set(self):
        return self.path is not None and self.path.exists()

    def check(self):
        if self.is_set():
            raise InterruptedError("已取消导出")


def verified_rows(path, session=None, cancel=None):
    cancel = cancel or Cancellation()
    csv_path = path/"paired.csv" if path.is_dir() else path
    sessions = read_pairs(csv_path, cancel)
    if session is None and len(sessions) == 1:
        session = next(iter(sessions))
    if session not in sessions:
        raise ValueError("请选择一个实际源会话 (--session)：" + "、".join(sessions))
    rows = sessions[session]
    lookup = {(r["frame"],r["source_ns"]):i for i,r in enumerate(rows)}
    sources, headers, max_error = {}, {}, 0.
    for side in ("2d","3d"):
        seen = set()
        log = csv_path.with_name(f"{side}.jsonl")
        if not log.exists():
            headers[side] = None
            continue
        with log.open(encoding="utf-8-sig") as stream:
            header = json.loads(stream.readline())
            unit = header["unit"]
            if (header.get("event") != "opened" or header.get("schema") != "armstudio.pad-feedback/v1"
                    or header.get("receiver") != {"2d":"block_sandbox","3d":"ArmStudio"}[side]
                    or unit not in ("rad","deg") or not isinstance(header.get("mapping"),dict)):
                raise ValueError(f"{log.name} 接收端、角度单位或映射头无效")
            for axis, binding in header["mapping"].items():
                if (not isinstance(binding.get("joint"),str) or type(binding.get("inverse")) is not bool
                        or not isfinite(binding["rate"]) or binding["rate"] < 0):
                    raise ValueError(f"{log.name} 的 {axis} 映射无效")
            headers[side] = header
            event = None
            for n, line in enumerate(stream):
                if n % 256 == 0:
                    cancel.check()
                raw = json.loads(line)
                event = raw.get("event")
                src = raw.get("source")
                if event != "sample" or not src or src["session"] != session:
                    continue
                key = (src["seq"],src["mono_ns"])
                idx = lookup.get(key)
                if idx is None:
                    continue
                if idx in sources and sources[idx]!=src:
                    raise ValueError(f"{log.name} 第 {key[0]} 帧同源标识的原始快照不一致")
                if idx in seen:
                    continue
                sources[idx]=src
                axes=src["axes"]
                if not isinstance(axes,dict) or any(type(v) not in (float,int) or not -1<=v<=1 for v in axes.values()):
                    raise ValueError(f"{log.name} 第 {key[0]} 帧的源轴值无效")
                row = rows[idx]
                row["source_axes"]=axes
                if (src.get("schema") != "armstudio.gamepad/v1" or src.get("enable") is not row["enable"]
                        or raw["phase"] != row[side+"_phase"]
                        or any(src["axes"].get(axis,0.) != row[axis] for axis in ("LX","LY"))
                        or not isclose(raw["sim_s"],row[side+"_sim_s"],rel_tol=0,abs_tol=1e-9)
                        or not isclose((raw["mono_ns"]-key[1])/1e6,row[side+"_observed_age_ms"],rel_tol=0,abs_tol=1e-8)):
                    raise ValueError(f"{log.name} 的源输入或反馈时刻与 CSV 第 {key[0]} 帧不符")
                for joint in ("J1","J2"):
                    target, value = raw["joints"][joint]
                    for metric, q in (("target",target),("feedback",value)):
                        angle = degrees(q) if unit == "rad" else q
                        error = abs(row[f"{side}_{joint}_{metric}_deg"]-angle)
                        if not isfinite(error) or error > 1e-9:
                            raise ValueError(f"{log.name} 第 {key[0]} 帧的 {joint} {metric} 与 CSV 不符")
                        max_error = max(max_error,error)
                seen.add(idx)
            if event != "closed":
                raise ValueError(f"{log.name} 尚未正常收尾，待双方停止后导出")
            if len(seen) != len(rows):
                raise ValueError(f"{log.name} 只有 {len(seen)}/{len(rows)} 个 CSV 源帧")
    return csv_path, session, rows, headers, max_error if any(headers.values()) else None


def verification_note(headers):
    verified = [side for side,header in headers.items() if header is not None]
    if len(verified)==2:
        return "两端原始日志已核验"
    if not verified:
        return "仅 CSV；原始日志与设备映射未核验"
    return ("仅二维" if verified==["2d"] else "仅三维")+"原始日志与设备映射已核验"


def mapping_label(header):
    if header is None:
        return "设备映射未核验"
    return "  ".join(f"{axis}→{entry['joint']}{'反向' if entry['inverse'] else '正向'}"
                     for axis,entry in header["mapping"].items()) or "未绑定"


def qimage(rgb):
    a=np.ascontiguousarray(rgb)
    return G.QImage(a.data,a.shape[1],a.shape[0],a.strides[0],G.QImage.Format.Format_RGB888).copy()


class Views:
    def __init__(self, root, rows):
        addon=root/"sandbox-addon"
        sys.path[:0]=[str(addon/"sandbox"),str(addon/"deps/Lib/site-packages")]
        os.environ["PYGAME_HIDE_SUPPORT_PROMPT"]="1"
        import pygame
        import world
        self.pg, self.geometry=pygame, world
        pygame.font.init()
        self.font=pygame.font.SysFont("Consolas",16)
        self.surface=pygame.Surface(VIEW)
        # main.py 打开 SDL 事件循环。只加载其中原版 draw_arm，再为本画幅提供毫米投影。
        main=addon/"sandbox/main.py"
        draw=next(n for n in ast.parse(main.read_text(encoding="utf8")).body
                  if isinstance(n,ast.FunctionDef) and n.name=="draw_arm")
        ns=dict(pygame=pygame,gripper_axis=world.gripper_axis,world_to_screen=self.xy)
        exec(compile(ast.Module([draw],[]),str(main),"exec"),ns)
        self.draw=ns["draw_arm"]
        project=Project.open(root/"examples/V1_B125")
        project.data["scene"]=[obj for obj in project.data["scene"] if obj["kind"]=="table"]
        self.engine=Engine(project)
        self.addresses=[int(self.engine.model.joint(n).qposadr[0]) for n in ("J1","J2")]
        # Fix both cameras for the entire movie. Include each 2-D endpoint and
        # a representative subset of the independent display model's world bounds.
        points = np.array([self.geometry.arm_points(*source_angles(r,"2d")) for r in rows]).reshape(-1,2)
        lower, upper = points.min(axis=0), points.max(axis=0)
        self.scale = min((VIEW[0]-72)/max(upper[0]-lower[0],80), (VIEW[1]-84)/max(upper[1]-lower[1],75))
        center=(lower+upper)*.5
        self.origin=(VIEW[0]*.5-self.scale*center[0], (VIEW[1]-20)*.5+self.scale*center[1])
        bounds=[]
        for i in np.unique(np.linspace(0,len(rows)-1,min(len(rows),128),dtype=int)):
            self.engine.data.qpos[self.addresses]=np.radians(source_angles(rows[i],"3d"))
            mj.mj_forward(self.engine.model,self.engine.data)
            center,extent=map(np.asarray,self.engine.framing())
            bounds.extend((center-extent*.5,center+extent*.5))
        lower, upper=np.min(bounds,axis=0),np.max(bounds,axis=0)
        self.lookat=(lower+upper)*.5
        self.distance=max(.28,np.linalg.norm(upper-lower)*1.27)
        self.pose_images = lru_cache(maxsize=3)(self.render_pose)

    def xy(self,x,y):
        return round(self.origin[0]+self.scale*x), round(self.origin[1]-self.scale*y)

    def get(self, row):
        return self.pose_images(tuple(source_angles(row,"2d")),tuple(source_angles(row,"3d")))

    def render_pose(self,a,b):
        s=self.surface
        s.fill("#142b35")
        for value in range(-450,451,25):
            x,y=self.xy(value,value)
            color="#25404a" if value%50==0 else "#1a343f"
            self.pg.draw.line(s,color,(x,0),(x,VIEW[1]))
            self.pg.draw.line(s,color,(0,y),(VIEW[0],y))
        self.draw(s,self.font,self.geometry.arm_points(*a))
        end=28+round(50*self.scale)
        self.pg.draw.line(s,"#91a6ae",(28,13),(end,13),2)
        for x in (28,end):
            self.pg.draw.line(s,"#91a6ae",(x,9),(x,17))
        s.blit(self.font.render("50 mm",True,"#b7cbd2"),((28+end)//2-22,17))
        left=qimage(self.pg.surfarray.array3d(s).transpose(1,0,2))
        e=self.engine
        e.data.qpos[self.addresses]=np.radians(b)
        mj.mj_forward(e.model,e.data)
        right=qimage(e.render(*VIEW, -90,-42,self.distance,self.lookat,axes=False,trail=False))
        return left,right


def text(p,x,y,s,size=18,color=TEXT,bold=False,mono=False):
    font=G.QFont("Consolas") if mono else G.QGuiApplication.font()
    font.setPixelSize(size)
    font.setBold(bold)
    p.setFont(font)
    p.setPen(G.QColor(color))
    p.drawText(C.QPointF(x,y),s)


def stroke(p, x0,y0,x1,y1, color,width=1):
    p.setPen(G.QPen(G.QColor(color),width))
    p.drawLine(C.QLineF(x0,y0,x1,y1))


class Film:
    def __init__(self, rows, views, headers, demo, fps, speed):
        self.rows,self.views,self.headers=rows,views,headers
        self.fps,self.speed,self.demo=fps,speed,demo
        self.times=[r["t"] for r in rows]
        self.time_breaks=[False]+[b["source_ns"]-a["source_ns"]>MAX_AGE_NS for a,b in zip(rows,rows[1:])]
        self.start=next((r["t"] for r in rows if r["enable"]),None)
        self.end=self.times[-1]
        self.slow_start=(self.start or 0.)/.75
        self.freeze=self.slow_start+(self.end-(self.start or 0.))/.125
        self.frames=ceil((self.freeze+2.)*fps) if demo else max(1,ceil(self.end/speed*fps)+1)
        self.previous=None
        self.low=max(0.,(self.start or 0.)-.045) if demo else 0.
        self.chart_start=338
        points=[r for r in rows if r["t"]>=self.low]
        values=[r[side+"_J1_feedback_deg"] for r in points for side in ("2d","3d")]
        ymin,ymax=min(values),max(values)
        pad=max(1.,(ymax-ymin)*.12)
        self.ymin,self.ymax=ymin-pad,ymax+pad
        self.traces=[]
        for muted in (True,False):
            image=G.QImage(*SIZE,G.QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(C.Qt.transparent)
            painter=G.QPainter(image)
            for side,color in (("2d",BLUE),("3d",AMBER)):
                for a,b in zip(points,points[1:]):
                    if b["break_before"] or b["source_ns"]-a["source_ns"]>MAX_AGE_NS:
                        continue
                    x0,x1=self.x(a["t"]),self.x(b["t"])
                    y0,y1=self.y(a[side+"_J1_feedback_deg"]),self.y(b[side+"_J1_feedback_deg"])
                    ink="#52616b" if muted else color
                    stroke(painter,x0,y0,x1,y0,ink,2)
                    stroke(painter,x1,y0,x1,y1,ink,2)
            painter.end()
            self.traces.append(image)

    def x(self,t):
        return self.chart_start+1000*(t-self.low)/max(self.end-self.low,1e-9)

    def y(self,a):
        return 733-117*(a-self.ymin)/(self.ymax-self.ymin)

    def frame(self,i):
        play=i/self.fps
        if not self.demo:
            stamp,mode=min(self.end,play*self.speed),f"{self.speed:g}× 回放"
        elif play<self.slow_start:
            stamp,mode=play*.75,"0.75× 回放"
        elif play<self.freeze:
            stamp,mode=(self.start or 0.)+(play-self.slow_start)*.125,"0.125× 慢放"
        else:
            stamp,mode=self.end,"末帧停格"
        idx=max(0,bisect_right(self.times,stamp)-1)
        held=False
        if idx+1<len(self.rows) and stamp>self.times[idx]+1e-9:
            if self.time_breaks[idx+1]:
                mode,held="观测间隔 · 保持上次观测",True
            elif self.rows[idx+1]["break_before"]:
                mode,held="缺帧 · 保持上次观测",True
        key=(idx,mode)
        if self.previous and self.previous[0]==key:
            return idx,self.previous[1]
        row=self.rows[idx]
        img=G.QImage(*SIZE,G.QImage.Format.Format_RGB888)
        img.fill(G.QColor(BG))
        p=G.QPainter(img)
        p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        p.setRenderHint(G.QPainter.RenderHint.TextAntialiasing)
        text(p,36,52,"双沙盒同帧回放",36,bold=True)
        text(p,37,83,"按实录关节反馈重建姿态  ·  三维采用标准 B125 外形",21,MUTED)
        text(p,970,51,f"#{row['frame']:03d}",26 if row["frame"]>999999 else 34,bold=True,mono=True)
        text(p,1165,51,f"{row['t']:.3f} s",36,bold=True,mono=True)
        text(p,972,81,"共同源帧",16,MUTED)
        text(p,1167,81,"自首个共同帧起",16,MUTED)
        ports=self.views.get(row)
        for k,(side,label,accent) in enumerate((("2d","二维运动学沙盒",BLUE),("3d","V1 B125 三维模型",AMBER))):
            x=36+k*692
            p.fillRect(x,110,668,462,G.QColor(PANEL))
            p.fillRect(x,110,4,48,G.QColor(accent))
            text(p,x+17,143,label,23,bold=True)
            phase={"active":"已接管","ready":"已就绪"}.get(row[side+"_phase"],row[side+"_phase"])
            text(p,x+517,142,("上次观测 · " if held else "")+phase,16,accent)
            p.drawImage(x,159,ports[k])
            angles=source_angles(row,side)
            header=self.headers[side]
            label=("接收映射  "+mapping_label(header)+"   ·   原始 "+header["unit"]
                   if header else "CSV 角度 °   ·   设备映射未核验")
            text(p,x+17,485,label,16,MUTED)
            for j,v in enumerate(angles):
                edge=x+20+311*j
                text(p,edge,509,f"J{j+1} 关节反馈",17,MUTED)
                text(p,edge,549,f"{v:+.2f}°",41,accent,True,True)
        pulse=AMBER if row["enable"] else MUTED
        text(p,36,615,"共同源帧 · J1 反馈",25,bold=True)
        text(p,37,651,"二维",17,BLUE,True)
        text(p,98,651,"三维",17,AMBER,True)
        text(p,37,678,"上次源使能" if held else "源使能",17,MUTED)
        text(p,135 if held else 107,678,"按下" if row["enable"] else "松开",21,pulse,True)
        bound=dict.fromkeys(axis for h in self.headers.values() if h for axis in h["mapping"])
        raw=row.get("source_axes",{})
        values=[f"{axis} {raw[axis]:+.2f}" if axis in raw else f"{axis} —" for axis in bound]
        if not values:
            values=[f"CSV LX {row['LX']:+.2f}",f"LY {row['LY']:+.2f}"]
        for first in range(0,len(values),2):
            text(p,37,701+9*first,"   ".join(values[first:first+2]),15,TEXT,False,True)
        self.chart(p,idx)
        stroke(p,36,753,1396,753,"#34515d")
        text(p,36,789,mode,21,TEXT,True)
        text(p,288,788,"按源时间保持上一共同帧  ·  仅呈现 J1、J2",17,MUTED)
        text(p,956,788,verification_note(self.headers),17,MUTED)
        p.end()
        a=np.frombuffer(img.constBits(),np.uint8).reshape(SIZE[1],img.bytesPerLine())[:,:SIZE[0]*3]
        bgr=cv.cvtColor(a.reshape(SIZE[1],SIZE[0],3),cv.COLOR_RGB2BGR)
        self.previous=(key,bgr)
        return idx,bgr

    def chart(self,p,idx):
        x,y=self.x,self.y
        for v in (self.ymax,(self.ymin+self.ymax)*.5,self.ymin):
            stroke(p,338,y(v),1338,y(v),"#34515d")
            text(p,264,y(v)+5,f"{v:+.1f}°",14,MUTED,False,True)
        p.drawImage(0,0,self.traces[0])
        t=self.times[idx]
        if t>=self.low:
            p.save()
            p.setClipRect(C.QRectF(338,610,x(t)-337,127))
            p.drawImage(0,0,self.traces[1])
            p.restore()
            stroke(p,x(t),599,x(t),737,"#d1d9dd")
            for side,color in (("2d",BLUE),("3d",AMBER)):
                p.setPen(C.Qt.PenStyle.NoPen)
                p.setBrush(G.QColor(color))
                p.drawEllipse(C.QPointF(x(t),y(self.rows[idx][f"{side}_J1_feedback_deg"])),4,4)
        text(p,338,602,f"{self.low:.3f} s",15,MUTED,False,True)
        text(p,1276,602,f"{self.end:.3f} s",15,MUTED,False,True)


def publish(source, target):
    if os.name == "nt":
        # Windows rename is atomic and refuses an existing target.
        os.rename(source,target)
    else:
        os.link(source,target)
        source.unlink()


def decode(movie, film, cancel, progress):
    cap=cv.VideoCapture(str(movie))
    try:
        count=round(cap.get(cv.CAP_PROP_FRAME_COUNT))
        if count!=film.frames or abs(cap.get(cv.CAP_PROP_FPS)-film.fps)>.01:
            raise ValueError("MP4 的帧数或帧率与导出时间轴不同")
        first=None
        for i in range(count):
            cancel.check()
            ok,frame=cap.read()
            if not ok or frame.shape[:2]!=tuple(reversed(SIZE)):
                raise ValueError(f"MP4 第 {i+1} 帧无法解码")
            if first is None:
                first=frame
            if i%film.fps==0:
                progress(count+i,2*count)
        if cap.grab():
            raise ValueError("MP4 含未登记的额外视频帧")
        delta=cv.absdiff(first,frame).mean(axis=2)
        changed=[int((delta[159:463,x:x+668]>12).sum()) for x in (36,728)]
        return frame, changed
    finally:
        cap.release()


def transcode(movie, ffmpeg, cancel):
    target=movie.with_name("h264.mp4")
    with subprocess.Popen([ffmpeg,"-v","error","-y","-i",str(movie),"-an","-c:v","libx264","-crf","16",
                           "-preset","fast","-pix_fmt","yuv420p","-movflags","+faststart",str(target)]) as proc:
        while proc.poll() is None:
            if cancel.is_set():
                proc.terminate()
                proc.wait()
                cancel.check()
            try:
                proc.wait(timeout=.2)
            except subprocess.TimeoutExpired:
                pass
        if proc.returncode:
            raise ValueError(f"ffmpeg 编码失败 ({proc.returncode})")
    target.replace(movie)


def export(root, record, output, *, session=None, speed=1., fps=30, ffmpeg=None,
           report=None, demo=False, cancel=None, progress=lambda done,total: None):
    cancel=cancel or Cancellation()
    cancel.check()
    if not isfinite(speed) or not .125<=speed<=16 or not 5<=fps<=60:
        raise ValueError("速度范围为 0.125–16 倍，帧率范围为 5–60 fps")
    output=output.resolve()
    if output.suffix.lower()!=".mp4":
        raise ValueError("请选择扩展名为 .mp4 的目标文件")
    poster=output.with_suffix(".png") if demo else None
    targets=[p for p in (output,poster,report) if p is not None]
    if len(set(p.resolve() for p in targets))!=len(targets):
        raise ValueError("影片、截帧和报告须使用不同的路径")
    for p in targets:
        if p.exists():
            raise FileExistsError(f"文件已存在，请选新文件名：{p}")
        p.parent.mkdir(exist_ok=True,parents=True)
    csv_path,session,rows,headers,error=verified_rows(record,session,cancel)
    views=Views(root,rows)
    try:
        film=Film(rows,views,headers,demo,fps,speed)
        with TemporaryDirectory(prefix=".paired-movie-",dir=output.parent) as tmp:
            tmp=Path(tmp)
            movie=tmp/"encoded.mp4"
            writer=cv.VideoWriter(str(movie),cv.VideoWriter_fourcc(*"mp4v"),fps,SIZE)
            if not writer.isOpened():
                raise RuntimeError("OpenCV 无法创建 MP4V 视频")
            shown=set()
            try:
                for i in range(film.frames):
                    cancel.check()
                    idx,bgr=film.frame(i)
                    writer.write(bgr)
                    shown.add(idx)
                    if i%fps==0:
                        progress(i,2*film.frames)
            finally:
                writer.release()
            if 0 not in shown or len(rows)-1 not in shown:
                raise ValueError("所选会话的首末源帧未进入影片")
            if demo and len(shown)!=len(rows):
                raise ValueError("示例慢放时间轴未能容纳全部源帧")
            if ffmpeg:
                transcode(movie,ffmpeg,cancel)
            frame,changed=decode(movie,film,cancel,progress)
            def at(row):
                return dict(frame=row["frame"],source_s=row["t"],source_ns=row["source_ns"],enable=row["enable"],
                            two_dim_deg=source_angles(row,"2d"),three_dim_deg=source_angles(row,"3d"))
            inputs=[csv_path]+[csv_path.with_name(side+".jsonl") for side,h in headers.items() if h is not None]
            manifest=json.loads((root/"portable-manifest.json").read_bytes())
            data=dict(description="按实录关节反馈重建姿态",git=manifest["application_git_commit"],session=session,
                      files_sha256={p.name:digest(p) for p in inputs},common_frames=len(rows),shown_frames=len(shown),
                      sampled_out=len(rows)-len(shown),source_gaps=sum(r["break_before"] for r in rows),
                      source_time_gaps=sum(film.time_breaks),source_time_gap_threshold_ms=MAX_AGE_NS/1e6,
                      missing_sequence_numbers=rows[-1]["frame"]-rows[0]["frame"]+1-len(rows),
                      enabled=sum(r["enable"] for r in rows),first=at(rows[0]),last=at(rows[-1]),
                      first_enable_source_s=film.start,receivers=headers,raw_vs_csv_max_error_deg=error,
                      verification=verification_note(headers),display_unit="deg",
                      playback=("使能前 0.75 倍，使能后 0.125 倍，末帧停格 2 秒。"
                                if demo else f"从首个共同源帧到末个共同源帧，以 {speed:g} 倍按源时标采样，保留首末帧。"),
                      missing="按上一次真实观测保持姿态；相邻源帧号有间断时断开曲线。",
                      two_dim="随包 world.arm_points 和 main.draw_arm，仅显示 J1、J2 与 L 座。",
                      three_dim="标准随包 V1_B125 外观。用记录反馈重建关节姿态；场景物体位置未随手柄记录保存。",
                      codec="H.264" if ffmpeg else "mp4v",size=list(SIZE),fps=fps,decoded_frames=film.frames,
                      duration_s=film.frames/fps,sequential_decode_verified=True,changed_view_pixels=changed,
                      mp4_sha256=digest(movie))
            cancel.check()
            if poster:
                ok,png=cv.imencode(".png",frame)
                if not ok:
                    raise OSError("无法编码解码末帧的 PNG")
                (tmp/"last.png").write_bytes(png.tobytes())
            # The primary result is the completed movie. Secondary destinations can become
            # occupied independently while encoding; never replace or remove another writer's file.
            try:
                publish(movie,output)
            except FileExistsError as exc:
                raise FileExistsError(f"导出期间目标 MP4 已被占用，保留现有文件：{output}") from exc
            delivery=dict(status="complete",movie=str(output),warnings=[])
            data["delivery"]=delivery
            if poster:
                try:
                    publish(tmp/"last.png",poster)
                except OSError as exc:
                    delivery["status"]="movie_saved_with_warnings"
                    delivery["warnings"].append(f"末帧图未写入 {poster} ({exc})")
                else:
                    delivery["poster"]=str(poster)
            if report:
                try:
                    with TemporaryDirectory(prefix=".paired-report-",dir=report.parent) as report_tmp:
                        info=Path(report_tmp)/"info.json"
                        info.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
                        publish(info,report)
                except OSError as exc:
                    delivery["status"]="movie_saved_with_warnings"
                    delivery["warnings"].append(f"核验报告未写入 {report} ({exc})")
            progress(2*film.frames,2*film.frames)
            return data
    finally:
        views.engine.close()


def render(root,out,ffmpeg):
    return export(root,root/"assets/comparison/dual-pad",out/(BASENAME+".mp4"),ffmpeg=ffmpeg,
                  fps=FPS,report=out/(BASENAME+".json"),demo=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out",nargs="?",type=Path,help="随包已录样片的输出目录")
    parser.add_argument("--record",type=Path,help="同源联调的 paired.csv 或其记录目录")
    parser.add_argument("--output",type=Path,help="新的 MP4 路径")
    parser.add_argument("--session",help="多源会话记录须选一个会话 ID")
    parser.add_argument("--fps",type=int,default=30,help="用户模式帧率（默认 30）")
    parser.add_argument("--speed",type=float,default=1.,help="用户模式播放速度（默认 1 倍）")
    parser.add_argument("--report",type=Path,help="另存新 JSON 核验报告")
    parser.add_argument("--cancel-file",type=Path,help="创建此文件以取消本次导出")
    parser.add_argument("--ffmpeg",help="可选外部 ffmpeg，用于 H.264；用户模式默认用包内 MP4V")
    args=parser.parse_args()
    root=Path(sys.executable).resolve().parents[1]
    if not (root/"portable-manifest.json").is_file() or not (root/"sandbox-addon/sandbox/main.py").is_file():
        parser.error("请用包含二维附包的正式便携版 runtime/python.exe 运行")
    if not ((args.record and args.output and not args.out) or (args.out and not args.record and not args.output)):
        parser.error("用户记录请给 --record 和 --output；随包样例只需输出目录")
    os.environ["QT_QPA_PLATFORM"]="offscreen"
    app=G.QGuiApplication([])
    app.setFont(G.QFont(_film_font(app)))
    try:
        if args.out:
            data=render(root,args.out.resolve(),args.ffmpeg or shutil.which("ffmpeg"))
        else:
            data=export(root,args.record,args.output,session=args.session,speed=args.speed,fps=args.fps,
                        ffmpeg=args.ffmpeg,report=args.report,cancel=Cancellation(args.cancel_file),
                        progress=lambda n,m: print(f"PROGRESS {n} {m}",flush=True))
    except InterruptedError:
        print("已取消导出",file=sys.stderr)
        return 2
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,cv.error) as exc:
        print(f"导出失败：{exc}",file=sys.stderr)
        return 1
    if data["delivery"]["warnings"]:
        print("影片已保存到 "+data["delivery"]["movie"]+"。"+"。".join(data["delivery"]["warnings"]),file=sys.stderr)
    print(json.dumps(data,ensure_ascii=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
