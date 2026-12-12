"""普通工程脚本的单参数实验，结果可交给已有的运行与双轨对照窗口。"""
from pathlib import Path
import re
from threading import Event

from PySide6 import QtCore as C, QtWidgets as W

from .control import Session
from .parameter_sweep import _parameters, read_experiment, run_sweep
from .project import Project
from .sweep_measurements import channel_hints,export as export_measurements

DEMO = Path(__file__).resolve().parents[1]/"assets/experiments/bench-push/manifest.json"
STATES = dict(running="运行中",pending="待运行",success="完成",failed="失败",cancelled="已取消",
              skipped="未运行",completed="完成",completed_with_errors="结束，含失败试次")


class SweepTask(C.QThread):
    update = C.Signal(object,object)

    def __init__(self,project,arguments,parent,channel=None):
        super().__init__(parent)
        self.project, self.arguments = project,arguments
        self.stop = Event()
        self.channel=channel
        self.path, self.error = None,""

    def run(self):
        try:
            self.path = run_sweep(self.project,*self.arguments,measurement=self.channel,stop=self.stop,notify=self.update.emit)
        except (ValueError,OSError,InterruptedError,RuntimeError) as exc:
            self.error = str(exc)


class SweepWindow(W.QMainWindow):
    def __init__(self,project,parent):
        super().__init__(parent)
        self.project = Project.open(project.root)
        with Session(self.project) as arm:
            self.choices = _parameters(arm)
            self.joints = [n for n,joint in arm.joints().items() if joint["target"] is not None]
        self.task = self.path = self.result = None
        self.close_pending = False
        self.setWindowTitle("参数扫描 · "+project.data["name"])
        self.resize(850,585)
        body = W.QWidget()
        self.setCentralWidget(body)
        layout = W.QVBoxLayout(body)
        grid = W.QGridLayout()
        layout.addLayout(grid)
        self.script = W.QComboBox()
        for path in self.project.data["scripts"]:
            self.script.addItem(path,path)
        self.pick_script = W.QPushButton("选择工程内 .py…")
        self.pick_script.clicked.connect(self.choose_script)
        self.parameter = W.QComboBox()
        for key,param in self.choices.items():
            self.parameter.addItem(param.title,key)
        self.metric_box = W.QComboBox()
        self.metric_box.addItems(self.joints)
        self.use_measure=W.QCheckBox("另统计脚本测量")
        self.channel=W.QComboBox()
        self.channel.setEditable(True)
        self.channel.lineEdit().setPlaceholderText("选择或输入 arm.measure 的通道名")
        self.channel.setEnabled(False)
        self.use_measure.toggled.connect(self.channel.setEnabled)
        self.script.currentIndexChanged.connect(self.channel_choices)
        self.values = W.QLineEdit()
        self.values.setPlaceholderText("至少两个值，用空格或逗号分隔")
        self.unit = W.QLabel()
        for row,title,widget in ((0,"工程脚本",self.script),(1,"扫描参数",self.parameter),
                                 (2,"试次数值",self.values),(3,"跟踪误差关节",self.metric_box)):
            grid.addWidget(W.QLabel(title),row,0)
            grid.addWidget(widget,row,1)
        grid.addWidget(self.unit,2,2)
        grid.addWidget(self.pick_script,0,2)
        grid.addWidget(self.use_measure,4,0)
        grid.addWidget(self.channel,4,1,1,2)
        self.channel_choices()
        self.parameter.currentIndexChanged.connect(self.hint)
        self.hint()
        actions = W.QHBoxLayout()
        layout.addLayout(actions)
        self.start = W.QPushButton("开始扫描")
        self.stop = W.QPushButton("取消实验")
        self.open = W.QPushButton("打开实验…")
        self.demo = W.QPushButton("推块增益样例")
        for w,f in ((self.start,self.begin),(self.stop,self.cancel),(self.open,self.choose),
                    (self.demo,lambda:self.show_result(DEMO))):
            w.clicked.connect(f)
            actions.addWidget(w)
        self.stop.setEnabled(False)
        self.use_measure.toggled.connect(self.can_start)
        self.can_start()
        self.description = W.QLabel("每个值独立运行已保存的脚本和工程快照。")
        self.description.setTextFormat(C.Qt.TextFormat.PlainText)
        self.description.setWordWrap(True)
        layout.addWidget(self.description)
        self.table = W.QTableWidget(0,8)
        self.segment_bar=W.QWidget()
        bar=W.QHBoxLayout(self.segment_bar)
        bar.setContentsMargins(0,0,0,0)
        self.result_kind=W.QComboBox()
        self.result_kind.currentIndexChanged.connect(self.change_segment)
        bar.addWidget(self.result_kind)
        bar.addWidget(W.QLabel("汇总复位段"))
        self.segment_choice=W.QComboBox()
        self.segment_choice.currentIndexChanged.connect(self.change_segment)
        bar.addWidget(self.segment_choice)
        bar.addStretch()
        self.csv_button=W.QPushButton("导出逐段指标 CSV…")
        self.csv_button.clicked.connect(self.save_summary)
        bar.addWidget(self.csv_button)
        layout.addWidget(self.segment_bar)
        self.segment_bar.hide()
        self.table.setHorizontalHeaderLabels(["试次","参数值","状态","样本数","RMS","峰值","终点误差","结束时刻 s"])
        self.table.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(W.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.itemSelectionChanged.connect(self.selection)
        layout.addWidget(self.table,1)
        bottom = W.QHBoxLayout()
        layout.addLayout(bottom)
        self.single = W.QPushButton("查看所选记录")
        self.pair = W.QPushButton("对照所选两次")
        self.single.clicked.connect(self.analyze)
        self.pair.clicked.connect(self.compare)
        bottom.addWidget(self.single)
        bottom.addWidget(self.pair)
        self.details = W.QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(90)
        self.details.setPlaceholderText("选中一行查看状态与方块位移。按 Ctrl 再选一行进入对照。")
        layout.addWidget(self.details)
        self.selection()

    def choose_script(self):
        filename,_ = W.QFileDialog.getOpenFileName(self,"选择工程脚本",str(self.project.root),"Python (*.py)")
        if not filename:
            return
        try:
            rel = Path(filename).resolve().relative_to(self.project.root.resolve()).as_posix()
        except ValueError:
            self.description.setText("所选脚本位于工程外；扫描使用当前工程的输入快照")
            return
        i = self.script.findData(rel)
        if i < 0:
            self.script.addItem(rel,rel)
            i = self.script.count()-1
        self.script.setCurrentIndex(i)
        self.can_start()

    def can_start(self):
        self.start.setEnabled(not self.task and bool(self.choices and self.script.count()
                              and (self.joints or self.use_measure.isChecked())))

    def channel_choices(self):
        self.channel.clear()
        path=self.script.currentData()
        found=set(channel_hints(self.project.root/path)) if path else set()
        for section in getattr(self.parent(),"segments",[]):
            found.update(section.measurements)
        self.channel.addItems(sorted(found))

    def change_segment(self):
        if self.result:
            self.show_result(self.path,self.result)

    def measurement_row(self,trial):
        segments=trial.get("measurement_segments",[])
        i=self.segment_choice.currentData()
        if not segments or i is None:
            return {}
        return segments[i] if i==-1 or 0<=i<len(segments) else {}

    def save_summary(self):
        if not self.result:
            return
        path,_=W.QFileDialog.getSaveFileName(self,"导出全部试次和复位段",str(self.path.parent/"measurements.csv"),"CSV (*.csv)")
        if path:
            try:
                export_measurements(path,self.result)
            except OSError as exc:
                self.details.setPlainText(str(exc))

    def hint(self):
        param = self.choices.get(self.parameter.currentData())
        self.unit.setText(f"{param.unit} · 原值 {param.value:g}" if param else "无支持的参数")
        self.values.clear()
        if param and param.key.startswith("kp:"):
            self.metric_box.setCurrentText(param.key.split(":",1)[1])

    def begin(self):
        if self.task:
            return
        try:
            values = [float(x) for x in re.split(r"[，,;；\s]+",self.values.text().strip()) if x]
            if len(values)<2:
                raise ValueError("请填写至少两个明确的试次数值")
            params = (self.script.currentData(),self.parameter.currentData(),values,self.metric_box.currentText() or None)
            channel=self.channel.currentText().strip() if self.use_measure.isChecked() else None
            if self.use_measure.isChecked() and not channel:
                raise ValueError("请指定脚本 arm.measure 的通道名称")
        except ValueError as exc:
            self.description.setText(str(exc))
            return
        self.task = task = SweepTask(self.project,params,self,channel)
        task.update.connect(self.show_result)
        def done():
            self.task = None
            task.deleteLater()
            self.set_busy(False)
            if task.error:
                self.description.setText(task.error)
            elif task.path:
                self.show_result(task.path)
            if self.close_pending:
                self.close()
        task.finished.connect(done)
        self.set_busy(True)
        self.description.setText("正在建立独立输入快照…")
        task.start()

    def set_busy(self,active):
        for w in (self.start,self.open,self.demo,self.script,self.pick_script,self.parameter,self.values,self.metric_box,self.use_measure):
            w.setEnabled(not active)
        self.stop.setEnabled(active)
        self.channel.setEnabled(not active and self.use_measure.isChecked())
        if not active:
            self.can_start()

    def cancel(self):
        if self.task:
            self.task.stop.set()
            self.stop.setEnabled(False)
            self.description.setText("正在停止当前试次并保存记录…")

    def choose(self):
        path,_ = W.QFileDialog.getOpenFileName(self,"打开参数扫描实验",
                    str(self.project.root/"experiments"),"实验清单 (manifest.json)")
        if path:
            self.show_result(path)

    def show_result(self,path,data=None):
        try:
            path = Path(path)
            if data is None:
                data = read_experiment(path)
            param = data["parameter"]
            title = f"{data['project']} · {data['script']} · {param['title']} ({param['unit']})"
            progress = STATES.get(data["status"],data["status"])
            requested=data.get("measurement_channel")
            self.segment_bar.setVisible(bool(requested))
            if requested:
                old_kind=self.result_kind.currentData() if path==self.path else None
                with C.QSignalBlocker(self.result_kind):
                    self.result_kind.clear()
                    self.result_kind.addItem("脚本测量","measurement")
                    if data.get("metric"):
                        self.result_kind.addItem("关节跟踪误差","joint")
                    self.result_kind.setCurrentIndex(max(0,self.result_kind.findData(old_kind)))
            channel=requested if self.result_kind.currentData()=="measurement" else None
            self.segment_choice.setEnabled(bool(channel))
            if channel:
                previous=self.segment_choice.currentData() if path==self.path else -1
                with C.QSignalBlocker(self.segment_choice):
                    self.segment_choice.clear()
                    self.segment_choice.addItem("各试次最后一段",-1)
                    count=max((len(t.get("measurement_segments",())) for t in data["trials"]),default=0)
                    for i in range(count):
                        self.segment_choice.addItem(f"第 {i+1} 段",i)
                    self.segment_choice.setCurrentIndex(max(0,self.segment_choice.findData(previous)))
            rows = []
            for trial in data["trials"]:
                m = trial.get("metrics",{})
                values=[trial["index"],trial["value"],STATES.get(trial["status"],trial["status"])]
                if channel:
                    c=self.measurement_row(trial)
                    values.extend([c.get("unit"),f"{c['valid']}/{c['missing']}" if c else None,
                                   c.get("last"),c.get("peak_abs"),c.get("mean")])
                else:
                    values.extend([m.get("samples"),m.get("rms"),m.get("peak"),m.get("end_error"),m.get("end")])
                rows.append(values)
        except (ValueError,KeyError,OSError,TypeError) as exc:
            self.description.setText(f"无法打开实验 · {exc}")
            return
        selected = self.rows() if path==self.path else []
        self.path,self.result = path,data
        unit = next((t["metrics"].get("unit","") for t in data["trials"] if "metrics" in t),"")
        measure=f"脚本测量 · {channel}" if channel else f"{data['metric']} 误差 {unit}"
        self.description.setText(f"{title}   ·   {progress}   ·   {measure}\n{path}")
        with C.QSignalBlocker(self.table):
            self.table.setHorizontalHeaderLabels(["试次","参数值","状态"]+(["单位","有效/缺测","末次值","绝对峰值","样本均值"]
                      if channel else ["样本数","RMS","峰值","终点误差","结束时刻 s"]))
            self.table.setRowCount(len(rows))
            self.table.clearSelection()
            for r,items in enumerate(rows):
                for c,value in enumerate(items):
                    text = "—" if value is None else f"{value:.5g}" if isinstance(value,float) else str(value)
                    self.table.setItem(r,c,W.QTableWidgetItem(text))
            for r in selected:
                if r<len(rows):
                    self.table.selectionModel().select(self.table.model().index(r,0),
                        C.QItemSelectionModel.SelectionFlag.Select|C.QItemSelectionModel.SelectionFlag.Rows)
        self.selection()

    def rows(self):
        return sorted(idx.row() for idx in self.table.selectionModel().selectedRows())

    def selection(self):
        selected = self.rows()
        items = [self.result["trials"][r] for r in selected] if self.result else []
        self.single.setEnabled(len(items)==1 and bool(items[0].get("log")))
        pair=len(items)==2 and all("metrics" in t and "log" in t for t in items)
        lines = []
        channel=self.result.get("measurement_channel") if self.result and self.result_kind.currentData()=="measurement" else None
        if channel and pair:
            a,b=map(self.measurement_row,items)
            if not (a.get("valid") and b.get("valid")) or a["unit"]!=b["unit"]:
                pair=False
                lines.append("两段须有同单位的有效测量才能作 A/B 对照。")
        self.pair.setEnabled(pair)
        for t in items:
            lines.append(f"试次 {t['index']} · {t.get('reason',STATES.get(t['status'],t['status']))}")
            m = t.get("metrics")
            if m:
                lines.append(f"统计段 {m['segment']+1} · "+ "，".join(f"{k} 净位移 {v:.3f} mm"
                             for k,v in m["object_displacement_mm"].items()))
            if channel:
                c=self.measurement_row(t)
                if not c or c["unit"] is None:
                    lines.append(f"此段未收到 {channel} 的实际采样。")
                else:
                    lines.append(f"测量段 {c['segment']+1} · 上报 {c['total']} 次，缺测 {c['missing']} 次，重复时刻额外上报 {c['duplicate_times']} 次。")
        if self.result and self.result.get("reason"):
            lines.append(self.result["reason"])
        self.details.setPlainText("\n".join(lines))

    def analyze(self):
        trial = self.result["trials"][self.rows()[0]]
        owner = self.parent()
        owner.load(self.path.parent/trial["log"])
        owner.show()
        owner.raise_()

    def compare(self):
        rows = [self.result["trials"][r] for r in self.rows()]
        comp = self.parent().compare_runs()
        name=self.result.get("measurement_channel")
        if name and self.result_kind.currentData()=="measurement":
            comp.open_files([self.path.parent/t["log"] for t in rows],
                            [self.measurement_row(t)["segment"] for t in rows],signal="measurement:"+name)
            return
        comp.open_files([self.path.parent/t["log"] for t in rows],
                        [t["metrics"]["segment"] for t in rows],signal="joint:"+self.result["metric"])

    def closeEvent(self,event):
        if self.task:
            self.close_pending=True
            self.cancel()
            event.ignore()
            return
        self.close_pending=False
        super().closeEvent(event)
