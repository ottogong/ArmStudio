"""逐次查看脚本自行记录的测量、缺测与标记，并跳转至同段的物理回放。"""
from bisect import bisect_left
from math import isfinite
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .experiment_signals import export


class Samples(C.QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.rows=[]
        self.unit=""

    def set_rows(self,rows,unit):
        self.beginResetModel()
        self.rows=rows
        self.unit=unit
        self.endResetModel()

    def rowCount(self,parent=C.QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self,parent=C.QModelIndex()):
        return 0 if parent.isValid() else 3

    def headerData(self,section,orientation,role):
        if role==C.Qt.ItemDataRole.DisplayRole and orientation==C.Qt.Orientation.Horizontal:
            return ("仿真秒","类型","测量值"+(f" / {self.unit}" if self.unit else ""))[section]

    def data(self,index,role):
        if not index.isValid() or role!=C.Qt.ItemDataRole.DisplayRole:
            return None
        t,_,kind,value=self.rows[index.row()]
        return (f"{t:.6f}","标记" if kind=="marker" else "采样",
                value if kind=="marker" else ("缺测" if value is None else f"{value:.8g}"))[index.column()]


class SignalPlot(W.QWidget):
    picked=C.Signal(int)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(250,120)
        self.setAccessibleName("脚本测量散点图，可在下方数据表用方向键逐项查看")
        self.rows,self.times=[],[]
        self.selected=-1
        self.cached=None

    def set_rows(self,rows):
        self.rows=rows
        self.times=[r[0] for r in rows]
        self.selected=-1
        self.cached=None
        self.update()

    def resizeEvent(self,event):
        self.cached=None
        super().resizeEvent(event)

    def area(self):
        return C.QRectF(76,16,max(1,self.width()-91),max(1,self.height()-47))

    def xpos(self,t):
        rect=self.area()
        return rect.left()+rect.width()*(t-self.times[0])/max(1e-12,self.times[-1]-self.times[0])

    def draw_static(self,p):
        p.fillRect(self.rect(),G.QColor("#132731"))
        rect=self.area()
        p.setPen(G.QColor("#759096"))
        p.drawRect(rect)
        if not self.rows:
            return
        p.drawText(C.QPointF(rect.left(),rect.bottom()+19),f"{self.times[0]:.3f} s")
        p.drawText(C.QRectF(rect.right()-80,rect.bottom()+3,80,24),C.Qt.AlignmentFlag.AlignRight,
                   f"{self.times[-1]:.3f} s")
        values=[r[3] for r in self.rows if r[2]=="measurement" and r[3] is not None]
        low,high=(min(values),max(values)) if values else (0.,1.)
        span=high-low
        def ordinate(v):
            if high==low:
                return rect.center().y()
            ratio=(v-low)/span if isfinite(span) else (v*.5-low*.5)/(high*.5-low*.5)
            return rect.bottom()-max(0.,min(1.,ratio))*rect.height()
        p.drawText(C.QPointF(4,rect.top()+10),f"{high:.5g}")
        if high!=low:
            p.drawText(C.QPointF(4,rect.bottom()),f"{low:.5g}")
        columns={}
        markers,gaps=set(),set()
        for t,_,kind,v in self.rows:
            x=round(self.xpos(t))
            if kind=="marker":
                markers.add(x)
            elif v is None:
                gaps.add(x)
            else:
                y=ordinate(v)
                a,b=columns.get(x,(y,y))
                columns[x]=(min(a,y),max(b,y))
        p.setPen(G.QPen(G.QColor("#b39b61"),1,C.Qt.PenStyle.DotLine))
        for x in markers:
            p.drawLine(C.QPointF(x,rect.top()),C.QPointF(x,rect.bottom()))
        p.setPen(G.QPen(G.QColor("#e9a26c"),2))
        for x in gaps:
            p.drawLine(C.QPointF(x-2,rect.bottom()-4),C.QPointF(x+2,rect.bottom()))
            p.drawLine(C.QPointF(x+2,rect.bottom()-4),C.QPointF(x-2,rect.bottom()))
        p.setPen(G.QPen(G.QColor("#78d5df"),3,C.Qt.PenStyle.SolidLine,C.Qt.PenCapStyle.RoundCap))
        for x,(a,b) in columns.items():
            p.drawLine(C.QPointF(x,a),C.QPointF(x,b+.01))

    def paintEvent(self,event):
        if self.cached is None:
            self.cached=G.QPixmap(self.size()*self.devicePixelRatioF())
            self.cached.setDevicePixelRatio(self.devicePixelRatioF())
            painter=G.QPainter(self.cached)
            try:
                self.draw_static(painter)
            finally:
                painter.end()
        p=G.QPainter(self)
        p.drawPixmap(0,0,self.cached)
        if 0<=self.selected<len(self.times):
            x=self.xpos(self.times[self.selected])
            p.setPen(G.QPen(G.QColor("#f4f5ea"),1))
            p.drawLine(C.QPointF(x,self.area().top()),C.QPointF(x,self.area().bottom()))
        p.end()

    def mousePressEvent(self,event):
        if self.times and self.area().contains(event.position()):
            t=self.times[0]+(event.position().x()-self.area().left())/self.area().width()*(self.times[-1]-self.times[0])
            i=min(bisect_left(self.times,t),len(self.times)-1)
            if i and abs(self.times[i-1]-t)<=abs(self.times[i]-t):
                i-=1
            self.picked.emit(i)


class ScriptSignals(W.QDialog):
    def __init__(self,owner):
        super().__init__(owner)
        self.owner=owner
        self.log=Path(owner.path)
        self.segments=owner.segments
        self.setWindowTitle("脚本测量与标记")
        area=self.screen().availableGeometry()
        self.resize(min(710,area.width()-28),min(550,area.height()-50))
        layout=W.QVBoxLayout(self)
        row=W.QHBoxLayout()
        self.section,self.channel=W.QComboBox(),W.QComboBox()
        for i,s in enumerate(self.segments):
            if s.measurements or s.markers:
                self.section.addItem(f"第 {i+1} 段",i)
        for c in (self.section,self.channel):
            row.addWidget(c,1)
        layout.addLayout(row)
        self.summary=W.QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.plot=SignalPlot()
        layout.addWidget(self.plot,2)
        self.model=Samples()
        self.table=W.QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(W.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table,1)
        bottom=W.QHBoxLayout()
        self.replay=W.QPushButton("在三维中查看")
        self.replay.clicked.connect(self.open_pose)
        bottom.addWidget(self.replay)
        write=W.QPushButton("导出所有段 CSV…")
        write.clicked.connect(self.choose_csv)
        bottom.addWidget(write)
        layout.addLayout(bottom)
        self.section.currentIndexChanged.connect(self.select_section)
        self.channel.currentIndexChanged.connect(self.select_channel)
        self.plot.picked.connect(self.table.selectRow)
        self.table.selectionModel().currentRowChanged.connect(self.select_row)
        self.select_section()

    def select_section(self):
        section=self.segments[self.section.currentData()]
        self.channel.blockSignals(True)
        self.channel.clear()
        for name,record in section.measurements.items():
            unit=record["unit"]
            self.channel.addItem(f"{name} / {unit}" if unit else name,name)
        if not section.measurements:
            self.channel.addItem("事件标记",None)
        self.channel.blockSignals(False)
        self.select_channel()

    def select_channel(self):
        section=self.segments[self.section.currentData()]
        record=section.measurements.get(self.channel.currentData(),{"samples":[],"unit":""})
        rows=[(t,order,"measurement",v) for t,v,order in record["samples"]]
        valid=sum(v is not None for _,v,_ in record["samples"])
        self.summary.setText(f"{valid} 个有效测量  ·  {len(rows)-valid} 个缺测  ·  {len(section.markers)} 个事件标记")
        rows.extend((t,order,"marker",name) for t,name,order in section.markers)
        rows.sort()
        self.plot.set_rows(rows)
        self.model.set_rows(rows,record["unit"])
        self.table.selectRow(0)
        self.select_row()

    def selected_pose(self):
        section=self.segments[self.section.currentData()]
        i=self.table.currentIndex().row()
        if i<0 or not section.samples or not self.plot.rows:
            return None
        first,last=section.samples[0],section.samples[-1]
        stamp=self.plot.rows[i][0]
        which=first.get("motion_segment")
        if which is not None and first["time"]<=stamp<=last["time"]:
            return which,stamp

    def select_row(self,*_):
        self.plot.selected=self.table.currentIndex().row()
        self.plot.update()
        self.replay.setEnabled(not self.owner.replay_reason and self.selected_pose() is not None)

    def open_pose(self):
        pose=self.selected_pose()
        if pose:
            self.owner.replay_at(self.log,*pose)

    def choose_csv(self):
        file,_=W.QFileDialog.getSaveFileName(self,"导出脚本测量",str(self.log.with_suffix(".measurements.csv")),"CSV (*.csv)")
        if file:
            try:
                export(file,self.segments)
            except OSError as exc:
                W.QMessageBox.warning(self,"无法保存测量",str(exc))
