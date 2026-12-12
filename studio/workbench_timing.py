"""从当前驱动起点预览路点的指令限速和每段到达时间。"""
from math import degrees, radians

from PySide6 import QtCore as C, QtWidgets as W

from .motion_timing import timed_segments, urdf_speed_hints, validate_limits


def readonly(value):
    item=W.QTableWidgetItem(str(value))
    item.setFlags(item.flags() & ~C.Qt.ItemFlag.ItemIsEditable)
    return item


class TimingDialog(W.QDialog):
    def __init__(self,window):
        super().__init__(window)
        self.setWindowTitle("路点速度与加速度")
        self.resize(650,510)
        self.names=window.names
        self.model=window.model
        self.start=window.start_pose.copy()
        self.points=window.plan().points if window.table.rowCount() else []
        self.limits={}
        self.hints=urdf_speed_hints(window.session)
        layout=W.QVBoxLayout(self)
        note=W.QLabel("输入目标曲线的上限，留空表示该轴不限。实际到达时间会按当前驱动起点重算。")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.axes=W.QTableWidget(len(self.names),4)
        self.axes.setHorizontalHeaderLabels(["主动轴","速度上限","加速度上限","模型声明速度"])
        self.axes.horizontalHeader().setSectionResizeMode(W.QHeaderView.Stretch)
        layout.addWidget(self.axes,2)
        for i,name in enumerate(self.names):
            hinge=self.model["drives"][name][0]=="hinge"
            unit="°" if hinge else "mm"
            self.axes.setItem(i,0,readonly(f"{name} ({unit})"))
            for k,key in enumerate(("speed","acceleration"),1):
                value=window.limits.get(name,{}).get(key)
                item=W.QTableWidgetItem(self.shown(name,value))
                item.setToolTip(unit+("/s" if k==1 else "/s²"))
                # 工程单位的显示经过舍入；保留从文件读入且未编辑的 SI 原值。
                item.setData(C.Qt.UserRole,(item.text(),value))
                self.axes.setItem(i,k,item)
            self.axes.setItem(i,3,readonly(self.shown(name,self.hints.get(name)) or "—"))
        buttons=W.QHBoxLayout()
        layout.addLayout(buttons)
        self.use_model=W.QPushButton("采用模型声明速度")
        self.use_model.setEnabled(bool(self.hints))
        self.use_model.clicked.connect(self.adopt)
        buttons.addWidget(self.use_model)
        clear=W.QPushButton("清除限制")
        clear.clicked.connect(self.clear)
        buttons.addWidget(clear)
        buttons.addStretch()
        self.preview=W.QTableWidget(0,4)
        self.preview.setHorizontalHeaderLabels(["原时长 (s)","新时长 (s)","到达 (s)","延长原因"])
        self.preview.horizontalHeader().setSectionResizeMode(W.QHeaderView.Stretch)
        layout.addWidget(self.preview,2)
        self.message=W.QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.actions=W.QDialogButtonBox(W.QDialogButtonBox.Ok|W.QDialogButtonBox.Cancel)
        self.actions.accepted.connect(self.accept)
        self.actions.rejected.connect(self.reject)
        layout.addWidget(self.actions)
        self.axes.itemChanged.connect(self.update_preview)
        self.update_preview()

    def shown(self,name,n):
        if n is None:
            return ""
        value=degrees(n) if self.model["drives"][name][0]=="hinge" else n*1000
        return f"{value:.10g}"

    def adopt(self):
        with C.QSignalBlocker(self.axes):
            for i,name in enumerate(self.names):
                if name in self.hints:
                    item=self.axes.item(i,1)
                    item.setText(self.shown(name,self.hints[name]))
                    item.setData(C.Qt.UserRole,(item.text(),self.hints[name]))
        self.update_preview()

    def clear(self):
        with C.QSignalBlocker(self.axes):
            for i in range(self.axes.rowCount()):
                for k in (1,2):
                    self.axes.item(i,k).setText("")
        self.update_preview()

    def update_preview(self,*_):
        confirm=self.actions.button(W.QDialogButtonBox.Ok)
        try:
            limits={}
            for i,name in enumerate(self.names):
                for col,key in enumerate(("speed","acceleration"),1):
                    item=self.axes.item(i,col)
                    raw=item.text().strip()
                    if not raw:
                        continue
                    label,original=item.data(C.Qt.UserRole)
                    try:
                        n=original if raw==label else (radians(float(raw)) if self.model["drives"][name][0]=="hinge" else float(raw)/1000)
                    except ValueError as exc:
                        raise ValueError(f"{name} 的上限需要输入数值") from exc
                    limits.setdefault(name,{})[key]=n
            validate_limits(limits,self.names)
            times=[0.,*(t for t,_ in self.points)]
            poses=[self.start,*(p for _,p in self.points)]
            if limits:
                segments=timed_segments(times,poses,limits,self.model["timestep"])
            else:
                segments=[dict(original=b-a,duration=b-a,end=b,binding="") for a,b in zip(times,times[1:])]
            self.preview.setRowCount(len(segments))
            for i,s in enumerate(segments):
                reason=s["binding"] or ("物理步对齐" if s["duration"]>s["original"]+1e-10 else "—")
                for col,v in enumerate((f"{s['original']:.6g}",f"{s['duration']:.6g}",f"{s['end']:.6g}",reason)):
                    self.preview.setItem(i,col,readonly(v))
            self.limits=limits
            self.message.setText(f"总时长 {times[-1]:.5g} → {segments[-1]['end']:.5g} 仿真秒" if segments
                                 else "记录路点后可预览各段时长。")
            confirm.setEnabled(True)
        except (TypeError,ValueError,OverflowError) as exc:
            self.preview.setRowCount(0)
            self.message.setText(str(exc))
            confirm.setEnabled(False)
