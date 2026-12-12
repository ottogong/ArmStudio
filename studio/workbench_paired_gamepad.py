"""用共同的源时标回看原二维与 B125 的接收记录。"""
from bisect import bisect_right
from pathlib import Path
from time import monotonic

from PySide6 import QtCore as C, QtWidgets as W

from .paired_gamepad import read_pairs, joint_series, JOINTS, SIDES
from .workbench_compare import Compute, combo
from .workbench_compare_plot import ComparisonPlot


DEMO = Path(__file__).resolve().parents[1]/"assets/comparison/dual-pad/paired.csv"
PHASES = {"active":"使能", "ready":"就绪", "neutral":"等待回中", "off":"已释放",
          "paused":"失焦暂停", "waiting":"等待输入"}


class PairedGamepadWindow(W.QDialog):
    def __init__(self, project, parent):
        super().__init__(parent,C.Qt.Window)
        self.setWindowTitle("双沙盒手柄记录")
        self.resize(840,555)
        self.project = project
        self.groups, self.rows = {}, []
        self.task = None
        self.launcher = None
        self.clock = C.QTimer(self,interval=16)
        self.clock.timeout.connect(self.advance)
        layout = W.QVBoxLayout(self)
        top = W.QHBoxLayout()
        launch = W.QPushButton("启动双沙盒…")
        launch.setObjectName("pairLaunch")
        launch.clicked.connect(self.open_launcher)
        top.addWidget(launch)
        load = W.QPushButton("打开联调记录…")
        load.clicked.connect(self.choose)
        top.addWidget(load)
        demo = W.QPushButton("查看随包示例")
        demo.clicked.connect(lambda:self.load(DEMO))
        top.addWidget(demo)
        self.source = W.QLabel()
        self.source.setTextFormat(C.Qt.PlainText)
        self.source.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Preferred)
        top.addWidget(self.source,1)
        layout.addLayout(top)
        selection = W.QHBoxLayout()
        self.sessions = combo()
        self.sessions.currentIndexChanged.connect(self.select_session)
        selection.addWidget(W.QLabel("源会话"))
        selection.addWidget(self.sessions,1)
        self.joint = W.QComboBox()
        self.joint.addItems(JOINTS)
        selection.addWidget(self.joint)
        self.metric_choice = W.QComboBox()
        self.metric_choice.addItem("关节反馈","feedback")
        self.metric_choice.addItem("关节目标","target")
        selection.addWidget(self.metric_choice)
        layout.addLayout(selection)
        self.plot = ComparisonPlot()
        layout.addWidget(self.plot,1)
        legend = W.QHBoxLayout()
        for label,color in zip(("■  二维运动学","■  B125 动力学"),self.plot.colors):
            item = W.QLabel(label)
            item.setStyleSheet(f"color: {color}; background: white; padding: 2px 6px")
            legend.addWidget(item)
        self.position = W.QLabel()
        self.position.setWordWrap(True)
        legend.addWidget(self.position,1)
        layout.addLayout(legend)
        ctrl=W.QHBoxLayout()
        self.play=W.QPushButton("播放")
        self.play.clicked.connect(self.toggle)
        ctrl.addWidget(self.play)
        self.slider=W.QSlider(C.Qt.Horizontal)
        self.slider.sliderPressed.connect(self.stop)
        self.slider.valueChanged.connect(self.show_row)
        self.plot.selected.connect(self.seek)
        ctrl.addWidget(self.slider,1)
        layout.addLayout(ctrl)
        self.table=W.QTableWidget(2,5)
        self.table.setVerticalHeaderLabels(["二维运动学","B125 动力学"])
        self.table.setHorizontalHeaderLabels(["控制状态","仿真时间 (s)","帧龄 (ms)","目标 (°)","反馈 (°)"])
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.Stretch)
        self.table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.table.setFocusPolicy(C.Qt.NoFocus)
        self.table.verticalHeader().setSectionResizeMode(W.QHeaderView.ResizeToContents)
        for row in range(2):
            for col in range(5):
                self.table.setItem(row,col,W.QTableWidgetItem())
        self.table.setFixedHeight(self.table.horizontalHeader().sizeHint().height()+2*self.table.rowHeight(0)+8)
        layout.addWidget(self.table)
        self.status=W.QLabel()
        self.status.setTextFormat(C.Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.joint.currentIndexChanged.connect(self.chart)
        self.metric_choice.currentIndexChanged.connect(self.chart)
        self.slider.setEnabled(False)
        self.play.setEnabled(False)

    def open_launcher(self):
        if self.launcher is None:
            from .workbench_pair_launch import PairLaunchDialog
            self.launcher = PairLaunchDialog(self)
        self.launcher.present()
        return self.launcher

    def choose(self):
        folder=self.project.root/"runs/pad-compare"
        path,_=W.QFileDialog.getOpenFileName(self,"打开同源手柄联调表",str(folder if folder.is_dir() else self.project.root),
                                              "联调表 (paired.csv *.csv)")
        if path:
            self.load(Path(path))

    def load(self,path):
        self.stop()
        if self.task:
            self.status.setText("正在读取联调记录")
            return
        self.status.setText("正在读取 "+path.name)
        task=Compute("paired",lambda event:read_pairs(path,event),self)
        self.task=task
        def finish():
            self.task=None
            if task.error:
                self.status.setText(f"无法打开 {path.name} · {task.error}")
            elif task.value and not task.cancelled.is_set():
                self.groups=task.value
                self.source.setText(path.parent.name+" / "+path.name)
                self.source.setToolTip(str(path))
                self.sessions.blockSignals(True)
                self.sessions.clear()
                self.sessions.addItems(list(self.groups))
                self.sessions.blockSignals(False)
                self.select_session()
            task.deleteLater()
        task.finished.connect(finish)
        task.start()

    def select_session(self,*_):
        self.stop()
        self.rows=self.groups.get(self.sessions.currentText(),[])
        missing=sum(b["frame"]-a["frame"]-1 for a,b in zip(self.rows,self.rows[1:]))
        self.status.setText(f"共同源帧 {len(self.rows)} 个；首末帧之间另有 {missing} 个序号未配对。")
        self.slider.setRange(0,max(0,len(self.rows)-1))
        self.slider.setValue(0)
        self.slider.setEnabled(bool(self.rows))
        self.play.setEnabled(len(self.rows)>1)
        self.chart()

    def chart(self,*_):
        series=joint_series(self.rows,self.joint.currentText()) if self.rows else None
        self.plot.display(series,self.metric_choice.currentData())
        self.show_row(self.slider.value())

    def show_row(self,index):
        if not 0<=index<len(self.rows):
            return
        row=self.rows[index]
        self.plot.select(index)
        self.position.setText(f"#{row['frame']}  ·  {row['t']:.3f} s    LX {row['LX']:+.2f}    LY {row['LY']:+.2f}    "
                              + ("使能按下" if row["enable"] else "使能松开"))
        joint=self.joint.currentText()
        for i,side in enumerate(SIDES):
            phase=row[f"{side}_phase"]
            values=(PHASES.get(phase,phase),f"{row[f'{side}_sim_s']:.3f}",f"{row[f'{side}_observed_age_ms']:.2f}",
                    f"{row[f'{side}_{joint}_target_deg']:.3f}",f"{row[f'{side}_{joint}_feedback_deg']:.3f}")
            for j,value in enumerate(values):
                self.table.item(i,j).setText(value)

    def seek(self,index):
        self.stop()
        self.slider.setValue(index)

    def toggle(self):
        if self.clock.isActive():
            self.stop()
        elif len(self.rows)>1:
            if self.slider.value()==self.slider.maximum():
                self.slider.setValue(0)
            self.start_time=monotonic()-self.rows[self.slider.value()]["t"]
            self.play.setText("暂停")
            self.clock.start()

    def advance(self):
        index=bisect_right(self.plot.times,monotonic()-self.start_time)-1
        self.slider.setValue(max(0,index))
        if index>=len(self.rows)-1:
            self.stop()

    def stop(self):
        self.clock.stop()
        self.play.setText("播放")

    def finish_view(self):
        if self.launcher is not None and not self.launcher.shutdown():
            return False
        self.stop()
        if self.task:
            self.task.cancelled.set()
            if not self.task.wait(1500):
                return False
        return True

    def closeEvent(self,event):
        if self.finish_view():
            event.accept()
        else:
            event.ignore()

    def reject(self):
        if self.finish_view():
            super().reject()
