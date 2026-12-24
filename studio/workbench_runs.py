"""Analyze sampled joint tracking, contacts and encoder observations from ArmStudio JSONL."""
from dataclasses import dataclass, field
from bisect import bisect_left
import base64
import csv
import json
from math import degrees, isfinite, sqrt
import os
from pathlib import Path
from threading import Event

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .interface_theme import widget_theme
from .interface_resources import theme
from .board_feedback import MAX_AGE, parse_mt6701, raw_reading


def number(value):
    if isinstance(value, (int,float)) and isfinite(value):
        return float(value)
    return None


@dataclass
class Segment:
    samples: list = field(default_factory=list)
    alerts: list = field(default_factory=list)
    result: str = ""
    clock: str = "simulation"
    source: str = "simulation"
    port: str = ""
    measurements: dict = field(default_factory=dict)
    markers: list = field(default_factory=list)

    def note(self, stamp, message):
        if message and (not self.alerts or self.alerts[-1] != (stamp,message)):
            self.alerts.append((stamp,message))

    def iter_samples(self, cancelled=None):
        if cancelled is None:
            yield from self.samples
            return
        for i, row in enumerate(self.samples):
            if i % 256 == 0 and cancelled.is_set():
                raise InterruptedError("已取消运行分析")
            yield row

    def joints(self,cancelled=None):
        kinds = {}
        for row in self.iter_samples(cancelled):
            for key,j in row["joints"].items():
                if j.get("kind") in ("slide","hinge"):
                    kinds[key] = j["kind"]
            for s in row["encoders"].values():
                if s.get("unit") in ("rad","m"):
                    kinds.setdefault(s["joint"],"hinge" if s["unit"]=="rad" else "slide")
        return kinds

    def intervals(self,cancelled=None):
        """Each interval reports first and last observed contact, with no sub-sample extrapolation."""
        spans, active = {}, {}
        for row in self.iter_samples(cancelled):
            stamp = row["time"]
            seen = set(row["contacts"] or ())
            for pair in active.keys()-seen:
                spans.setdefault(pair,[]).append(active.pop(pair))
            for pair in seen:
                start = active.get(pair,(stamp,stamp))[0]
                active[pair] = (start,stamp)
        for pair,span in active.items():
            spans.setdefault(pair,[]).append(span)
        return spans


def _archive_status(path, meta):
    if not isinstance(meta,dict):
        return "此运行记录缺少三维模型归档"
    if meta.get("version")!=1:
        return "此三维记录版本暂不支持"
    digest=meta.get("sha256")
    if (not isinstance(digest,str) or len(digest)!=64 or any(c not in "0123456789abcdef" for c in digest)
            or meta.get("archive")!=f"models/{digest}.zip"):
        return "三维模型归档路径或指纹无效"
    archive=(path.parent/meta["archive"]).resolve()
    if not archive.is_relative_to(path.parent) or not archive.is_file():
        return "缺少配套模型归档，请连同 models 文件夹一起复制"
    return ""


def read_segments(path, cancelled=None, replay_info=None, contact_details=False):
    path=Path(path).resolve()
    if replay_info is None:
        replay_info={}
    replay_info["reason"]="此运行记录缺少三维模型归档"
    segments = []
    current = Segment()
    previous = None
    motion_index=-1
    motion_time=None
    model=None
    with path.open(encoding="utf-8-sig") as source:
        for n,line in enumerate(source,1):
            if cancelled and cancelled.is_set():
                return []
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if not isinstance(row,dict):
                    raise ValueError("期望 JSON 对象")
                tag = row.get("event")
                if previous is None and tag in ("open","rx","tx","closed","error") and "timestamp" in row:
                    replay_info["reason"]="串口记录采用板载时钟，没有三维姿态归档"
                    return read_serial_segments(path,cancelled)
                if tag is None and "frame" not in row:
                    continue
                if tag=="script_source":
                    replay_info.setdefault("sources",[]).append(row)
                elif tag=="project_input":
                    from .run_inputs import EVENT_LIMIT
                    inputs=replay_info.setdefault("project_inputs",[])
                    if len(inputs)>=EVENT_LIMIT:
                        raise ValueError("运行输入清单条数超出范围")
                    inputs.append(row)
                elif tag=="output":
                    replay_info["has_output"]=True
                if n==1 and tag=="start":
                    replay_info["runtime"]=row.get("runtime")
                    replay_info["input_schema"]=row.get("input_schema")
                    model=row.get("motion")
                    replay_info["motion"]=model
                    replay_info["reason"]=_archive_status(path,model)
                elif tag=="start":
                    replay_info["multiple_runs"]=True
                elif tag is None and "frame" in row:
                    replay_info["reason"]="摄像帧索引没有三维姿态归档"
                stamp = number(row.get("t") if tag is not None else row.get("time"))
                if stamp is None:
                    raise ValueError("缺少有限仿真时间 t / time")
                if tag=="reset":
                    motion_time=None
                sample_rewind=bool(current.samples and tag in (None,"sample") and stamp<current.samples[-1]["time"])
                # Three-dimensional poses follow reset events and sample times. Console event times
                # can legitimately differ from a pose stamp and must never redirect a recorded pose.
                event_rewind=not model and previous is not None and stamp<previous-1e-8
                if previous is not None and (tag in ("reset","start") or sample_rewind or event_rewind):
                    if current.samples or current.alerts or current.result or current.measurements or current.markers:
                        segments.append(current)
                    current = Segment()
                previous = stamp
                if tag=="measurement":
                    from .experiment_signals import add_sample
                    add_sample(current.measurements,stamp,row["name"],row["value"],row["unit"],n)
                elif tag=="marker":
                    from .experiment_signals import label
                    current.markers.append((stamp,label(row["name"]),n))
                if tag == "exception":
                    details = str(row.get("traceback","脚本异常")).strip().splitlines()
                    current.note(stamp, details[-1] if details else "脚本异常")
                elif tag == "end":
                    current.result = str(row.get("result",""))
                    if current.result and current.result not in ("脚本完成","路径试跑完成"):
                        current.note(stamp,current.result)
                if tag not in (None,"sample"):
                    continue
                joints = row.get("joints",{})
                sensors = row.get("sensors",{})
                if not isinstance(joints,dict) or not isinstance(sensors,dict):
                    raise ValueError("joints / sensors 须为对象")
                encoders = {k:s for k,s in sensors.items() if s.get("kind")=="position" and s.get("joint")}
                pairs = None
                if row.get("contacts") is not None:
                    pairs = tuple(sorted({tuple(sorted((c["a"],c["b"]))) for c in row["contacts"]}))
                sample = dict(time=stamp,joints=joints,encoders=encoders,contacts=pairs)
                if contact_details:
                    sample["contact_rows"]=row.get("contacts")
                sample["tip"]=row.get("tip")
                sample["objects"]=row.get("objects")
                if tag=="sample" and model:
                    if motion_time is None or stamp<motion_time:
                        motion_index+=1
                    motion_time=stamp
                    sample["motion_segment"]=motion_index
                    if not replay_info["reason"] and (not isinstance(row.get("qpos"),list)
                                                        or len(row["qpos"])!=model.get("nq")):
                        replay_info["reason"]="运行记录缺少完整的三维姿态采样"
                if current.samples and current.samples[-1]["time"]==stamp:
                    current.samples[-1] = sample
                else:
                    current.samples.append(sample)
                if row.get("error"):
                    current.note(stamp,str(row["error"]))
            except (AttributeError,TypeError,KeyError,ValueError) as exc:
                raise ValueError(f"{Path(path).name} 第 {n} 行：{exc}") from exc
    if previous is not None:
        segments.append(current)
    return segments


