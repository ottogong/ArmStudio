"""在运行记录的原始采样时刻查看多点接触压力和相对切向运动。"""
from pathlib import Path
import re
from threading import Event
from types import SimpleNamespace

from PySide6 import QtCore as C, QtWidgets as W

from .contact_analysis import analyze, export_csv, geometry_names, read_log
from .workbench_compare_plot import ComparisonPlot

DEMO = Path(__file__).resolve().parents[1]/"assets/motion/r2-grip/contact-transfer.jsonl"
FIELDS = {"法向压力和":("normal_n","N"),"切向力大小之和":("tangent_sum_n","N"),
          "负载加权切速":("slip_speed_mm_s","mm/s"),"本次接触滑移估计":("slip_path_mm","mm"),
          "目标中心净位移":("displacement_mm","mm"),"检测点数":("points","点")}


class _Task(C.QThread):
    def __init__(self,fn,parent):
        super().__init__(parent)
        self.fn,self.cancelled = fn,Event()
        self.value,self.error = None,""

    def run(self):
        try:
            self.value = self.fn(self.cancelled)
        except InterruptedError:
            pass
        except Exception as exc:
            self.error = str(exc)


def names(text):
    return tuple(n.strip() for n in re.split("[,，;；]",text) if n.strip())


def fmt(value):
    return "—" if value is None else f"{value:.5g}"


