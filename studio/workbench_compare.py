"""从运行分析打开两份归档，按原始样本或接触时刻对照。"""
from bisect import bisect_left
from pathlib import Path
from threading import Event

from PySide6 import QtCore as C, QtWidgets as W

from . import run_compare as analysis
from .workbench_compare_plot import ComparisonPlot

DEMO = Path(__file__).resolve().parents[1] / "assets" / "comparison"


class Compute(C.QThread):
    def __init__(self, stage, function, owner):
        super().__init__(owner)
        self.stage, self.function = stage, function
        self.cancelled = Event()
        self.value = None
        self.error = ""

    def run(self):
        try:
            self.value = self.function(self.cancelled)
        except InterruptedError:
            pass
        except Exception as exc:
            self.error = str(exc)


def combo():
    widget = W.QComboBox()
    widget.setMinimumContentsLength(8)
    widget.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    widget.setSizePolicy(W.QSizePolicy.Policy.Expanding, W.QSizePolicy.Policy.Fixed)
    return widget


def pretty(value):
    return "—" if value is None else f"{value:.5g}"


class RunComparisonWindow(W.QMainWindow):
    def __init__(self, project, parent):
        super().__init__(parent)
        self.project = project
        self.setWindowTitle("两次运行对照 · ArmStudio")
        self.resize(930, 660)
        self.runs = None
        self.result = None
        self.work = None
        self.workers = set()
        self.preferred_signal = None
        self.requested_sections = None
        self.paired = None
        self.paired_key = None
        self.sample_times = ([], [])
        self.files, self.sections, self.anchors, self.replay_buttons = [], [], [], []

        body = W.QWidget()
        self.setCentralWidget(body)
        layout = W.QVBoxLayout(body)
        grid = W.QGridLayout()
        layout.addLayout(grid)
        for i, side in enumerate(("A", "B")):
            label = W.QLabel(side)
            label.setStyleSheet("background:#ffffff;color:"+ComparisonPlot.colors[i]+";padding:3px 9px;font-weight:bold")
            grid.addWidget(label, i, 0)
            path = combo()
            path.setAccessibleName("记录 "+side)
            self.files.append(path)
            grid.addWidget(path, i, 1)
            choose = W.QPushButton("浏览…")
            choose.clicked.connect(lambda _, side=i:self.choose_file(side))
            grid.addWidget(choose, i, 2)
            segment = combo()
            segment.setAccessibleName("时间段 "+side)
            self.sections.append(segment)
            grid.addWidget(segment, i, 3)
            path.currentIndexChanged.connect(self.load_pair)
            segment.currentIndexChanged.connect(self.segment_changed)
        grid.setColumnStretch(1, 3)
        grid.setColumnStretch(3, 2)
        actions = W.QHBoxLayout()
        self.demo = W.QPushButton("推块增益对照样例")
        self.demo.clicked.connect(self.open_demo)
        actions.addWidget(self.demo)
        actions.addStretch()
        self.pair_button = W.QPushButton("同步三维对照…")
        self.pair_button.clicked.connect(self.open_pair)
        actions.addWidget(self.pair_button)
        self.film = W.QPushButton("导出影片…")
        self.film.setObjectName("compareExportMovie")
        self.film.clicked.connect(lambda:self.open_pair(export=True))
        actions.addWidget(self.film)
        self.export = W.QPushButton("导出对照 CSV…")
        self.export.clicked.connect(self.export_csv)
        actions.addWidget(self.export)
        layout.addLayout(actions)

        selection = W.QHBoxLayout()
        self.signal, self.alignment = combo(), combo()
        selection.addWidget(W.QLabel("信号"))
        selection.addWidget(self.signal, 3)
        selection.addWidget(W.QLabel("时间对齐"))
        selection.addWidget(self.alignment, 2)
        for title, key in (("记录段起点","start"),("首次观测接触","contact"),("手动指定时刻","manual"),("按脚本标记","marker")):
            self.alignment.addItem(title,key)
        layout.addLayout(selection)
        self.anchor_row = W.QWidget()
        anchors_layout = W.QHBoxLayout(self.anchor_row)
        anchors_layout.setContentsMargins(0,0,0,0)
        self.contact = combo()
        self.contact.setAccessibleName("用于对齐的接触对")
        anchors_layout.addWidget(self.contact, 1)
        self.marker = combo()
        self.marker.setAccessibleName("共同标记与出现次数")
        anchors_layout.addWidget(self.marker, 1)
        self.marker.currentIndexChanged.connect(self.recalculate)
        for side in ("A", "B"):
            spin = W.QDoubleSpinBox()
            spin.setDecimals(6)
            spin.setPrefix(side+"  ")
            spin.setSuffix(" s")
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(self.recalculate)
            anchors_layout.addWidget(spin, 1)
            self.anchors.append(spin)
        layout.addWidget(self.anchor_row)
        self.signal.currentIndexChanged.connect(self.recalculate)
        self.alignment.currentIndexChanged.connect(self.recalculate)
        self.contact.currentIndexChanged.connect(self.recalculate)

        self.legend = W.QLabel()
        self.mode = combo()
        self.mode.setAccessibleName("绘图数据")
        self.mode.setMaximumWidth(155)
        self.mode.currentIndexChanged.connect(self.redraw)
        row = W.QHBoxLayout()
        row.addWidget(self.legend,1)
        row.addWidget(self.mode)
        layout.addLayout(row)
        self.plot = ComparisonPlot()
        self.plot.selected.connect(self.pick)
        layout.addWidget(self.plot, 1)
        cursor_row = W.QHBoxLayout()
        self.cursor = W.QLabel()
        self.cursor.setTextFormat(C.Qt.TextFormat.PlainText)
        self.cursor.setWordWrap(True)
        cursor_row.addWidget(self.cursor,1)
        for i, side in enumerate(("A","B")):
            button = W.QPushButton(side+" 看三维")
            button.clicked.connect(lambda _, side=i:self.open_pose(side))
            cursor_row.addWidget(button)
            self.replay_buttons.append(button)
        layout.addLayout(cursor_row)
        self.stats = W.QTableWidget(3, 4)
        self.stats.setHorizontalHeaderLabels(["采样 RMS", "峰值绝对值", "末值", "原始观测数"])
        self.stats.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.stats.setSelectionMode(W.QAbstractItemView.SelectionMode.NoSelection)
        self.stats.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Stretch)
        self.stats.verticalHeader().setDefaultSectionSize(21)
        self.stats.setFixedHeight(self.stats.horizontalHeader().sizeHint().height()+3*self.stats.verticalHeader().defaultSectionSize()+5)
        layout.addWidget(self.stats)
        self.notes = W.QLabel()
        self.notes.setWordWrap(True)
        self.notes.setTextFormat(C.Qt.TextFormat.PlainText)
        self.notes.setTextInteractionFlags(C.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.notes.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Preferred)
        layout.addWidget(self.notes)
        records = sorted((project.root/"runs").glob("*.jsonl"), key=lambda p:p.stat().st_mtime, reverse=True)
        for path in self.files:
            with C.QSignalBlocker(path):
                path.addItem("选择一份运行记录", None)
                for record in records:
                    path.addItem(record.name,str(record))
        self.recalculate()

    def _start(self, stage, function):
        self._cancel()
        task = Compute(stage, function, self)
        self.work = task
        self.workers.add(task)
        task.finished.connect(self._finished)
        task.start()

    def _cancel(self):
        if self.work:
            self.work.cancelled.set()
            self.work = None

    @C.Slot()
    def _finished(self):
        task = self.sender()
        self.workers.discard(task)
        task.deleteLater()
        if self.work is not task:
            return
        self.work = None
        if task.error:
            self.clear_result(task.error)
        elif task.stage == "load":
            self.runs = task.value
            requested = self.requested_sections
            self.requested_sections = None
            for i,(run, box) in enumerate(zip(self.runs, self.sections)):
                with C.QSignalBlocker(box):
                    box.clear()
                    for j, s in enumerate(run.segments):
                        if s.samples and s.clock == "simulation":
                            box.addItem(f"段 {j+1}    {s.samples[0]['time']:.4g} – {s.samples[-1]['time']:.4g} s    · {len(s.samples)} 帧", j)
                    if requested and requested[0]==tuple(r.path for r in self.runs):
                        choice = box.findData(requested[1][i])
                        if choice>=0:
                            box.setCurrentIndex(choice)
            self.segment_changed()
        elif task.stage == "options":
            choices = task.value
            for box, items in ((self.signal, [(v,k) for k,v in choices["signals"].items()]),
                               (self.contact, [(" ↔ ".join(pair),tuple(pair)) for pair in choices["contacts"]]),
                               (self.marker, [(f"{name} · 第 {n} 次",(name,n)) for name,n in choices["markers"]])):
                old = self.preferred_signal if box is self.signal and self.preferred_signal else box.currentData()
                with C.QSignalBlocker(box):
                    box.clear()
                    for title, key in items:
                        box.addItem(title,key)
                    index = next((i for i in range(box.count()) if box.itemData(i)==old),-1)
                    if index >= 0:
                        box.setCurrentIndex(index)
            self.preferred_signal = None
            self.alignment.model().item(1).setEnabled(bool(choices["contacts"]))
            self.alignment.model().item(self.alignment.findData("marker")).setEnabled(bool(choices["markers"]))
            selected=self.alignment.currentData()
            if (selected=="contact" and not choices["contacts"]) or (selected=="marker" and not choices["markers"]):
                with C.QSignalBlocker(self.alignment):
                    self.alignment.setCurrentIndex(0)
            if self.signal.count():
                self.recalculate()
            else:
                self.clear_result("；".join(choices["warnings"]) or "两份记录没有共同信号")
        elif task.stage == "compare":
            self.result = task.value
            self.show_result()

    def set_file(self, side, filename):
        path = Path(filename).resolve()
        box = self.files[side]
        index = box.findData(str(path))
        if index < 0:
            box.addItem(path.name,str(path))
            index = box.count()-1
        box.setItemData(index,str(path),C.Qt.ItemDataRole.ToolTipRole)
        box.setCurrentIndex(index)

    def choose_file(self, side):
        selected,_ = W.QFileDialog.getOpenFileName(self,"选择运行 "+("A","B")[side],str(self.project.root/"runs"),"运行记录 (*.jsonl)")
        if selected:
            if self.files[side].currentData()==str(Path(selected).resolve()):
                self.load_pair()
            else:
                self.set_file(side, selected)

    def open_demo(self):
        self.open_files([DEMO/f"bench-kp{gain}.jsonl" for gain in (18,4)],signal="joint:shoulder")

    def open_files(self, paths, segments=None, signal=None):
        paths = tuple(Path(p).resolve() for p in paths)
        if len(paths)!=2 or (segments is not None and len(segments)!=2):
            raise ValueError("需要指定两份记录及各自的复位段")
        self.requested_sections = (paths,tuple(segments)) if segments is not None else None
        with C.QSignalBlocker(self.files[0]), C.QSignalBlocker(self.files[1]):
            for i,p in enumerate(paths):
                self.set_file(i,p)
        self.preferred_signal = signal
        self.load_pair()

    def load_pair(self, *_):
        self._cancel()
        self.runs = None
        for box in (*self.sections, self.signal, self.contact,self.marker):
            with C.QSignalBlocker(box):
                box.clear()
        paths = tuple(box.currentData() for box in self.files)
        self.clear_result("选择两份仿真 JSONL，或打开推块增益样例。")
        if all(paths):
            self.notes.setText("正在读取采样、模型指纹与复位段…")
            self._start("load",lambda stop:tuple(analysis.load_run(path,stop) for path in paths))

    def segment_changed(self, *_):
        self._cancel()
        if not self.runs or any(box.currentData() is None for box in self.sections):
            self.clear_result("记录中缺少采用仿真时钟的采样段。")
            return
        rows = self._segments()
        self.sample_times = tuple([p["time"] for p in seg.samples] for seg in rows)
        for spin, stamps in zip(self.anchors,self.sample_times):
            with C.QSignalBlocker(spin):
                spin.setRange(stamps[0],stamps[-1])
                spin.setValue(stamps[0])
        self.clear_result("正在核对共同关节、坐标系和接触…")
        args = self._arguments()
        self._start("options",lambda stop:analysis.options(*args,cancelled=stop))

    def _arguments(self):
        return self.runs[0],self.sections[0].currentData(),self.runs[1],self.sections[1].currentData()

    def _segments(self):
        return tuple(run.segments[box.currentData()] for run,box in zip(self.runs,self.sections))

    def recalculate(self, *_):
        alignment = self.alignment.currentData()
        self.anchor_row.setVisible(alignment != "start")
        self.contact.setVisible(alignment == "contact")
        self.marker.setVisible(alignment == "marker")
        for spin in self.anchors:
            spin.setVisible(alignment == "manual")
        if self.work and self.work.stage in ("load","options"):
            return
        self._cancel()
        key = self.signal.currentData()
        if not self.runs or not key or any(box.currentData() is None for box in self.sections):
            self.clear_result("选择两份仿真 JSONL，或打开推块增益样例。")
            return
        args = (*self._arguments(),key,alignment,self.contact.currentData(),tuple(s.value() for s in self.anchors))
        self.clear_result("正在对齐采样并计算摘要…")
        marker=self.marker.currentData()
        self._start("compare",lambda stop:analysis.compare(*args,cancelled=stop,marker=marker))

    def clear_result(self, message):
        self.result = None
        self.plot.display(None,"feedback")
        self.stats.clearContents()
        self.notes.setText(message)
        self.cursor.clear()
        self.export.setEnabled(False)
        self.pair_button.setEnabled(False)
        self.film.setEnabled(False)
        for button in self.replay_buttons:
            button.setEnabled(False)

    def show_result(self):
        r = self.result
        joint = r.signal.startswith("joint:")
        wanted = self.mode.currentData()
        with C.QSignalBlocker(self.mode):
            self.mode.clear()
            self.mode.addItem("反馈曲线" if joint else "观测曲线","feedback")
            if joint:
                self.mode.addItem("目标曲线","target")
                self.mode.addItem("跟踪误差","error")
            self.mode.addItem("B − A 差值","delta")
            self.mode.setCurrentIndex(max(0,self.mode.findData(wanted)))
        measure = "跟踪误差" if joint else "观测值"
        self.stats.setVerticalHeaderLabels(["A  "+measure,"B  "+measure,"B − A  "+("反馈差" if joint else "观测差")])
        for row, key in enumerate(("a","b","delta")):
            for col, field in enumerate(("rms","peak","end","n")):
                v = r.metrics[key][field]
                item = W.QTableWidgetItem(str(v) if field=="n" else pretty(v)+" "+(r.unit or "未标单位") if v is not None else "—")
                item.setTextAlignment(C.Qt.AlignmentFlag.AlignCenter)
                self.stats.setItem(row,col,item)
        self.notes.setText("；".join(r.warnings))
        self.export.setEnabled(True)
        paired = all(run.manifest and run.unchanged() and "motion_segment" in seg.samples[0]
                     for run,seg in zip(self.runs,self._segments()))
        self.pair_button.setEnabled(paired)
        self.film.setEnabled(paired and r.overlap[1]>r.overlap[0])
        self.pair_button.setToolTip("在同一时间轴下并排查看两份模型" if paired else "两份记录都须配有可验证的三维模型归档")
        self.redraw()
        self.statusBar().showMessage(f"共同区间 {r.overlap[0]:.5g} 至 {r.overlap[1]:.5g} s    对齐基准 A {r.anchors[0]:.6g} s / B {r.anchors[1]:.6g} s")

    def redraw(self, *_):
        mode = self.mode.currentData()
        self.plot.display(self.result, mode or "feedback",
                          discrete=bool(self.result and self.result.signal.startswith("contact:")))
        self.legend.setText("  ".join(f"<span style='color:{c};background:#ffffff'>&nbsp;━&nbsp;</span> {s}" for c,s in
            ([(ComparisonPlot.colors[2],"B − A")] if mode=="delta" else list(zip(ComparisonPlot.colors,("A","B"))))))
        self.pick(self.plot.index)

    def _pose(self, side, point):
        key = ("a","b")[side]
        if not point[key]["observed"] or not self.runs[side].manifest:
            return None
        stamp = point["t_"+key]
        times = self.sample_times[side]
        i = bisect_left(times,stamp)
        # The relative grid is rounded at 1 ps; use the original unrounded sample for playback.
        i = min({max(0,i-1),min(i,len(times)-1)},key=lambda j:abs(times[j]-stamp))
        row = self._segments()[side].samples[i]
        return row if "motion_segment" in row and abs(times[i]-stamp)<1e-9 else None

    def pick(self, index):
        if not self.result:
            return
        self.plot.select(index)
        p = self.result.points[index]
        field = self.mode.currentData()
        parts = [f"对齐 {p['t']:+.5g} s"]
        for i,key in enumerate(("a","b")):
            cell = p[key]
            v = cell[field if field!="delta" else "feedback"]
            kind = ("显式缺测" if cell["observed"] and v is None and self.result.signal.startswith("measurement:")
                    else "采样" if cell["observed"] else "插值" if v is not None else "缺测")
            parts.append(f"{key.upper()} {p['t_'+key]:.6g} s · {kind}  {pretty(v)}")
            enabled = self._pose(i,p) is not None
            self.replay_buttons[i].setEnabled(enabled)
            self.replay_buttons[i].setToolTip("在配套三维归档中定位这条采样" if enabled else "此时刻需要原始采样及可验证的模型归档")
        if field=="delta":
            parts.append("B − A  "+pretty(p["delta"]))
        self.cursor.setText("     ".join(parts)+"   "+(self.result.unit or "未标单位"))

    def open_pose(self, side):
        row = self._pose(side,self.result.points[self.plot.index]) if self.result else None
        if row is not None:
            if self.runs[side].unchanged():
                self.parent().replay_at(self.runs[side].path,row["motion_segment"],row["time"])
            else:
                self.load_pair()

    def open_pair(self, *, export=False):
        if self.result is None or not self.pair_button.isEnabled():
            return
        if not all(run.unchanged() for run in self.runs):
            self.load_pair()
            return
        from .workbench_compare_replay import PairedReplay
        sections = tuple(s.samples[0]["motion_segment"] for s in self._segments())
        signature = (self.result.paths, tuple(r.file_stamp for r in self.runs), sections,
                     self.result.anchors,self.result.overlap)
        stamp = self.result.points[self.plot.index]["t"]
        if self.paired is not None and signature != self.paired_key:
            if not self.paired.close():
                return
            self.paired = None
        if self.paired is None:
            win = PairedReplay(self.project,self.runs,sections,self.result,stamp,self)
            self.paired, self.paired_key = win, signature
            wid = id(win)
            def closed():
                if id(self.paired)==wid:
                    self.paired = None
            win.destroyed.connect(closed)
        else:
            self.paired.go_to(stamp)
        self.paired.comparison=self.result
        self.paired.film_title=self.signal.currentText()
        self.paired.film_field=self.mode.currentData()
        self.paired.film_alignment=self.alignment.currentText()
        if self.result.alignment=="contact":
            self.paired.film_alignment+=" · "+self.contact.currentText().replace("↔","与")
        elif self.result.alignment=="marker":
            self.paired.film_alignment+=" · "+self.marker.currentText()
        self.paired.show()
        self.paired.raise_()
        self.paired.activateWindow()
        if export:
            if self.paired.loader is not None:
                self.paired.pending_export=True
            else:
                self.paired.export_movie()

    def export_csv(self):
        if not self.result:
            return
        filename,_ = W.QFileDialog.getSaveFileName(self,"导出两次运行的采样与误差",str(self.project.root/"运行对照.csv"),"CSV (*.csv)")
        if filename:
            try:
                analysis.export_csv(filename,self.result)
                self.statusBar().showMessage("已导出 "+filename)
            except (OSError,ValueError) as exc:
                self.statusBar().showMessage("导出失败 · "+str(exc))

    def closeEvent(self, event):
        if self.paired is not None and not self.paired.close():
            event.ignore()
            return
        self._cancel()
        for task in self.workers:
            task.cancelled.set()
        if any(not task.wait(1500) for task in self.workers):
            self.statusBar().showMessage("正在停止读取与对照计算，请稍后关闭窗口。")
            event.ignore()
            return
        super().closeEvent(event)