def read_serial_segments(path,cancelled=None, *, capture=False):
    """Frame the RX byte stream between connections. Host timestamps never enter the board clock."""
    from .encoder_samples import EncoderSamples
    def segment(source, port):
        return Segment(samples=EncoderSamples(merge_same_time=capture),
                       clock="board_millis",source=source,port=port)
    segments=[]
    current=segment("serial_unknown","")
    pending=bytearray()
    dropping=False
    ignored=0

    def finish(reason):
        nonlocal current,ignored
        if current.samples:
            notes=[reason]
            if ignored:
                notes.append(f"跳过 {ignored} 行非有效设备消息")
            current.result=" · ".join(notes)
            segments.append(current)
        current=segment(current.source,current.port)
        ignored=0

    def consume(line):
        nonlocal ignored
        parsed=parse_mt6701(line)
        if parsed is None:
            ignored+=1
            return
        ms,encoders=parsed
        stamp=ms/1000
        if current.samples and stamp<current.samples.times[-1]:
            finish("板时钟回跳，已分段")
        if not capture:
            for item in encoders.values():
                if item["raw"] is None:
                    current.note(stamp,f"{item['joint']} 读数无效，I²C 状态 {item['i2c_status']}")
        current.samples.append_frame(stamp,encoders)

    with Path(path).open(encoding="utf-8-sig") as stream:
        original=os.fstat(stream.fileno())
        for n,line in enumerate(stream,1):
            if cancelled and cancelled.is_set():
                return []
            if not line.strip():
                continue
            try:
                event=json.loads(line)
                tag=event["event"]
                if tag=="open":
                    finish("串口连接切换")
                    port=str(event.get("port",""))
                    current.source=("software_loopback" if port=="loop://" else str(event.get("source","serial_unknown")))
                    current.port=port
                    pending.clear()
                    dropping=False
                elif tag in ("closed","error"):
                    if pending:
                        ignored+=1
                    finish("串口已关闭" if tag=="closed" else "串口报告错误，已分段")
                    pending.clear()
                    dropping=False
                elif tag=="rx":
                    # PySerial gives arbitrary chunks. Decode multibyte text only after a full LF line.
                    chunk=base64.b64decode(event["base64"],validate=True)
                    parts=chunk.split(b"\n")
                    for i,part in enumerate(parts):
                        if cancelled and i%128==0 and cancelled.is_set():
                            return []
                        if not dropping:
                            pending.extend(part)
                            if len(pending)>16384:
                                pending.clear()
                                dropping=True
                                ignored+=1
                        if i<len(parts)-1:
                            if not dropping and pending.strip():
                                consume(bytes(pending))
                            pending.clear()
                            dropping=False
            except (AttributeError,ValueError,TypeError,KeyError) as exc:
                raise ValueError(f"{Path(path).name} 第 {n} 行串口数据无效：{exc}") from exc
        final=os.fstat(stream.fileno())
        if (original.st_size,original.st_mtime_ns)!=(final.st_size,final.st_mtime_ns):
            raise ValueError("记录正在变化，请在结束录制后重新打开")
    if pending:
        ignored+=1
    finish("采集快照结束")
    return segments


@dataclass
class Analysis:
    segment: Segment
    joint: str
    encoder: str
    unit: str
    points: list
    spans: dict
    peak: float | None
    peak_time: float | None
    rms: float | None


