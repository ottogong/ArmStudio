"""Explicit clock anchors and calibrated output-axis observations, without moving a robot."""
from pathlib import Path
from math import degrees

from PySide6 import QtCore as C,QtWidgets as W

from . import encoder_compare as core
from .encoder_pose import AXES, Capture, PoseModel, load_profile, raw_reading
from .workbench_runs import Analysis, Loader, Segment, TrackingPlot


class Samples(C.QAbstractTableModel):
    columns=(("board_s","板时刻 s"),("sim_s","配准仿真 s"),("raw","14 位原码"),("encoder_deg","编码器 °"),
             ("sim_deg","仿真反馈 °"),("error_deg","编码器−仿真 °"),("reason","有效性"))

    def __init__(self,parent):
        super().__init__(parent)
        self.rows=[]

    def replace(self,rows):
        self.beginResetModel()
        self.rows=rows
        self.endResetModel()

    def rowCount(self,parent=C.QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self,parent=C.QModelIndex()):
        return len(self.columns)

    def headerData(self,k,orient,role=C.Qt.DisplayRole):
        if role==C.Qt.DisplayRole:
            return self.columns[k][1] if orient==C.Qt.Horizontal else str(k+1)

    def data(self,index,role=C.Qt.DisplayRole):
        if index.isValid() and role==C.Qt.DisplayRole:
            row=self.rows[index.row()]
            key=self.columns[index.column()][0]
            v=getattr(row,key)
            if key=="reason":
                return (row.gap_before+"后　" if row.gap_before else "") + (v or "有效")
            return "—" if v is None else f"{v:.6f}" if isinstance(v,float) else str(v)


