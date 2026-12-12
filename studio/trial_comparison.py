"""Compare two simulated trials on the same elapsed-time axis."""
from bisect import bisect_left
import csv
from dataclasses import dataclass
from io import StringIO
from math import degrees, dist
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .project import atomic_write

REFERENCE = "#535b64"
CURRENT = "#12548b"


@dataclass
class Take:
    result: object
    root: Path
    model: dict
    name: str
    drive: str
    scene: tuple
    clock: float

    @classmethod
    def capture(cls, panel, result):
        host=panel.host
        s=host.session
        wp=host.workbenches.get("waypoints")
        name="拖动末端" if panel.owner=="tip" else (
            wp.path.name.removesuffix(".waypoints.json") if wp and wp.path else "路点草稿")
        cfg=getattr(s.engine,"drive_config",None)
        drive=("" if cfg is None else ("直接位置控制" if not cfg["enabled"] else
                                      f"传动估算 · {cfg['payload_kg']*1000:g} g"))
        # User may intentionally compare payloads, constraints or nearby obstacles.
        # Retain these annotations, but never retain the live model, files or Session.
        scene=tuple((o["name"],tuple(o["pos"]),tuple(o["size"]),tuple(o.get("euler",(0,0,0)))) for o in s.project.data["scene"])
        return cls(result,s.project.root,s.waypoint_model(),name,drive,scene,s.clock)

    @property
    def label(self):
        return self.name+("  ·  "+self.drive if self.drive else "")

    def compatible(self, other):
        return self.root==other.root and self.model==other.model


def value(sample, field, drives):
    if field=="error":
        return sample.tip_error*1000
    if field=="speed":
        return sample.speed*1000
    mode,joint=field.split("/",1)
    x=sample.feedback[joint]
    if mode=="target":
        x=sample.targets[joint]
    elif mode=="delta":
        x=sample.targets[joint]-x
    return degrees(x) if drives[joint][0]=="hinge" else 1000*x


def curves(take,field):
    drives=take.model["drives"]
    return [(s.time,value(s,field,drives)) for s in take.result.samples]


def interpolate(points, t):
    if not points or t<points[0][0] or t>points[-1][0]:
        return None
    k=bisect_left(points,(t,-float("inf")))
    if k==0 or points[k][0]==t:
        return points[k][1]
    t0,y0=points[k-1]
    t1,y1=points[k]
    return y0+(y1-y0)*(t-t0)/(t1-t0)


def report_rows(take):
    r=take.result
    text=lambda x: "—" if x is None else f"{x:.3f}"
    return [take.label,
            ("未采到" if not r.first_hit else f"{r.first_hit['time']:.3f} s  "+" / ".join(r.first_hit["pair"])),
            ("未采到" if not r.first_limit else f"{r.first_limit['time']:.3f} s  {r.first_limit['joint']}"),
            text(r.duration),text(r.elapsed),
            text(r.peak_tip_error*1000),text(r.peak_speed*1000),
            text(None if r.end_error is None else r.end_error*1000),
            text(None if r.lag_s is None else r.lag_s*1000),
            f"{take.clock:.3f}"]


def save_samples(path, records):
    out=StringIO(newline="")
    writer=csv.writer(out,lineterminator="\n")
    drives=records[0].model["drives"]
    fields=["run","source","drive","status","t_s","step","command_duration_s","tip_error_mm","speed_mm_s",
            "target_x_mm","target_y_mm","target_z_mm","tip_x_mm","tip_y_mm","tip_z_mm",
            "first_contact","first_joint_limit"]
    for n,info in drives.items():
        fields += [n+"_target_"+("deg" if info[0]=="hinge" else "mm"),
                   n+"_actual_"+("deg" if info[0]=="hinge" else "mm")]
    writer.writerow(fields)
    for label,take in zip(("reference","current"),records):
        r=take.result
        for s in r.samples:
            row=[label,take.name,take.drive,r.code,s.time,s.step,r.duration,s.tip_error*1000,s.speed*1000,
                 *(x*1000 for x in s.target_tip),*(x*1000 for x in s.tip),
                 " / ".join(r.first_hit["pair"]) if r.first_hit and s.step==r.first_hit["step"] else "",
                 r.first_limit["joint"] if r.first_limit and s.step==r.first_limit["step"] else ""]
            for n in drives:
                row.extend((value(s,"target/"+n,drives),value(s,"actual/"+n,drives)))
            writer.writerow([("'"+v if v.lstrip().startswith(("=","+","-","@")) else v)
                             if isinstance(v,str) else v for v in row])
    atomic_write(Path(path),out.getvalue().encode("utf-8-sig"))