class ContactWindow(W.QMainWindow):
    def __init__(self,project,parent):
        super().__init__(parent)
        self.project,self.path,self.report,self.active = project,None,None,None
        self.sections,self.threads = [],set()
        self.setWindowTitle("接触力与滑移 · ArmStudio")
        self.resize(875,615)
        body=W.QWidget()
        self.setCentralWidget(body)
        layout=W.QVBoxLayout(body)
        row=W.QHBoxLayout()
        layout.addLayout(row)
        for title,fn in (("打开运行…",self.choose),("R2 双指夹运",lambda:self.load(DEMO))):
            btn=W.QPushButton(title)
            btn.clicked.connect(fn)
            row.addWidget(btn)
        self.segment=W.QComboBox()
        self.segment.currentIndexChanged.connect(self.select_segment)
        row.addWidget(self.segment,1)
        self.save=W.QPushButton("导出 CSV…")
        self.save.clicked.connect(self.export)
        row.addWidget(self.save)
        self.save.setEnabled(False)
        self.pose=W.QPushButton("定位三维")
        self.pose.clicked.connect(self.replay)
        row.addWidget(self.pose)
        self.pose.setEnabled(False)
        form=W.QGridLayout()
        layout.addLayout(form)
        self.target,self.left,self.right=(W.QComboBox() for _ in range(3))
        for i,(label,box) in enumerate((("目标几何",self.target),("A 组 · 蓝",self.left),("B 组 · 橙",self.right))):
            box.setEditable(True)
            box.setInsertPolicy(W.QComboBox.InsertPolicy.NoInsert)
            box.setMinimumContentsLength(6)
            box.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            form.addWidget(W.QLabel(label),0,i)
            form.addWidget(box,1,i)
            box.currentTextChanged.connect(self.clear_report)
        self.apply=W.QPushButton("应用分组")
        self.apply.clicked.connect(self.calculate)
        form.addWidget(self.apply,1,3)
        self.left.setToolTip("多项用逗号分隔")
        self.right.setToolTip("多项用逗号分隔，可留空")
        line=W.QHBoxLayout()
        layout.addLayout(line)
        self.field=W.QComboBox()
        self.field.addItems(FIELDS)
        self.field.currentIndexChanged.connect(self.chart)
        line.addWidget(self.field)
        self.legend=W.QLabel()
        line.addWidget(self.legend,1)
        self.plot=ComparisonPlot()
        self.plot.selected.connect(self.pick)
        layout.addWidget(self.plot,1)
        self.slider=W.QSlider(C.Qt.Orientation.Horizontal)
        self.slider.valueChanged.connect(self.inspect)
        layout.addWidget(self.slider)
        self.summary=W.QLabel()
        self.summary.setTextFormat(C.Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.status=W.QLabel("打开含接触列表的仿真记录。")
        self.status.setTextFormat(C.Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def clear_report(self,*_):
        if self.active:
            self.active.cancelled.set()
            self.active=None
        self.report=None
        self.save.setEnabled(False)
        self.pose.setEnabled(False)
        self.plot.display(None,"feedback")
        self.legend.clear()
        self.summary.clear()

    def task(self,fn,finish):
        if self.active:
            self.active.cancelled.set()
        task=_Task(fn,self)
        self.active=task
        self.threads.add(task)
        def done():
            self.threads.discard(task)
            task.deleteLater()
            if self.active is task:
                self.active=None
                if task.error:
                    self.status.setText(task.error)
                elif task.value is not None:
                    finish(task.value)
        task.finished.connect(done)
        task.start()

    def choose(self):
        path,_=W.QFileDialog.getOpenFileName(self,"选择仿真记录",str(self.project.root/"runs"),"运行记录 (*.jsonl)")
        if path:
            self.load(path)

    def load(self,path):
        self.clear_report()
        self.sections=[]
        self.segment.clear()
        self.status.setText("正在读取原始接触观测…")
        path=Path(path)
        def loaded(sections):
            self.path,self.sections=path,sections
            with C.QSignalBlocker(self.segment):
                for i,s in enumerate(sections):
                    if s.samples:
                        self.segment.addItem(f"段 {i+1} · {s.samples[0]['time']:.3f}–{s.samples[-1]['time']:.3f} s",i)
                self.segment.setCurrentIndex(self.segment.count()-1)
            self.select_segment()
        self.task(lambda stop:read_log(path,stop),loaded)

    def select_segment(self,*_):
        self.clear_report()
        index=self.segment.currentData()
        if index is None or not self.sections:
            return
        geoms=geometry_names(self.sections[index])
        candidates=list(geoms)
        defaults=[]
        for preferred,box in zip(("cube","left_pad","right_pad"),(self.target,self.left,self.right)):
            selected=preferred if preferred in candidates else candidates[0] if candidates else ""
            if selected:
                candidates.remove(selected)
            box.clear()
            box.addItems(["",*geoms])
            box.setCurrentText(selected)
            defaults.append(selected)
        if defaults[0] and defaults[1]:
            self.calculate()
        else:
            self.status.setText("此段没有足够的已观察几何，可手动填写目标和分组后查看零接触。")

    def calculate(self):
        self.clear_report()
        index=self.segment.currentData()
        if index is None:
            return
        target=self.target.currentText().strip()
        left,right=names(self.left.currentText()),names(self.right.currentText())
        section=self.sections[index]
        def done(report):
            self.report=report
            self.slider.setRange(0,len(report.points)-1)
            self.save.setEnabled(True)
            self.status.setText(f"{self.path.name} · {len(report.points)} 个原始仿真采样。 "+report.note)
            self.chart()
        self.task(lambda stop:analyze(section,target,left,right,stop),done)

    def chart(self,*_):
        r=self.report
        if not r:
            return
        field,unit=FIELDS[self.field.currentText()]
        chart=[]
        self.chart_to_sample=[]
        self.sample_to_chart=[]
        prev=None
        for i,p in enumerate(r.points):
            if prev is not None and p["t"]-prev>r.gap+1e-12:
                chart.append(dict(t=(p["t"]+prev)/2,a={"feedback":None},b={"feedback":None}))
                self.chart_to_sample.append(i-1)
            values=([p["displacement_mm"],None] if field=="displacement_mm" else [s[field] for s in p["sides"]])
            chart.append(dict(t=p["t"],a={"feedback":values[0]},b={"feedback":values[1]}))
            self.sample_to_chart.append(len(chart)-1)
            self.chart_to_sample.append(i)
            prev=p["t"]
        self.legend.setText("目标 · "+r.target if field=="displacement_mm" else
                             "A 蓝 · "+", ".join(r.groups[0])+"       B 橙 · "+(", ".join(r.groups[1]) or "未选"))
        self.plot.display(SimpleNamespace(points=chart,unit=unit),"feedback")
        self.inspect(self.slider.value())

    def pick(self,index):
        if self.report:
            self.slider.setValue(self.chart_to_sample[index])

    def inspect(self,index):
        if not self.report or not 0<=index<len(self.report.points) or not hasattr(self,"sample_to_chart"):
            return
        p=self.report.points[index]
        section=self.sections[self.segment.currentData()]
        self.pose.setEnabled(not section.replay_reason and "motion_segment" in section.samples[index])
        self.pose.setToolTip(section.replay_reason or "打开此条原始采样对应的归档姿态")
        if index<len(self.sample_to_chart):
            self.plot.select(self.sample_to_chart[index])
        both={True:"两组均有正压力",False:"未同时受压",None:"双侧受力未知"}
        lines=[f"{p['t']:.3f} s · {both[p['bilateral']]} · 目标中心净位移 {fmt(p['displacement_mm'])} mm"]
        for name,s in zip("AB",p["sides"]):
            lines.append(f"{name}   接触点 {fmt(s['points'])}，正压力点 {fmt(s['loaded_points'])}，"
                         f"法向 {fmt(s['normal_n'])} N，切向速率 {fmt(s['slip_speed_mm_s'])} mm/s，"
                         f"本次接触滑移估计 {fmt(s['slip_path_mm'])} mm")
        self.summary.setText("\n".join(lines))

    def replay(self):
        if self.report and self.pose.isEnabled():
            index=self.slider.value()
            raw=self.sections[self.segment.currentData()].samples[index]
            self.parent().replay_at(self.path,raw["motion_segment"],raw["time"])

    def export(self):
        if self.report:
            path,_=W.QFileDialog.getSaveFileName(self,"导出原始接触采样",str(self.project.root/"接触力.csv"),"CSV (*.csv)")
            if path:
                try:
                    export_csv(path,self.report,self.path,self.segment.currentData())
                    self.status.setText("已导出 · "+path)
                except OSError as exc:
                    self.status.setText(str(exc))

    def closeEvent(self,event):
        for task in self.threads:
            task.cancelled.set()
        if any(not t.wait(1200) for t in self.threads):
            self.status.setText("正在停止读取接触采样")
            event.ignore()
            return
        super().closeEvent(event)
