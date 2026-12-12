"""从同一个复位段读取实际驱动力、功率和物理步累积的机械功。"""
import csv
from math import isfinite
from pathlib import Path
from statistics import median
from types import SimpleNamespace

from PySide6 import QtCore as C, QtWidgets as W

from .workbench_compare_plot import ComparisonPlot


CHANNELS = {
    "关节与执行器输出": ("joint_effort","actuator_effort","关节实际输出","执行器输出"),
    "机械功率": ("power_w",None,"关节机械功率",None),
    "累计机械功": ("positive_work_j","negative_work_j","正功","负功"),
    "触限累计时间": ("limit_seconds",None,"达到任一配置力限",None),
}
FIELDS = ("actuator_effort","joint_effort","velocity","power_w","positive_work_j","negative_work_j",
          "peak_abs_effort","limit_seconds","actuator_edge","joint_edge")


def readings(section,joint):
    rows=[]
    for sample in section.samples:
        j=sample["joints"].get(joint,{})
        d=j.get("drive") or {}
        row={k:d.get(k) for k in FIELDS}
        row.update(t=sample["time"], velocity=j.get("velocity"),unit=d.get("unit"),
                   actuator_limits=d.get("actuator_limits"),joint_limits=d.get("joint_limits"),
                   motion_segment=sample.get("motion_segment"))
        rows.append(row)
    return rows


def _fmt(number):
    return f"{number:.5g}" if isinstance(number,(float,int)) and isfinite(number) else "—"