class Graph(W.QWidget):
    picked=C.Signal(float)
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(105)
        self.setSizePolicy(W.QSizePolicy.Policy.Expanding,W.QSizePolicy.Policy.Expanding)
        self.lines=([],[])
        self.time=0.
        self.stop=1.
        self.events=[]
        self.units=""
        self.setAccessibleName("两次试走随时间变化的曲线")

    def plot_rect(self):
        return C.QRectF(51,11,max(1,self.width()-66),max(1,self.height()-35))

    def select(self,e):
        r=self.plot_rect()
        self.picked.emit(max(0.,min(1.,(e.position().x()-r.left())/r.width()))*self.stop)

    def mousePressEvent(self,e):
        if e.button()==C.Qt.MouseButton.LeftButton:
            self.select(e)

    def mouseMoveEvent(self,e):
        if e.buttons()&C.Qt.MouseButton.LeftButton:
            self.select(e)

    def paintEvent(self,event):
        p=G.QPainter(self)
        try:
            p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
            p.fillRect(self.rect(),G.QColor("#ffffff"))
            r=self.plot_rect()
            ys=[y for line in self.lines for _,y in line]
            if not ys:
                return
            lo=min(0.,min(ys))
            hi=max(0.,max(ys))
            if hi-lo<.001:
                hi=lo+1.
            def xy(t,y):
                return C.QPointF(r.left()+r.width()*t/self.stop,r.bottom()-r.height()*(y-lo)/(hi-lo))
            for i in range(5):
                a=i/4
                x=r.left()+r.width()*a
                y=r.bottom()-r.height()*a
                p.setPen(G.QColor("#d8dbde"))
                p.drawLine(C.QPointF(r.left(),y),C.QPointF(r.right(),y))
                p.drawLine(C.QPointF(x,r.top()),C.QPointF(x,r.bottom()))
                p.setPen(G.QColor("#495058"))
                p.drawText(C.QRectF(1,y-9,r.left()-6,18),C.Qt.AlignRight|C.Qt.AlignVCenter,f"{lo+a*(hi-lo):.3g}")
                p.drawText(C.QRectF(x-22,r.bottom()+3,44,18),C.Qt.AlignHCenter,f"{a*self.stop:.2f}")
            for data,color,style in zip(self.lines,(REFERENCE,CURRENT),(C.Qt.DashLine,C.Qt.SolidLine)):
                p.setPen(G.QPen(G.QColor(color),2,style))
                p.drawPolyline(G.QPolygonF([xy(t,y) for t,y in data]))
            # Contact and soft-limit events are retained explicitly by the simulation sampler.
            for i,(seconds,text) in enumerate(self.events):
                x=xy(seconds,lo).x()
                y=r.top()+3+16*i
                if y+14>=r.bottom():
                    break
                p.setPen(G.QPen(G.QColor("#a12625"),1,C.Qt.DashDotLine))
                p.drawLine(C.QPointF(x,r.top()),C.QPointF(x,r.bottom()))
                width=p.fontMetrics().horizontalAdvance(text)+8
                tag=C.QRectF(min(x+3,r.right()-width),y,width,16)
                p.fillRect(tag,G.QColor("#fff4ef"))
                p.drawText(tag,C.Qt.AlignCenter,text)
            p.setPen(G.QPen(G.QColor("#626970"),1,C.Qt.DotLine))
            p.drawLine(xy(self.time,lo),xy(self.time,hi))
            for data,color in zip(self.lines,(REFERENCE,CURRENT)):
                v=interpolate(data,self.time)
                if v is not None:
                    p.setPen(G.QPen(G.QColor(color),1))
                    p.setBrush(G.QColor("white"))
                    p.drawEllipse(xy(self.time,v),3.5,3.5)
        finally:
            p.end()