class EncoderCompareWindow(W.QDialog):
    def __init__(self,project,parent=None):
        super().__init__(parent,C.Qt.Window)
        self.setWindowTitle("板载编码器与仿真反馈对照")
        self.resize(1000,735)
        self.project=project
        self.pose_model=None
        self.paths={}
        self.segments={}
        self.jobs={}
        self.profile=None
        self.result=None
        self.example_pending=False
        self.fields={}
        top=W.QVBoxLayout(self)
        grid=W.QGridLayout()
        top.addLayout(grid)
        for r,(side,label) in enumerate((("board","串口 RX 记录…"),("sim","仿真运行记录…"))):
            choose=W.QPushButton(label)
            choose.clicked.connect(lambda checked=False,k=side:self.choose(k))
            combo=W.QComboBox()
            info=W.QLabel("尚未读取")
            info.setWordWrap(True)
            self.fields[side]=choose,combo,info
            grid.addWidget(choose,r,0)
            grid.addWidget(combo,r,1)
            grid.addWidget(info,r,2,1,3)
            combo.currentIndexChanged.connect(self.selection)
        self.axis=W.QComboBox()
        self.axis.addItem("选择板载轴",None)
        for axis in AXES:
            self.axis.addItem(axis,axis)
        self.joint=W.QComboBox()
        self.joint.addItem("选择仿真转轴",None)
        self.profile_button=W.QPushButton("选择角度标定…")
        self.profile_button.clicked.connect(self.choose_profile)
        self.assembly=W.QLineEdit(placeholderText="输入标定时的装配标识")
        grid.addWidget(self.axis,2,0)
        grid.addWidget(self.joint,2,1)
        grid.addWidget(self.profile_button,2,2)
        grid.addWidget(self.assembly,2,3,1,2)
        self.profile_label=W.QLabel("需要已在 R2 编码器姿态工具保存的零点、方向和来源标定。")
        top.addWidget(self.profile_label)
        self.anchor_controls=[]
        anchors=W.QGridLayout()
        top.addLayout(anchors)
        for col,label in enumerate(("时钟锚点","板样本号","板时刻","仿真样本号","仿真时刻")):
            anchors.addWidget(W.QLabel(label),0,col)
        self.second=W.QCheckBox("加入第二对，校正漂移")
        for idx in range(2):
            anchors.addWidget(W.QLabel("第一对 · 同一已知事件") if idx==0 else self.second,idx+1,0)
            pair=[]
            for i,side in enumerate(("board","sim")):
                box=W.QSpinBox(minimum=0,maximum=0,specialValueText="请选择")
                stamp=W.QLabel("—")
                anchors.addWidget(box,idx+1,1+i*2)
                anchors.addWidget(stamp,idx+1,2+i*2)
                box.valueChanged.connect(self.show_times)
                pair.append((box,stamp))
            self.anchor_controls.append(pair)
        self.second.toggled.connect(self.show_times)
        self.axis.currentIndexChanged.connect(self.show_times)
        self.joint.currentIndexChanged.connect(self.show_times)
        self.assembly.textChanged.connect(self.invalidate)
        buttons=W.QHBoxLayout()
        top.addLayout(buttons)
        buttons.addWidget(W.QLabel("仿真最大插值间隔 s"))
        self.gap=W.QDoubleSpinBox(minimum=.001,maximum=60,decimals=3,value=.15)
        self.gap.valueChanged.connect(self.invalidate)
        buttons.addWidget(self.gap)
        buttons.addStretch()
        example=W.QPushButton("载入 R2 软件回环样例")
        example.clicked.connect(self.load_example)
        buttons.addWidget(example)
        self.go=W.QPushButton("按所选锚点对照")
        self.go.clicked.connect(self.calculate)
        buttons.addWidget(self.go)
        self.save=W.QPushButton("导出对照 CSV…")
        self.save.clicked.connect(self.save_csv)
        buttons.addWidget(self.save)
        self.plot=TrackingPlot()
        top.addWidget(W.QLabel("横轴为配准后的仿真秒　·　青色实线：仿真反馈　·　绿色点线：编码器角度"))
        self.table=W.QTableView()
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
        self.model=Samples(self)
        self.table.setModel(self.model)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.plot.samplePicked.connect(self.pick_plot)
        split=W.QSplitter(C.Qt.Vertical)
        split.addWidget(self.plot)
        split.addWidget(self.table)
        top.addWidget(split,1)
        self.status=W.QLabel()
        self.status.setWordWrap(True)
        top.addWidget(self.status)
        self.show_times()

    def invalidate(self,*_):
        self.result=None
        self.save.setEnabled(False)
        self.model.replace([])
        self.plot.set_data(None,None)
        if self.profile:
            self.profile_label.setText(f"待核验标定文件　{self.profile.name}")
        self.status.setText("选择两段、轴映射、角度标定与共同事件的时间锚点。")

    def choose(self,side):
        file,_=W.QFileDialog.getOpenFileName(self,"选择串口或仿真记录",str(self.project.root),"记录 (*.jsonl)")
        if file:
            self.example_pending=False
            self.load_file(side,file)

    def load_example(self):
        if self.jobs:
            self.status.setText("请等待当前记录读取完成。")
            return
        folder=Path(__file__).resolve().parents[1]/"assets/telemetry/clock-alignment"
        self.example_pending=True
        self.set_profile(folder/"calibration.json")
        self.assembly.setText("仅软件台架")
        self.load_file("board",folder/"r2-loopback.jsonl")
        self.load_file("sim",folder/"r2-joints.jsonl")

    def load_file(self,side,path):
        choose,combo,info=self.fields[side]
        if side in self.jobs:
            return
        self.segments.pop(side,None)
        self.paths[side]=Path(path)
        combo.clear()
        self.invalidate()
        choose.setDisabled(True)
        info.setText(f"正在读取 {Path(path).name}")
        task=Loader(path,self)
        self.jobs[side]=task
        def done():
            choose.setEnabled(True)
            self.jobs.pop(side,None)
            task.deleteLater()
            expected="board_millis" if side=="board" else "simulation"
            self.segments[side]=[s for s in task.data if s.clock==expected and s.samples]
            combo.addItem("选择记录段",None)
            for i,s in enumerate(self.segments[side]):
                lo,hi=s.samples[0]["time"],s.samples[-1]["time"]
                combo.addItem(f"段 {i+1}　{lo:.4f}–{hi:.4f} s",i)
            info.setText(task.error or f"{Path(path).name}　{len(self.segments[side])} 个有效段")
            self.selection()
            if self.example_pending and not self.jobs:
                self.example_pending=False
                if all(self.segments.get(k) for k in ("board","sim")):
                    self.fields["board"][1].setCurrentIndex(1)
                    self.fields["sim"][1].setCurrentIndex(1)
                    self.axis.setCurrentIndex(self.axis.findData("J1"))
                    self.joint.setCurrentIndex(self.joint.findData("J1"))
                    self.second.setChecked(True)
                    self.anchor_controls[0][0][0].setValue(1)
                    self.anchor_controls[0][1][0].setValue(2)
                    self.anchor_controls[1][0][0].setValue(len(self.capture.times))
                    self.anchor_controls[1][1][0].setValue(len(self.selected("sim").samples)-1)
                    self.status.setText("已填入软件回环夹具的两对已知事件。点击对照核验。")
        task.finished.connect(done)
        task.start()

    def selected(self,side):
        k=self.fields[side][1].currentData()
        return None if k is None else self.segments[side][k]

    def selection(self,*_):
        for side in ("board","sim"):
            s=self.selected(side)
            if s:
                info=self.fields[side][2]
                info.setText(f"{self.paths[side].name}　{s.source} {s.port}　{len(s.samples)} 样本　{s.result}")
        self.capture=Capture(self.selected("board")) if self.selected("board") else None
        sim=self.selected("sim")
        self.joint.clear()
        self.joint.addItem("选择仿真转轴",None)
        if sim:
            for name,kind in sim.joints().items():
                if kind=="hinge":
                    self.joint.addItem(name,name)
        for pair in self.anchor_controls:
            for (box,_),size in zip(pair,(len(self.capture.times) if self.capture else 0,len(sim.samples) if sim else 0)):
                with C.QSignalBlocker(box):
                    box.setRange(0,size)
                    box.setValue(0)
        self.show_times()

    def stamp(self,i,side):
        n=self.anchor_controls[i][side][0].value()
        if n==0:
            return None
        if side==0:
            return self.capture.times[n-1] if self.capture and n<=len(self.capture.times) else None
        sim=self.selected("sim")
        return sim.samples[n-1]["time"] if sim and n<=len(sim.samples) else None

    def show_times(self,*_):
        for i,pair in enumerate(self.anchor_controls):
            for side,(box,label) in enumerate(pair):
                enabled=i==0 or self.second.isChecked()
                box.setEnabled(enabled)
                t=self.stamp(i,side)
                text=f"{t:.6f} s" if t is not None and enabled else "—"
                n=box.value()-1
                if enabled and t is not None and side==0 and self.axis.currentData():
                    raw,reason=raw_reading(self.capture.rows[n],self.axis.currentData())
                    text+=f" · raw {raw}" if raw is not None else " · "+reason
                if enabled and t is not None and side==1 and self.joint.currentData():
                    q=self.selected("sim").samples[n]["joints"].get(self.joint.currentData(),{}).get("value")
                    text+=f" · {degrees(q):.3f}°" if isinstance(q,(int,float)) else " · 缺测"
                label.setText(text)
        self.invalidate()

    def choose_profile(self):
        path,_=W.QFileDialog.getOpenFileName(self,"选择输出轴角度标定",str(self.project.root/"firmware/calibration"),"标定 (*.json)")
        if path:
            self.set_profile(path)

    def set_profile(self,path):
        self.profile=Path(path)
        self.profile_label.setText(f"待核验标定文件　{self.profile.name}")
        self.invalidate()

    def calculate(self):
        self.invalidate()
        try:
            board,sim=self.selected("board"),self.selected("sim")
            axis,joint=self.axis.currentData(),self.joint.currentData()
            if not board or not sim or not axis or not joint:
                raise ValueError("请明确选择板子段、仿真段、板载轴和对应仿真关节。")
            anchors=[(self.stamp(i,0),self.stamp(i,1)) for i in range(2 if self.second.isChecked() else 1)]
            if any(None in a for a in anchors):
                raise ValueError("每对锚点都需要明确选择两个样本号。")
            if not self.profile or not self.assembly.text().strip():
                raise ValueError("未标定。请选择标定文件并输入装配标识。")
            if self.pose_model is None:
                self.pose_model=PoseModel(self.project)
            axes=load_profile(self.profile,self.pose_model,self.capture,self.assembly.text())
            cal=axes.get(axis)
            self.result=core.compare(self.capture,sim,axis,joint,cal,self.pose_model.limits[axis],anchors,self.gap.value())
            self.meta=dict(board_file=self.paths["board"].name,board_segment=self.fields["board"][1].currentData()+1,
                           source=board.source,port=board.port,axis=axis,sim_file=self.paths["sim"].name,
                           sim_segment=self.fields["sim"][1].currentData()+1,joint=joint,assembly=self.assembly.text().strip(),
                           calibration=self.profile.name,anchor_raw=cal.raw,reference_deg=cal.joint_deg,direction=cal.direction,
                           calibration_model_sha256=self.pose_model.sha256,max_sim_interval_s=self.gap.value())
            self.profile_label.setText(f"已核验 {self.profile.name}　{axis} 原码 {cal.raw} 对应 {cal.joint_deg:g}°，方向 {cal.direction:+d}")
            self.display()
        except (KeyError,ValueError,TypeError,OSError,RuntimeError) as exc:
            self.status.setText(str(exc))

    def display(self):
        r=self.result
        self.model.replace(r.rows)
        points=[]
        self.plot_rows=[]
        for idx,row in enumerate(r.rows):
            if row.gap_before and points:
                points.append(dict(t=(points[-1]["t"]+row.sim_s)/2,target=None,feedback=None,encoder=None,encoder_time=None))
                self.plot_rows.append(idx)
            points.append(dict(t=row.sim_s,target=None,feedback=row.sim_deg,encoder=row.encoder_deg,encoder_time=row.sim_s))
            self.plot_rows.append(idx)
        self.plot.set_data(Analysis(Segment(),self.meta["joint"],self.meta["axis"],"°",points,{},None,None,None),None)
        self.status.setText(f"共同范围内 {r.valid}/{len(r.rows)} 对有效，段外或锚点区间外 {r.outside} 个板样本。"
                            f"板端采样缺口 {r.board_gaps} 处。RMS {r.rms_deg:.5g}°，峰值 {r.peak_deg:.5g}°。"
                            f"时间比例 {r.scale:.9g}（{(r.scale-1)*1e6:+.3f} ppm）。")
        self.save.setEnabled(True)

    def pick_plot(self,idx):
        if self.result and 0<=idx<len(self.plot_rows):
            self.table.selectRow(self.plot_rows[idx])

    def save_csv(self):
        if self.result:
            path,_=W.QFileDialog.getSaveFileName(self,"导出对照 CSV",str(self.project.root/"编码器与仿真.csv"),"CSV (*.csv)")
            if path:
                try:
                    if Path(path).suffix.lower()!=".csv":
                        raise ValueError("请选择 .csv 文件名")
                    core.export_csv(path,self.result,self.meta)
                    self.status.setText(f"已导出 {len(self.result.rows)} 行到 {path}")
                except (ValueError,OSError) as exc:
                    self.status.setText(str(exc))

    def closeEvent(self,event):
        for task in self.jobs.values():
            task.cancelled.set()
            task.wait()
        if self.pose_model is not None:
            self.pose_model.close()
            self.pose_model=None
        super().closeEvent(event)