def analyze(segment,joint,encoder="",engineering=True,cancelled=None):
    kind = segment.joints(cancelled).get(joint)
    if engineering:
        factor,unit = (degrees(1),"°") if kind=="hinge" else (1000.,"mm")
    else:
        factor,unit = (1.,"rad") if kind=="hinge" else (1.,"m")
    def scaled(value):
        v=number(value)
        return None if v is None else v*factor
    points, errors = [], []
    for row in segment.iter_samples(cancelled):
        stamp = row["time"]
        j = row["joints"].get(joint,{})
        s = row["encoders"].get(encoder,{})
        target,feedback = scaled(j.get("target")),scaled(j.get("value"))
        error = None
        if target is not None and feedback is not None:
            error = target-feedback
            errors.append((stamp,error))
        shaft=s.get("value")
        if segment.clock=="board_millis" and s and raw_reading(row,s["joint"])[0] is None:
            shaft=None
        points.append(dict(t=stamp,target=target,feedback=feedback,error=error,
                           encoder=scaled(shaft),encoder_time=number(s.get("time")),
                           raw_count=s.get("raw",s.get("raw_count")),i2c_status=s.get("i2c_status"),
                           contacts=row["contacts"]))
    peak_time,peak,rms = None,None,None
    if errors:
        peak_time,signed_peak=max(errors,key=lambda pair:abs(pair[1]))
        peak=abs(signed_peak)
        rms=sqrt(sum(e*e for t,e in errors)/len(errors))
    return Analysis(segment,joint,encoder,unit,points,segment.intervals(cancelled),peak,peak_time,rms)


def write_csv(path, analysis, segment_id):
    cols = ("record","segment","joint","unit","time_s","end_s","target","feedback","error_target_minus_feedback",
            "encoder_name","encoder_time_s","encoder_value","raw_count","i2c_status","clock","source","port","calibration",
            "contact_or_event","peak_abs_error","rms_sample_error")
    with Path(path).open("w",encoding="utf-8-sig",newline="") as out:
        writer = csv.DictWriter(out,fieldnames=cols)
        writer.writeheader()
        def emit(kind,**fields):
            s=analysis.segment
            writer.writerow(dict(record=kind,segment=segment_id,joint=analysis.joint,unit=analysis.unit,
                                 clock=s.clock,source=s.source,port=s.port,
                                 calibration="uncalibrated_single_turn" if s.clock=="board_millis" else "",
                                 **fields))
        for p in analysis.points:
            contacts = p["contacts"]
            emit("sample",time_s=p["t"],target=p["target"],feedback=p["feedback"],
                 error_target_minus_feedback=p["error"],encoder_name=analysis.encoder,
                 encoder_time_s=p["encoder_time"],encoder_value=p["encoder"],raw_count=p["raw_count"],
                 i2c_status=p["i2c_status"],
                 contact_or_event=None if contacts is None else " | ".join(" ↔ ".join(pair) for pair in contacts))
        for pair,spans in sorted(analysis.spans.items()):
            for begin,end in spans:
                emit("contact",time_s=begin,end_s=end,contact_or_event=" ↔ ".join(pair))
        for stamp,alert in analysis.segment.alerts:
            emit("alert",time_s=stamp,contact_or_event=alert)
        emit("summary",time_s=analysis.peak_time,peak_abs_error=analysis.peak,rms_sample_error=analysis.rms,
             contact_or_event=analysis.segment.result)


class Loader(C.QThread):
    def __init__(self,path,parent):
        super().__init__(parent)
        self.path=Path(path)
        self.cancelled=Event()
        self.data=[]
        self.error=""
        self.replay_info={}

    def run(self):
        try:
            self.data=read_segments(self.path,self.cancelled,self.replay_info)
        except (ValueError,OSError) as exc:
            self.error=str(exc)


COLORS = theme()["chart"]
SERIES = (("目标","target"),("反馈","feedback"),("编码器","encoder"))