class Comparison(W.QDialog):
    def __init__(self,panel,reference,current):
        super().__init__(panel.host,C.Qt.WindowType.Window)
        self.setWindowTitle("试走对照")
        self.setAttribute(C.Qt.WidgetAttribute.WA_DeleteOnClose)
        self.takes=(reference,current)
        self.panel=panel
        avail=self.screen().availableGeometry()
        self.resize(min(760,avail.width()-30),min(580,avail.height()-55))
        box=W.QVBoxLayout(self)
        row=W.QHBoxLayout()
        self.measure_select=W.QComboBox()
        self.measure_select.setObjectName("compareMetric")
        self.measure_select.addItem("末端跟踪偏差 (mm)","error")
        self.measure_select.addItem("末端速度 (mm/s)","speed")
        for n,info in current.model["drives"].items():
            unit="°" if info[0]=="hinge" else "mm"
            for mode,title in (("actual","反馈"),("target","目标"),("delta","目标减反馈")):
                self.measure_select.addItem(f"{n} {title} ({unit})",mode+"/"+n)
        row.addWidget(self.measure_select)
        row.addStretch()
        row.addWidget(W.QLabel("基准 ┄ ┄　 本次 ━━　 时间 (s)"))
        box.addLayout(row)
        self.graph=Graph()
        box.addWidget(self.graph,2)
        self.slider=W.QSlider(C.Qt.Orientation.Horizontal)
        self.slider.setRange(0,10000)
        self.slider.setAccessibleName("共同时间")
        box.addWidget(self.slider)
        self.readout=W.QLabel()
        self.readout.setWordWrap(True)
        box.addWidget(self.readout)
        self.table=W.QTableWidget(10,3)
        self.table.setHorizontalHeaderLabels(["项目","基准试走","本次试走"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setHorizontalScrollMode(W.QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setMinimumHeight(76)
        titles=["名称","首次接触","首次越限","指令时长 (s)","含余动时长 (s)","峰值末端偏差 (mm)",
                "峰值末端速度 (mm/s)","末帧偏差 (mm)","半程时差 (ms)","现场起始仿真秒"]
        for i,items in enumerate(zip(titles,*map(report_rows,self.takes))):
            for j,v in enumerate(items):
                cell=W.QTableWidgetItem(v)
                cell.setToolTip(v)
                self.table.setItem(i,j,cell)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setStretchLastSection(True)
        box.addWidget(self.table,2)
        self.notes=W.QLabel()
        self.notes.setWordWrap(True)
        initial=dist(reference.result.samples[0].tip,current.result.samples[0].tip)*1000
        text=f"两次起点相差 {initial:.2f} mm。横轴均为自试走开始的仿真秒。短轨迹结束后不外推。"
        if reference.scene!=current.scene:
            text+=" 两次场景物体配置不同。"
        self.notes.setText(text)
        box.addWidget(self.notes)
        row=W.QHBoxLayout()
        self.out=W.QPushButton("导出两次轨迹 CSV…")
        self.out.clicked.connect(self.save)
        row.addWidget(self.out)
        row.addStretch()
        close=W.QPushButton("关闭")
        close.clicked.connect(self.close)
        row.addWidget(close)
        box.addLayout(row)
        self.graph.stop=max(r.result.elapsed for r in self.takes) or 1.
        for name,take in zip(("基准","本次"),self.takes):
            for label,mark in (("首碰",take.result.first_hit),("越限",take.result.first_limit)):
                if mark:
                    self.graph.events.append((mark["time"],f"{name}{label} {mark['time']:.3f} s"))
        self.measure_select.currentIndexChanged.connect(self.bind)
        self.graph.picked.connect(self.seek)
        self.slider.valueChanged.connect(self.cursor)
        self.bind()
        self.seek(panel.sample.time if panel.sample else 0.)

    def bind(self):
        field=self.measure_select.currentData()
        self.graph.lines=tuple(curves(t,field) for t in self.takes)
        self.cursor()

    def seek(self,seconds):
        self.slider.setValue(round(seconds/self.graph.stop*10000))
        self.cursor()

    def cursor(self):
        t=self.graph.stop*self.slider.value()/10000
        self.graph.time=t
        values=[interpolate(data,t) for data in self.graph.lines]
        a,b=("已结束" if x is None else f"{x:.3f}" for x in values)
        both=None not in values
        delta=f"   本次减基准 {values[1]-values[0]:+.3f}" if both else ""
        self.readout.setText(f"{t:.3f} s   基准 {a}   本次 {b}"+delta)
        self.graph.update()
        # Scrub the current 3D ghost only while its own trial has a sample.
        if (self.panel.result is self.takes[1].result and self.panel.times and t<=self.panel.times[-1]):
            self.panel.pause()
            i=min(len(self.panel.times)-1,bisect_left(self.panel.times,t))
            if i and abs(t-self.panel.times[i-1])<=abs(t-self.panel.times[i]):
                i-=1
            self.panel.slider.setValue(i)

    def save(self):
        path,_=W.QFileDialog.getSaveFileName(self,"保存两次试走的显示样本",
                  str(self.takes[1].root/"试走对照.csv"),"CSV 表格 (*.csv)")
        if path:
            try:
                save_samples(path,self.takes)
            except OSError as exc:
                self.notes.setText("导出失败 · "+str(exc))
            else:
                self.notes.setText("已导出按各自时间记录的显示样本 · "+path)
