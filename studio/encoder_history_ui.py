"""文件中的主机观察回查，不持有仿真、串口或校准对象。"""
from pathlib import Path
from types import SimpleNamespace

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .board_feedback import AXES
from .encoder_history import STATUS, export_csv, read
from .workbench_compare_plot import ComparisonPlot
from .workbench_project_archive import Job

EXAMPLE = Path(__file__).resolve().parents[1]/"assets/telemetry/encoder-observations.jsonl"

def label(text=""):
    widget = W.QLabel(text)
    widget.setTextFormat(C.Qt.PlainText)
    widget.setWordWrap(True)
    return widget


def fmt(value, places=3):
    return "—" if value is None else f"{value:.{places}f}"


class HistoryPlot(ComparisonPlot):
    colors = ("#0f62fe", "#525252", "#0f62fe")

    def __init__(self):
        super().__init__()
        self.section = None
        self.row = 0
        self.setAccessibleName("当时观察。横轴为主机录制秒，左右键按原观察次序选择")

    def draw_section(self, section, axis, delta):
        self.section = section
        points = []
        for i in section.display:
            r = section.rows[i]
            a = r.axes[axis]
            points.append(dict(t=r.host, a={"feedback":a.observed}, b={"feedback":a.sim}, delta=a.delta))
        self.display(SimpleNamespace(points=points, unit="角差 °" if delta else "角度 °"),
                     "delta" if delta else "feedback", discrete=True)
        self.index = -1

    def mousePressEvent(self, event):
        rect = self.plot_rect()
        if self.section and event.button() == C.Qt.LeftButton and rect.contains(event.position()):
            host = self.times[0] + (event.position().x()-rect.left()) / rect.width() * (self.times[-1]-self.times[0])
            self.selected.emit(self.section.nearest(host))
            event.accept()
        else:
            super().mousePressEvent(event)

    def keyPressEvent(self, event):
        step = {C.Qt.Key_Left:-1, C.Qt.Key_Right:1}.get(event.key())
        if self.section and step:
            self.selected.emit(max(0, min(len(self.section.rows)-1, self.row+step)))
            event.accept()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.section:
            rect = self.plot_rect()
            x = self._x(self.section.times[self.row])
            p = G.QPainter(self)
            p.setPen(G.QPen(G.QColor("#161616"),1,C.Qt.DashLine))
            p.drawLine(C.QPointF(x,rect.top()),C.QPointF(x,rect.bottom()))