class TrackingPlot(W.QWidget):
    samplePicked=C.Signal(int)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(390,235)
        self.setObjectName("analysisPlot")
        self.setToolTip("点击曲线区可查看时间最近的一条采样")
        self.data=None
        self.pair=None
        self.times=()
        self.t0,self.t1=0.,1.
        self.selected=None
        self._background=None
        self._background_size=None
        self._bounds=None

    def set_data(self,analysis,pair):
        if analysis is not self.data:
            self.times=tuple(q["t"] for q in analysis.points) if analysis else ()
            if self.times:
                events=[t for t,_ in analysis.segment.alerts]
                enc=[q["encoder_time"] for q in analysis.points if q["encoder_time"] is not None]
                self.t0=min(self.times[0],min(events,default=self.times[0]),min(enc,default=self.times[0]))
                self.t1=max(self.t0+1e-6,self.times[-1],max(events,default=self.times[-1]),
                            max(enc,default=self.times[-1]))
        if analysis is not self.data or pair!=self.pair:
            self._background=None
        self.data,self.pair=analysis,pair
        self.update()

    def plot_rect(self):
        return C.QRectF(72,34,self.width()-93,self.height()-74)

    def mousePressEvent(self,event):
        rect=self.plot_rect()
        if self.times and event.button()==C.Qt.MouseButton.LeftButton and rect.contains(event.position()):
            stamp=self.t0+(event.position().x()-rect.left())*(self.t1-self.t0)/rect.width()
            index=bisect_left(self.times,stamp)
            if index==len(self.times) or (index and stamp-self.times[index-1]<=self.times[index]-stamp):
                index-=1
            self.samplePicked.emit(index)
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self,event):
        ratio=self.devicePixelRatioF()
        colors = widget_theme(self)
        key=(self.width(),self.height(),ratio,self.font().key(),colors["surface"])
        if self._background is None or key!=self._background_size:
            self._background=G.QPixmap(round(self.width()*ratio),round(self.height()*ratio))
            self._background.setDevicePixelRatio(ratio)
            self._background_size=key
            self._bounds=None
            layer=G.QPainter(self._background)
            try:
                layer.setFont(self.font())
                self._draw_curves(layer)
            finally:
                layer.end()
        p=G.QPainter(self)
        p.drawPixmap(0,0,self._background)
        if self._bounds is None or self.selected is None or not 0<=self.selected<len(self.data.points):
            return
        p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        rect=self.plot_rect()
        low,high=self._bounds
        def x(t): return rect.left()+rect.width()*(t-self.t0)/(self.t1-self.t0)
        point=self.data.points[self.selected]
        xx=x(point["t"])
        p.setPen(G.QPen(G.QColor(colors["foreground"]),1,C.Qt.PenStyle.DashLine))
        p.drawLine(C.QPointF(xx,rect.top()),C.QPointF(xx,rect.bottom()))
        for name,field in SERIES:
            if point[field] is not None:
                dot_x=x(point["encoder_time"]) if field=="encoder" and point["encoder_time"] is not None else xx
                dot_y=rect.bottom()-rect.height()*(point[field]-low)/(high-low)
                p.setBrush(G.QColor(colors["chart"][name]))
                p.drawEllipse(C.QPointF(dot_x,dot_y),3.5,3.5)

    def _draw_curves(self,p):
        colors = widget_theme(self)
        p.fillRect(self.rect(),G.QColor(colors["surface"]))
        p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        p.setPen(G.QColor(colors["foreground"]))
        a=self.data
        if a is None or not a.points:
            p.drawText(self.rect(),C.Qt.AlignmentFlag.AlignCenter,"当前记录没有可绘制的关节样本")
            return
        vals=[q[key] for q in a.points for _,key in SERIES if q[key] is not None]
        if not vals:
            p.drawText(self.rect(),C.Qt.AlignmentFlag.AlignCenter,"该关节没有有限的位置读数")
            return
        t0,t1=self.t0,self.t1
        low,high=min(vals),max(vals)
        pad=max((high-low)*.08,.001)
        low,high=low-pad,high+pad
        self._bounds=low,high
        rect=self.plot_rect()
        l,r,h,b=rect.left(),rect.right(),rect.top(),rect.bottom()
        def x(t): return l+(r-l)*(t-t0)/(t1-t0)
        def y(v): return b-(b-h)*(v-low)/(high-low)
        p.setPen(G.QColor(colors["foreground"]))
        p.drawText(C.QPointF(l,h-12),a.unit)
        if self.pair:
            for first,last in a.spans.get(self.pair,[]):
                p.fillRect(C.QRectF(x(first),h,max(2.,x(last)-x(first)),b-h),G.QColor(colors["selected"]))
        for i in range(5):
            py=h+(b-h)*i/4
            p.setPen(G.QColor(colors["border"]))
            p.drawLine(C.QPointF(l,py),C.QPointF(r,py))
            p.setPen(G.QColor(colors["foreground"]))
            p.drawText(C.QRectF(1,py-11,l-8,22),C.Qt.AlignmentFlag.AlignRight|C.Qt.AlignmentFlag.AlignVCenter,
                       f"{high-i*(high-low)/4:.4g}")
            tx=t0+i*(t1-t0)/4
            p.drawText(C.QRectF(x(tx)-34,b+5,68,26),C.Qt.AlignmentFlag.AlignCenter,f"{tx:.3g} s")
        for name,key in SERIES:
            path=G.QPainterPath()
            last=None
            previous_stamp=None
            board_series=key=="encoder" and a.segment.clock=="board_millis"
            starts=G.QPolygonF()
            # Keep extrema per horizontal pixel so brief peaks survive long recordings.
            bucket=[]
            def flush():
                if not bucket:
                    return
                idxs=sorted({0,len(bucket)-1,min(range(len(bucket)),key=lambda i:bucket[i][1]),
                             max(range(len(bucket)),key=lambda i:bucket[i][1])})
                for i in idxs:
                    xx,yy=bucket[i]
                    if path.elementCount()==0 or flush.break_line:
                        path.moveTo(xx,yy)
                        if board_series:
                            starts.append(C.QPointF(xx,yy))
                        flush.break_line=False
                    else:
                        path.lineTo(xx,yy)
                bucket.clear()
            flush.break_line=True
            for q in a.points:
                value=q[key]
                if value is None:
                    flush()
                    flush.break_line=True
                    last=None
                    continue
                stamp=q["encoder_time"] if key=="encoder" and q["encoder_time"] is not None else q["t"]
                if board_series and previous_stamp is not None and stamp-previous_stamp>MAX_AGE+1e-10:
                    flush()
                    flush.break_line=True
                    last=None
                previous_stamp=stamp
                pos=x(stamp)
                if last is not None and int(pos)!=last:
                    flush()
                bucket.append((pos,y(value)))
                last=int(pos)
            flush()
            pen=G.QPen(G.QColor(colors["chart"][name]),2.25)
            if key=="encoder":
                pen.setStyle(C.Qt.PenStyle.DotLine)
            elif key=="target":
                pen.setStyle(C.Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawPath(path)
            if starts:
                # A single packet on either side of a dropout is still an observation.
                p.drawPoints(starts)
            if len(a.points)==1 and a.points[0][key] is not None:
                p.drawPoint(C.QPointF(x(a.points[0]["t"]),y(a.points[0][key])))
        p.setPen(G.QPen(G.QColor(colors["error"]),1.8,C.Qt.PenStyle.DashDotLine))
        for stamp,_ in a.segment.alerts:
            p.drawLine(C.QPointF(x(stamp),h),C.QPointF(x(stamp),b))


class EventList(W.QListWidget):
    def toPlainText(self):
        return "\n".join(self.item(i).text() for i in range(self.count()))


class RunAnalysisWindow(W.QMainWindow):
    def __init__(self,project,parent=None):
        super().__init__(parent)
        self.host = parent
        self.project = project
        self.loader = None
        self.next_path = None
        self.segments = []
        self.analysis = None
        self.path = None
        self.selected = None
        self.replay_reason = "请先打开运行记录"
        self.standalone_replay = None
        self.comparison = None
        self.sweep = None
        self.contact_window = None
        self.drive_window = None
        self.signals_window = None
        self.transcript_window = None
        experiments = self.menuBar().addMenu("实验")
        from .runtime_info import show_dialog
        self.archived_runtime=None
        self.runtime_action=experiments.addAction("对照记录的运行环境…")
        self.runtime_action.setObjectName("runRuntimeVersions")
        self.runtime_action.setEnabled(False)
        self.runtime_action.triggered.connect(lambda:show_dialog(self,self.archived_runtime,history=True))
        self.transcript_action=experiments.addAction("完整脚本控制台…")
        self.transcript_action.setObjectName("runFullConsole")
        self.transcript_action.setEnabled(False)
        self.transcript_action.triggered.connect(self.show_transcript)
        self.signal_action=experiments.addAction("脚本测量与标记…")
        self.signal_action.setObjectName("runScriptMeasurements")
        self.signal_action.setEnabled(False)
        self.signal_action.triggered.connect(self.show_script_signals)
        encoder_compare=experiments.addAction("板载编码器与仿真反馈对照…")
        encoder_compare.setObjectName("runEncoderCompare")
        encoder_compare.triggered.connect(self.show_encoder_comparison)
        self.source_action=experiments.addAction("查看运行当时的 Python 源码…")
        self.source_action.setObjectName("runSourceHistory")
        self.source_action.setEnabled(False)
        self.source_action.triggered.connect(self.show_run_sources)
        self.source_rows=[]
        self.inputs_action=experiments.addAction("核对或导出工程输入…")
        self.inputs_action.setObjectName("runProjectInputs")
        self.inputs_action.setEnabled(False)
        self.inputs_action.triggered.connect(self.show_run_inputs)
        self.input_rows=[]
        self.input_schema=None
        from .workbench_run_sources import new_from_run
        self.new_from_run=experiments.addAction("从此运行建立个人工程…")
        self.new_from_run.setObjectName("runNewProject")
        self.new_from_run.setEnabled(False)
        self.new_from_run.triggered.connect(lambda:new_from_run(self))
        sweep_action = experiments.addAction("参数扫描…")
        sweep_action.setObjectName("runParameterSweep")
        sweep_action.triggered.connect(self.show_sweep)
        contacts_action = experiments.addAction("接触力与滑移…")
        contacts_action.setObjectName("runContactForces")
        contacts_action.triggered.connect(self.show_contacts)
        drive_action = experiments.addAction("驱动负载与机械功…")
        drive_action.setObjectName("runDriveLoad")
        drive_action.triggered.connect(self.show_drive)
        self.setWindowTitle("运行分析 · ArmStudio")
        self.resize(980,675)
        body=W.QWidget()
        self.setCentralWidget(body)
        layout=W.QVBoxLayout(body)
        row=W.QHBoxLayout()
        row.addWidget(W.QLabel("记录"))
        self.logs=W.QComboBox()
        self.logs.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.logs.activated.connect(lambda _:self.load(self.logs.currentData()))
        row.addWidget(self.logs,1)
        self.refresh_button=W.QPushButton("刷新")
        self.refresh_button.clicked.connect(self.refresh)
        row.addWidget(self.refresh_button)
        self.browse=W.QPushButton("打开记录…")
        self.browse.clicked.connect(self.choose)
        row.addWidget(self.browse)
        self.compare_button=W.QPushButton("对照两次运行…")
        self.compare_button.clicked.connect(self.compare_runs)
        row.addWidget(self.compare_button)
        self.export=W.QPushButton("导出分析 CSV…")
        self.export.clicked.connect(self.choose_export)
        row.addWidget(self.export)
        layout.addLayout(row)
        controls=W.QHBoxLayout()
        self.segment=self._combo(controls,"时间段")
        self.joint=self._combo(controls,"关节")
        self.encoder=self._combo(controls,"编码器")
        self.unit=self._combo(controls,"单位")
        self.unit.addItems(["° / mm","rad / m"])
        layout.addLayout(controls)
        self.metrics=W.QLabel()
        self.metrics.setObjectName("trackingStats")
        self.metrics.setWordWrap(True)
        self.metrics.setToolTip("误差为同一采样时刻的目标减反馈。RMS 为当前时间段有效样本的均方根，相同时间戳采用最后一条读数。")
        layout.addWidget(self.metrics)
        self.plot=TrackingPlot()
        self.plot.samplePicked.connect(self.pick_sample)
        layout.addWidget(self.plot,1)
        selection=W.QHBoxLayout()
        self.sample_label=W.QLabel("点击曲线查看采样")
        self.sample_label.setTextFormat(C.Qt.TextFormat.PlainText)
        self.sample_label.setWordWrap(True)
        self.sample_label.setObjectName("analysisSample")
        selection.addWidget(self.sample_label,1)
        self.view_sample=W.QPushButton("在三维中查看")
        self.view_sample.setObjectName("analysisView3D")
        self.view_sample.setEnabled(False)
        self.view_sample.setToolTip(self.replay_reason)
        self.view_sample.clicked.connect(self.open_in_replay)
        selection.addWidget(self.view_sample)
        layout.addLayout(selection)
        legend=W.QHBoxLayout()
        self.legend_labels={}
        for name,color in COLORS.items():
            label=W.QLabel(f"<span style='color:{color};background:#ffffff'>&nbsp;━&nbsp;</span> {name}")
            self.legend_labels[name]=label
            legend.addWidget(label)
        legend.addStretch()
        self.contact=self._combo(legend,"接触阴影")
        self.contact.setMinimumWidth(180)
        self.contact.setToolTip("阴影从首次观测接触覆盖至最后一次连续观测接触；事件实际边界受采样间隔限制。")
        layout.addLayout(legend)
        self.events=EventList()
        self.events.setObjectName("analysisEvents")
        self.events.setMaximumHeight(118)
        self.events.setToolTip("选择接触区间可定位到该区间的首次观测")
        self.events.currentItemChanged.connect(self._jump_contact)
        self.events.itemClicked.connect(self._jump_contact)
        layout.addWidget(self.events)
        self.segment.currentIndexChanged.connect(self._segment_changed)
        self.joint.currentIndexChanged.connect(self._joint_changed)
        self.encoder.currentIndexChanged.connect(self._analyze)
        self.unit.currentIndexChanged.connect(self._analyze)
        self.contact.currentIndexChanged.connect(self._plot_contact)
        self.export.setEnabled(False)
        self.refresh()

    @staticmethod
    def _combo(layout,title):
        label=W.QLabel(title)
        label.setSizePolicy(W.QSizePolicy.Policy.Fixed,W.QSizePolicy.Policy.Preferred)
        layout.addWidget(label)
        combo=W.QComboBox()
        combo.setSizePolicy(W.QSizePolicy.Policy.Expanding,W.QSizePolicy.Policy.Fixed)
        layout.addWidget(combo)
        return combo

    def refresh(self):
        folder=self.project.root/"runs"
        paths = list(folder.glob("*.jsonl")) + list(folder.rglob("frames.jsonl"))
        paths.extend((self.project.root/"firmware"/"logs").glob("serial-*.jsonl"))
        paths.sort(key=lambda p:p.stat().st_mtime,reverse=True)
        self.logs.clear()
        for path in paths:
            self.logs.addItem(str(path.relative_to(self.project.root)),str(path))
        if paths:
            self.load(paths[0])
        else:
            self.metrics.setText("在主窗口运行脚本或录制相机后刷新。也可以打开已有 JSONL 记录。")

    def choose(self):
        path,_=W.QFileDialog.getOpenFileName(self,"打开脚本、录像或串口 JSONL",
                                             str(self.project.root/"runs"),"运行记录 (*.jsonl)")
        if path:
            self.load(path)

    def load(self,path):
        if path is None:
            return
        path=Path(path).resolve()
        index=self.logs.findData(str(path))
        if index<0:
            self.logs.addItem(path.name,str(path))
            index=self.logs.count()-1
        self.logs.setCurrentIndex(index)
        self.logs.setToolTip(str(path))
        if self.loader is not None:
            if path!=self.loader.path or self.loader.cancelled.is_set():
                self.next_path=path
                self.loader.cancelled.set()
                self.metrics.setText("正在切换到 "+path.name)
            return
        self.refresh_button.setEnabled(False)
        if self.transcript_window is not None:
            if not self.transcript_window.close():
                self.refresh_button.setEnabled(True)
                return
            self.transcript_window.deleteLater()
            self.transcript_window=None
        self.transcript_action.setEnabled(False)
        if self.signals_window is not None:
            self.signals_window.close()
            self.signals_window.deleteLater()
            self.signals_window=None
        self.signal_action.setEnabled(False)
        self.source_action.setEnabled(False)
        self.runtime_action.setEnabled(False)
        self.new_from_run.setEnabled(False)
        self.inputs_action.setEnabled(False)
        self.export.setEnabled(False)
        self.view_sample.setEnabled(False)
        self.view_sample.setToolTip("正在加载记录")
        self.metrics.setText("正在读取 "+path.name)
        self.loader=Loader(path,self)
        self.loader.finished.connect(self._loaded)
        self.loader.start()

    def _loaded(self):
        task=self.loader
        if task is None:
            return
        self.loader=None
        if self.next_path is not None:
            path,self.next_path=self.next_path,None
            task.deleteLater()
            self.load(path)
            return
        self.refresh_button.setEnabled(True)
        self.segments=self._set_segments(task.data)
        self.archived_runtime=task.replay_info.get("runtime")
        self.runtime_action.setEnabled(not task.error)
        self.transcript_action.setEnabled(not task.error and bool(task.replay_info.get("has_output")))
        self.signal_action.setEnabled(not task.error and any(s.measurements or s.markers for s in self.segments))
        self.path=task.path
        self.source_rows=task.replay_info.get("sources",[])
        self.input_rows=task.replay_info.get("project_inputs",[])
        self.input_schema=task.replay_info.get("input_schema")
        self.inputs_action.setEnabled(not task.error and bool(task.replay_info.get("motion") or self.input_rows or self.input_schema))
        self.source_action.setEnabled(bool(self.source_rows) and not task.error)
        self.new_from_run.setEnabled(bool(task.replay_info.get("motion")) and
                                     not task.replay_info.get("multiple_runs") and not task.error)
        self.replay_reason=task.error or task.replay_info.get("reason","记录没有三维采样")
        self._segment_changed()
        if self.drive_window is not None and self.drive_window.isVisible():
            self._bind_drive_window()
        if task.error:
            self.metrics.setText("读取失败 · "+task.error)
        task.deleteLater()

    def _set_segments(self,segments):
        self.segment.blockSignals(True)
        self.segment.clear()
        for i,s in enumerate(segments):
            label=f"第 {i+1} 段 · {len(s.samples)} 帧"
            self.segment.addItem(label)
        if segments:
            self.segment.setCurrentIndex(len(segments)-1)
        self.segment.blockSignals(False)
        return segments

    def _current_segment(self):
        index=self.segment.currentIndex()
        return self.segments[index] if 0<=index<len(self.segments) else None

    def show_transcript(self):
        from .workbench_transcript import Transcript
        if self.transcript_window is None:
            self.transcript_window=Transcript(self)
        window=self.transcript_window
        window.show()
        window.raise_()
        window.activateWindow()
        if not window.model.rowCount() and window.reader is None:
            window.index_output()

    def show_script_signals(self):
        from .workbench_signals import ScriptSignals
        if self.signals_window is None:
            self.signals_window=ScriptSignals(self)
        self.signals_window.show()
        self.signals_window.raise_()
        self.signals_window.activateWindow()

    def show_encoder_comparison(self):
        from .workbench_encoder_compare import EncoderCompareWindow
        if not getattr(self,"encoder_comparison",None):
            self.encoder_comparison=EncoderCompareWindow(self.project,self)
        self.encoder_comparison.show()
        self.encoder_comparison.raise_()
        self.encoder_comparison.activateWindow()

    def show_run_sources(self):
        if self.path and self.source_rows:
            from .workbench_run_sources import RunSourcesDialog
            dialog=RunSourcesDialog(self,self.path,self.project.root,self.source_rows)
            dialog.exec()

    def show_run_inputs(self):
        from .workbench_run_inputs import RunInputsDialog
        if self.path:
            RunInputsDialog(self,self.path,self.project.root,self.input_rows,self.input_schema).exec()

    def _segment_changed(self,*_):
        s=self._current_segment()
        self.selected=0 if s and s.samples else None
        self.joint.blockSignals(True)
        self.joint.clear()
        if s:
            self.joint.addItems(s.joints())
        self.joint.blockSignals(False)
        self.contact.blockSignals(True)
        self.contact.clear()
        self.contact.addItem("关闭",None)
        spans=s.intervals() if s else {}
        # Contacts with shorter occupancy are usually more informative than continuous table support.
        for pair in sorted(spans,key=lambda k:sum(end-begin for begin,end in spans[k])):
            self.contact.addItem(" ↔ ".join(pair),pair)
        if spans:
            self.contact.setCurrentIndex(1)
        self.contact.blockSignals(False)
        self.events.blockSignals(True)
        self.events.clear()
        if s:
            for lo,hi,pair in sorted((lo,hi,pair) for pair,items in spans.items() for lo,hi in items):
                item=W.QListWidgetItem(f"接触  {' ↔ '.join(pair)}    {lo:.3f}–{hi:.3f} s")
                item.setToolTip("定位首次接触采样")
                item.setData(C.Qt.ItemDataRole.UserRole,(pair,lo))
                self.events.addItem(item)
            if not spans and s.clock!="board_millis":
                known=any(q["contacts"] is not None for q in s.samples)
                self.events.addItem("未观测到接触" if known else "记录未提供接触数据")
            self.events.addItems([f"异常  {t:.3f} s    {message}" for t,message in s.alerts])
            if s.result:
                self.events.addItem("结束  "+s.result)
        self.events.blockSignals(False)
        self._joint_changed()

    def _joint_changed(self,*_):
        s=self._current_segment()
        joint=self.joint.currentText()
        self.encoder.blockSignals(True)
        self.encoder.clear()
        names=sorted({key for p in s.samples for key,sensor in p["encoders"].items()
                      if sensor["joint"]==joint}) if s else []
        for key in names:
            self.encoder.addItem(key,key)
        if not names:
            self.encoder.addItem("无读数","")
        self.encoder.blockSignals(False)
        self._analyze()

    def _analyze(self,*_):
        s=self._current_segment()
        joint=self.joint.currentText()
        self.analysis=None
        if s and joint:
            self.analysis=analyze(s,joint,self.encoder.currentData() or "",self.unit.currentIndex()==0)
        for key,field_name in [("目标","target"),("反馈","feedback"),("编码器","encoder")]:
            self.legend_labels[key].setVisible(bool(self.analysis and
                any(q[field_name] is not None for q in self.analysis.points)))
        self.export.setEnabled(bool(self.analysis))
        a=self.analysis
        if a is None:
            self.metrics.setText("当前记录没有可分析的关节位置样本。")
        elif a.segment.clock=="board_millis":
            origin={"software_loopback":"软件回环测试","serial_device":"串口设备"}.get(a.segment.source,"未标注串口")
            valid=sum(q["encoder"] is not None for q in a.points)
            self.metrics.setText(f"{origin} {a.segment.port}    板载 millis() 时间    MT6701 原始单圈角"
                                 f"（机械零位、方向未标定）    {joint} 有效 {valid}/{len(a.points)}")
        elif a.rms is None:
            self.metrics.setText(f"{joint}    {len(a.points)} 帧    缺少同时刻目标或反馈，无法计算跟踪误差。")
        else:
            valid=[p["error"] for p in a.points if p["error"] is not None]
            self.metrics.setText(f"目标 − 反馈    末值 {valid[-1]:+.4g} {a.unit}     "
                                 f"峰值 |误差| {a.peak:.4g} {a.unit} @ {a.peak_time:.3f} s     "
                                 f"采样 RMS {a.rms:.4g} {a.unit}     {len(valid)} 个同刻样本")
        self._plot_contact()
        self.pick_sample(self.selected)

    def _plot_contact(self,*_):
        pair=self.contact.currentData()
        self.plot.set_data(self.analysis,tuple(pair) if pair else None)

    def _jump_contact(self,item,*_):
        interval=item.data(C.Qt.ItemDataRole.UserRole) if item is not None else None
        if interval and self.plot.times:
            pair,stamp=interval
            self.contact.setCurrentText(" ↔ ".join(pair))
            self.pick_sample(bisect_left(self.plot.times,stamp))

    def pick_sample(self,index):
        a=self.analysis
        valid=a and index is not None and 0<=index<len(a.points)
        self.selected=index if valid else None
        self.plot.selected=self.selected
        self.plot.update()
        reason=self.replay_reason
        if valid:
            p=a.points[index]
            fields=[f"采样 {index+1} · {p['t']:.9g} s"]
            if a.segment.clock=="board_millis":
                keys=(("编码器","encoder"),)
            else:
                keys=(("目标","target"),("反馈","feedback"),("偏差","error"))
            for label,key in keys:
                value="—" if p[key] is None else f"{p[key]:.5g} {a.unit}"
                fields.append(label+" "+value)
            self.sample_label.setText("     ".join(fields))
            if "motion_segment" not in a.segment.samples[index]:
                reason=reason or "此采样没有三维姿态"
        else:
            self.sample_label.setText("没有可定位的采样")
            reason=reason or "没有可定位的采样"
        reason="正在加载记录" if self.loader else reason
        self.view_sample.setEnabled(not reason)
        self.view_sample.setToolTip(reason or "打开此模型归档并定位到同一时间段的真实采样")
        self.statusBar().showMessage(reason)

    def compare_runs(self):
        if self.comparison is None:
            from .workbench_compare import RunComparisonWindow
            self.comparison = RunComparisonWindow(self.project, self)
        if self.path and self.comparison.files[0].currentData() is None:
            self.comparison.set_file(0,self.path)
        self.comparison.show()
        self.comparison.raise_()
        self.comparison.activateWindow()
        return self.comparison

    def show_sweep(self):
        from .parameter_sweep_ui import SweepWindow
        if self.sweep is None:
            try:
                self.sweep = SweepWindow(self.project,self)
            except (OSError,KeyError,TypeError,ValueError,RuntimeError) as exc:
                self.statusBar().showMessage(f"无法打开参数扫描 · {exc}")
                return None
        self.sweep.show()
        self.sweep.raise_()
        self.sweep.activateWindow()
        return self.sweep

    def show_contacts(self):
        from .workbench_contacts import ContactWindow
        if self.contact_window is None:
            self.contact_window = ContactWindow(self.project,self)
            if self.path:
                self.contact_window.load(self.path)
        self.contact_window.show()
        self.contact_window.raise_()
        self.contact_window.activateWindow()
        return self.contact_window

    def _bind_drive_window(self):
        self.drive_window.bind(self.path,self.segments,self.replay_reason,self.segment.currentIndex(),
                               self.joint.currentText(),self.selected)

    def show_drive(self):
        from .workbench_drive import DriveWindow
        if self.drive_window is None:
            self.drive_window=DriveWindow(self)
        self._bind_drive_window()
        self.drive_window.show()
        self.drive_window.raise_()
        return self.drive_window

    def open_in_replay(self):
        if not self.view_sample.isEnabled() or self.selected is None:
            return
        sample=self.analysis.segment.samples[self.selected]
        self.replay_at(self.path,sample["motion_segment"],sample["time"])

    def replay_at(self, path, segment, stamp):
        host=self.host
        if hasattr(host,"show_tool"):
            window=host.show_tool("replay")
        else:
            if self.standalone_replay is None:
                from .workbench_replay import MotionReplayWindow
                self.standalone_replay=MotionReplayWindow(self.project,self)
            window=self.standalone_replay
            window.show()
            window.raise_()
            window.activateWindow()
        window.open_at(path,segment,stamp)

    def choose_export(self):
        if self.analysis is None:
            return
        path,_=W.QFileDialog.getSaveFileName(self,"导出选中关节与时间段",
                  str(self.path.with_name(self.path.stem+"-analysis.csv")),"CSV (*.csv)")
        if path:
            try:
                write_csv(path,self.analysis,self.segment.currentIndex()+1)
                self.statusBar().showMessage("已导出 "+path,7000)
            except OSError as exc:
                self.statusBar().showMessage(f"导出失败 · {exc}",12000)

    def closeEvent(self,event):
        if self.transcript_window is not None and not self.transcript_window.close():
            event.ignore()
            return
        if self.signals_window is not None:
            self.signals_window.close()
        if getattr(self,"encoder_comparison",None) is not None and not self.encoder_comparison.close():
            event.ignore()
            return
        if self.contact_window is not None and not self.contact_window.close():
            event.ignore()
            return
        if self.drive_window is not None and not self.drive_window.close():
            event.ignore()
            return
        if self.sweep is not None and not self.sweep.close():
            event.ignore()
            return
        if self.comparison is not None and not self.comparison.close():
            event.ignore()
            return
        if self.standalone_replay is not None and not self.standalone_replay.close():
            event.ignore()
            return
        if self.loader:
            self.next_path=None
            self.loader.cancelled.set()
            if not self.loader.wait(1500):
                self.statusBar().showMessage("正在关闭读取任务，请稍后关闭窗口")
                event.ignore()
                return
        super().closeEvent(event)