class DriveWindow(W.QDialog):
    def __init__(self,parent):
        super().__init__(parent)
        self.setWindowTitle("驱动负载 · ArmStudio")
        self.resize(830,565)
        self.setMinimumSize(395,330)
        self.rows=[]
        layout=W.QVBoxLayout(self)
        self.source=W.QLabel()
        self.source.setWordWrap(True)
        layout.addWidget(self.source)
        top=W.QHBoxLayout()
        layout.addLayout(top)
        self.sections=W.QComboBox()
        self.joints=W.QComboBox()
        self.channel=W.QComboBox()
        self.channel.addItems(CHANNELS)
        for label,widget in (("复位段",self.sections),("关节",self.joints),("信号",self.channel)):
            widget.setAccessibleName(label)
            top.addWidget(widget,1)
        self.legend=W.QLabel()
        self.legend.setWordWrap(True)
        layout.addWidget(self.legend)
        self.plot=ComparisonPlot()
        layout.addWidget(self.plot,1)
        self.slider=W.QSlider(C.Qt.Orientation.Horizontal)
        self.slider.setAccessibleName("驱动负载采样")
        layout.addWidget(self.slider)
        self.readout=W.QLabel()
        self.readout.setWordWrap(True)
        layout.addWidget(self.readout)
        bottom=W.QHBoxLayout()
        layout.addLayout(bottom)
        self.pose=W.QPushButton("查看此刻三维姿态")
        self.csv=W.QPushButton("导出本关节 CSV…")
        bottom.addStretch(1)
        bottom.addWidget(self.pose)
        bottom.addWidget(self.csv)
        self.sections.currentIndexChanged.connect(self._section)
        self.joints.currentIndexChanged.connect(self._joint)
        self.channel.currentIndexChanged.connect(self._chart)
        self.slider.valueChanged.connect(self._inspect)
        self.plot.selected.connect(self._pick)
        self.pose.clicked.connect(self._replay)
        self.csv.clicked.connect(self._save)

    def bind(self,path,sections,reason,section,joint,index=0):
        self.path=path
        self.data=sections
        self.reason=reason
        self.source.setText(path.name if path else "请在运行分析中打开运行记录")
        with C.QSignalBlocker(self.sections):
            self.sections.clear()
            for i,item in enumerate(sections):
                self.sections.addItem(f"第 {i+1} 段 · {len(item.samples)} 次采样")
            self.sections.setCurrentIndex(section)
        self._section(preferred=joint)
        self.slider.setValue(min(index or 0,len(self.rows)-1))

    def _section(self,*_,preferred=None):
        k=self.sections.currentIndex()
        data=self.data[k] if k>=0 else None
        names=dict.fromkeys(name for sample in data.samples for name,j in sample["joints"].items()
                            if isinstance(j.get("drive"),dict)) if data else {}
        with C.QSignalBlocker(self.joints):
            self.joints.clear()
            self.joints.addItems(list(names))
            if preferred in names:
                self.joints.setCurrentText(preferred)
        self._joint()

    def _joint(self,*_):
        joint=self.joints.currentText()
        self.rows=readings(self.data[self.sections.currentIndex()],joint) if joint else []
        self._chart()

    def _chart(self,*_):
        rows=self.rows
        left,right,a,b=CHANNELS[self.channel.currentText()]
        self.legend.setText(f"蓝 · {a}" + (f"      橙 · {b}" if b else ""))
        self.csv.setEnabled(bool(rows))
        self.slider.setEnabled(bool(rows))
        self.plot_to_row=[]
        self.row_to_plot=[]
        self.slider.setRange(0,max(0,len(rows)-1))
        if not rows:
            self.plot.setVisible(False)
            self.pose.setEnabled(False)
            self.readout.setText("此段没有保存驱动负载。选择含主动关节的新记录，或在工程中按 F5 重新采集。")
            return
        dt=[y["t"]-x["t"] for x,y in zip(rows,rows[1:]) if y["t"]>x["t"]]
        gap=3*median(dt) if dt else float("inf")
        points=[]
        for i,row in enumerate(rows):
            if i and row["t"]-rows[i-1]["t"]>gap+1e-10:
                points.append(dict(t=(rows[i-1]["t"]+row["t"])/2,a={"feedback":None},b={"feedback":None}))
                self.plot_to_row.append(i-1)
            self.row_to_plot.append(len(points))
            points.append(dict(t=row["t"],a={"feedback":row[left]},b={"feedback":row.get(right)}))
            self.plot_to_row.append(i)
        unit={"limit_seconds":"s","positive_work_j":"J","power_w":"W"}.get(left)
        unit=unit or next((r["unit"] for r in rows if r["unit"]),"")
        self.plot.setVisible(True)
        self.plot.display(SimpleNamespace(points=points,unit=unit),"feedback")
        self._inspect(self.slider.value())

    def _pick(self,index):
        if 0<=index<len(self.plot_to_row):
            self.slider.setValue(self.plot_to_row[index])

    def _inspect(self,index):
        if not 0<=index<len(self.row_to_plot):
            return
        self.plot.select(self.row_to_plot[index])
        row=self.rows[index]
        unit=row["unit"] or ""
        def limits(name):
            pair=row[name]
            return f"[{_fmt(pair[0])}, {_fmt(pair[1])}]" if pair else "未设置"
        edge={"lower":"下限","upper":"上限",None:"—"}
        self.readout.setText(
            f"{row['t']:.3f} s    关节输出 {_fmt(row['joint_effort'])} {unit}    "
            f"功率 {_fmt(row['power_w'])} W    复位后输出峰值 {_fmt(row['peak_abs_effort'])} {unit}\n"
            f"执行器限幅 {limits('actuator_limits')} {unit} · {edge.get(row['actuator_edge'],'—')}    "
            f"关节限幅 {limits('joint_limits')} {unit} · {edge.get(row['joint_edge'],'—')}\n"
            f"累计正功 {_fmt(row['positive_work_j'])} J    负功 {_fmt(row['negative_work_j'])} J    "
            f"触限累计 {_fmt(row['limit_seconds'])} s")
        self.pose.setEnabled(row["motion_segment"] is not None and not self.reason)

    def _replay(self):
        row=self.rows[self.slider.value()]
        self.parent().replay_at(self.path,row["motion_segment"],row["t"])

    def _save(self):
        path,_=W.QFileDialog.getSaveFileName(self,"保存驱动负载",str(self.path.with_name("驱动负载.csv")),"CSV (*.csv)")
        if path:
            try:
                self.export_csv(path)
            except (OSError,ValueError) as exc:
                W.QMessageBox.warning(self,"保存 CSV",str(exc))

    def export_csv(self,path):
        fields=("time_s","joint","effort_unit","velocity_unit",*FIELDS,
                "actuator_min","actuator_max","joint_min","joint_max")
        with Path(path).open("w",encoding="utf-8-sig",newline="") as stream:
            writer=csv.DictWriter(stream,fieldnames=fields)
            writer.writeheader()
            for row in self.rows:
                drive={k:row[k] for k in FIELDS}
                for key in ("actuator","joint"):
                    lo,hi=row[key+"_limits"] or (None,None)
                    drive[key+"_min"],drive[key+"_max"]=lo,hi
                speed_unit={"N·m":"rad/s","N":"m/s"}.get(row["unit"])
                writer.writerow(dict(time_s=row["t"],joint=self.joints.currentText(),effort_unit=row["unit"],
                                     velocity_unit=speed_unit,**drive))