class ObservationHistory(W.QDialog):
    def __init__(self, directory, parent=None):
        super().__init__(parent,C.Qt.Window)
        self.directory = Path(directory)
        self.path = self.job = self.section = None
        self.sections = []
        self.close_after_job = False
        self.setWindowTitle("编码器记录当时的观察")
        self.resize(730,540)
        box = W.QVBoxLayout(self)
        top = W.QHBoxLayout()
        box.addLayout(top)
        self.open_button = W.QPushButton("打开记录…")
        self.open_button.clicked.connect(self.choose)
        self.example = W.QPushButton("软件回环样例")
        self.example.clicked.connect(lambda:self.load(EXAMPLE))
        self.export_button = W.QPushButton("导出全部 CSV…")
        self.export_button.clicked.connect(self.choose_csv)
        self.cancel = W.QPushButton("取消任务")
        self.cancel.clicked.connect(self.cancel_job)
        for b in (self.open_button,self.example,self.export_button,self.cancel):
            top.addWidget(b)
        top.addStretch()
        self.file_label = label("选择包含 encoder_observation 的录制文件。")
        box.addWidget(self.file_label)
        row = W.QHBoxLayout()
        box.addLayout(row)
        self.part = W.QSpinBox(minimum=1,maximum=1,prefix="区段 ")
        self.part.valueChanged.connect(self.select_part)
        self.part_info = label()
        row.addWidget(self.part)
        row.addWidget(self.part_info,1)
        self.axis, self.mode = W.QComboBox(), W.QComboBox()
        self.axis.addItems(list(AXES))
        self.mode.addItems(["角差", "当时观测与模拟角"])
        for combo in (self.axis,self.mode):
            row.addWidget(combo)
            combo.currentIndexChanged.connect(self.chart)
        self.legend = label()
        box.addWidget(self.legend)
        self.plot = HistoryPlot()
        self.plot.hide()
        self.plot.selected.connect(self.select_row)
        box.addWidget(self.plot,1)
        row = W.QHBoxLayout()
        box.addLayout(row)
        row.addWidget(label("主机观察时刻"))
        self.slider = W.QSlider(C.Qt.Horizontal)
        self.slider.setRange(0,100000)
        self.slider.valueChanged.connect(self.scrub)
        row.addWidget(self.slider,1)
        self.position = W.QSpinBox(minimum=1, maximum=1, prefix="观察 #")
        self.position.valueChanged.connect(lambda i:self.select_row(i-1))
        row.addWidget(self.position)
        self.clock = label()
        box.addWidget(self.clock)
        grid = W.QGridLayout()
        box.addLayout(grid)
        for i,t in enumerate(("轴","当时模拟 °","当时观测 °","观测−模拟 °","当时状态")):
            grid.addWidget(label(t),0,i)
        self.cells = {}
        for i,n in enumerate(AXES,1):
            grid.addWidget(label(n),i,0)
            self.cells[n] = [label("—") for _ in range(4)]
            for j,cell in enumerate(self.cells[n],1):
                grid.addWidget(cell,i,j)
        foot = W.QHBoxLayout()
        box.addLayout(foot)
        self.stats = label()
        foot.addWidget(self.stats,1)
        self.peak = W.QPushButton("定位本轴峰值")
        self.peak.clicked.connect(self.locate_peak)
        foot.addWidget(self.peak)
        self.notice = label("横轴是界面观察的主机时间。板时钟与仿真时钟各自记录。")
        box.addWidget(self.notice)
        self.controls()

    def controls(self):
        idle, data = self.job is None, bool(self.sections)
        self.open_button.setEnabled(idle)
        self.example.setEnabled(idle)
        self.export_button.setEnabled(idle and data)
        self.cancel.setEnabled(not idle)
        for w in (self.part,self.axis,self.mode,self.position,self.slider):
            w.setEnabled(data)
        self.peak.setEnabled(bool(data and self.section and self.section.stats[self.axis.currentIndex()][2] is not None))

    def choose(self):
        path,_ = W.QFileDialog.getOpenFileName(self,"查看记录当时的观察",str(self.path or self.directory),"串口记录 (*.jsonl)")
        if path:
            self.load(Path(path))

    def load(self, path):
        path = Path(path)
        def loaded(sections):
            self.path, self.sections = path, sections
            with C.QSignalBlocker(self.part):
                self.part.setRange(1,len(sections))
                self.part.setValue(1)
            self.file_label.setText(f"{path.name}  ·  {len(sections)} 个区段")
            self.file_label.setToolTip(str(path))
            self.select_part(1)
            self.notice.setText("已打开原录观察。峰值、RMS 和样本数按本区段内有效的主机观察计算。")
        self.start_job("正在读取主机观察…", lambda stop,update:read(path, stop, update), loaded)

    def choose_csv(self):
        path,_ = W.QFileDialog.getSaveFileName(self,"新建观察 CSV",str(self.path.with_suffix(".csv")),
            "CSV (*.csv)",options=W.QFileDialog.DontConfirmOverwrite)
        if path:
            target = Path(path)
            self.start_job("正在导出…",lambda stop,update:export_csv(target, self.sections, stop, update),
                lambda count:self.notice.setText(f"已导出 {count} 条观察，每轴一行 · {target}"))

    def start_job(self, title, work, success):
        if self.job is not None:
            return
        self.job = job = Job(work,self)
        self.notice.setText(title)
        self.controls()
        job.advanced.connect(lambda name,fraction:self.notice.setText(f"{name}  {fraction/10:.0f}%")
                             if self.job is job and not job.isInterruptionRequested() else None)
        def done():
            self.job = None
            if job.error is not None:
                self.notice.setText(str(job.error))
            elif job.isInterruptionRequested():
                self.notice.setText("已取消")
            else:
                success(job.result)
            self.controls()
            job.deleteLater()
            if self.close_after_job:
                self.close_after_job = False
                self.close()
        job.finished.connect(done)
        job.start()

    def cancel_job(self):
        if self.job:
            self.job.requestInterruption()
            self.cancel.setEnabled(False)
            self.notice.setText("正在取消…")

    def select_part(self, value):
        self.section = sec = self.sections[value-1]
        source = {"software_loopback":"软件回环", "serial_device":"记录来源为串口"}.get(sec.source,"来源未知")
        self.part_info.setText(f"{source}　{sec.port}　板段 {sec.board_segment}　{sec.begins} → {sec.ends}")
        self.part_info.setToolTip(f"记录的模型 SHA-256　{sec.model or '未登记'}")
        self.plot.row = 0
        with C.QSignalBlocker(self.position):
            self.position.setRange(1,len(sec.rows))
            self.position.setValue(1)
        self.chart()
        self.plot.show()
        self.select_row(0)

    def chart(self, *_):
        if self.section is None:
            return
        i = self.axis.currentIndex()
        delta = self.mode.currentIndex() == 0
        self.legend.setText("角差为观测减模拟。每个点代表一条原录观察。" if delta else "蓝点为当时观测，灰点为当时模拟。")
        self.plot.draw_section(self.section, i, delta)
        count, rms, index = self.section.stats[i]
        peak = abs(self.section.rows[index].axes[i].delta) if index is not None else None
        self.stats.setText(f"{AXES[i]}　有效观察 {count}/{len(self.section.rows)}　RMS {fmt(rms)}°　绝对峰值 {fmt(peak)}°")
        self.peak.setEnabled(index is not None)

    def locate_peak(self):
        if self.section:
            index = self.section.stats[self.axis.currentIndex()][2]
            if index is not None:
                self.select_row(index)

    def scrub(self, value):
        if self.section:
            t = self.section.times
            self.select_row(self.section.nearest(t[0] + (t[-1]-t[0])*value/self.slider.maximum()))

    def select_row(self,index):
        sec = self.section
        if sec is None or not 0 <= index < len(sec.rows):
            return
        row = sec.rows[index]
        self.plot.row = index
        self.plot.update()
        with C.QSignalBlocker(self.position), C.QSignalBlocker(self.slider):
            self.position.setValue(index+1)
            span = sec.times[-1]-sec.times[0]
            self.slider.setValue(round((row.host-sec.times[0])/span*self.slider.maximum()) if span else 0)
        board = "—" if row.board is None else str(row.board)
        age = "—" if row.age is None else fmt(row.age*1000,1)
        self.clock.setText(f"主机观察 {row.host:.6f} s　板 {board} ms　当时仿真 {row.sim:.6f} s　当时帧龄 {age} ms　{STATUS[row.status]}")
        self.clock.setToolTip(row.utc)
        for axis, a in zip(AXES,row.axes):
            for cell,text in zip(self.cells[axis],(fmt(a.sim),fmt(a.observed),fmt(a.delta),a.reason or "有效")):
                cell.setText(text)

    def reject(self):
        if self.job:
            self.close_after_job = True
            self.cancel_job()
        else:
            super().reject()

    def closeEvent(self,event):
        if self.job:
            self.close_after_job = True
            self.cancel_job()
            event.ignore()
        else:
            super().closeEvent(event)
