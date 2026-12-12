"""Pick the same named points on a registered image and in robot-world millimetres."""
import cv2 as cv
import numpy as np
from PySide6 import QtCore as C, QtWidgets as W

from .plane_world import fit_world, load_world, robot_id
from .vision_ui import ImageCanvas


class WorldDialog(W.QDialog):
    def __init__(self,parent):
        super().__init__(parent)
        self.plane=parent.mapping
        self.image=parent.image.copy()
        self.host=parent.lab.parentWidget()
        self.session=self.host.session
        self.robot=robot_id(self.session)
        self.folder=self.session.project.root/"vision/world"
        if not self.folder.resolve().is_relative_to(self.session.project.root.resolve()):
            raise ValueError("世界配准目录须位于工程内")
        self.world=self.uv=None
        self.dirty=False
        self.setWindowTitle("平面测点 → 机器人世界 → 路径试算")
        self.resize(1100,640)
        layout=W.QVBoxLayout(self)
        identity=W.QLabel(f"{self.plane.identity['source']}  ·  {self.plane.frame}  →  {self.session.project.data['name']} 世界 XYZ")
        identity.setWordWrap(True)
        layout.addWidget(identity)
        self.provenance=W.QLineEdit()
        self.provenance.setPlaceholderText("记录世界 XYZ 的测量仪器、原点、朝向与安装状态")
        self.provenance.textChanged.connect(self.invalidate)
        layout.addWidget(self.provenance)
        self.canvas=ImageCanvas()
        self.canvas.sampled.connect(self.pick)
        self.table=W.QTableWidget(0,7)
        self.table.setHorizontalHeaderLabels(["用途","同名点","板 X mm","板 Y mm","世界 X mm","世界 Y mm","世界 Z mm"])
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.Stretch)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
        self.table.itemChanged.connect(self.invalidate)
        self.table.currentCellChanged.connect(lambda *_:self.refresh())
        split=W.QSplitter()
        split.addWidget(self.canvas)
        split.addWidget(self.table)
        split.setSizes([460,620])
        layout.addWidget(split,1)
        bar=W.QHBoxLayout()
        layout.addLayout(bar)
        def button(row,title,fn):
            obj=W.QPushButton(title)
            obj.clicked.connect(fn)
            row.addWidget(obj)
            return obj
        button(bar,"登记拟合点",lambda:self.add("fit"))
        button(bar,"登记留出点",lambda:self.add("check"))
        button(bar,"删除所选点",self.remove)
        self.tcp=button(bar,"填入仿真 TCP",self.use_sim_tcp)
        self.tcp.setVisible(self.plane.identity['source'].startswith("simulation:"))
        bar.addStretch()
        self.tolerance=W.QDoubleSpinBox(decimals=3,minimum=.001,maximum=10000.,value=2.)
        self.tolerance.setSuffix(" mm")
        self.tolerance.valueChanged.connect(self.invalidate)
        bar.addWidget(W.QLabel("最大三维残差"))
        bar.addWidget(self.tolerance)
        button(bar,"拟合并检验",self.fit)
        bar=W.QHBoxLayout()
        layout.addLayout(bar)
        self.open_button=button(bar,"载入世界配准…",self.browse)
        self.save_button=button(bar,"保存配准到工程",self.save)
        bar.addStretch()
        self.lift=W.QDoubleSpinBox(decimals=3,minimum=-10000.,maximum=10000.)
        self.lift.setSuffix(" mm")
        self.lift.valueChanged.connect(self.refresh)
        bar.addWidget(W.QLabel("TCP 世界 +Z 偏移"))
        bar.addWidget(self.lift)
        self.trial_button=button(bar,"冻结场景并试算到选点",self.trial)
        self.metrics=W.QLabel("需至少三个分散的拟合点，并另取独立留出点。")
        self.readout=W.QLabel()
        self.note=W.QLabel("点原图选位置，登记每个点后在表格填写同一测点的机器人世界 XYZ。")
        for label in (self.metrics,self.readout,self.note):
            label.setWordWrap(True)
            layout.addWidget(label)
        if parent.cross is not None:
            self.uv=tuple(parent.cross)
        self.refresh()

    def invalidate(self,*_):
        self.world=None
        self.dirty=True
        self.metrics.setText("测点或容差已改动，请拟合并检验留出点。")
        self.refresh()

    def refresh(self,*_):
        image=self.image.copy()
        known={(r[3],r[4]):r[1:3] for r in self.plane.rows}
        for i in range(self.table.rowCount()):
            try:
                xy=tuple(float(self.table.item(i,j).text()) for j in (2,3))
                uv=known[xy] if xy in known else self.plane.pixels([xy])[0]
                where=tuple(round(float(v)) for v in uv)
                role=self.table.cellWidget(i,0).currentData()
                color=(30,235,135) if role=="fit" else (25,160,245)
                cv.circle(image,where,4,color,1,cv.LINE_AA)
                if role=="fit" or i==self.table.currentRow():
                    cv.putText(image,self.table.item(i,1).text()[:18],(where[0]+4,where[1]-3),
                               cv.FONT_HERSHEY_SIMPLEX,.42,color,1,cv.LINE_AA)
            except (AttributeError,ValueError):
                continue
        self.save_button.setEnabled(self.world is not None)
        self.trial_button.setEnabled(False)
        self.readout.setText("请选择原图中的目标点。")
        if self.uv is not None:
            cv.drawMarker(image,tuple(round(v) for v in self.uv),(240,0,230),markerSize=17,thickness=2)
            try:
                xy=self.plane.xy_mm([self.uv])
                self.readout.setText(f"像素 {self.uv[0]:.2f}, {self.uv[1]:.2f}  ·  平面 XY {xy[0,0]:.2f}, {xy[0,1]:.2f} mm")
                if self.world:
                    xyz=self.world.xyz_mm(xy,self.lift.value())[0]
                    self.readout.setText(self.readout.text()+"  →  世界 XYZ  "+", ".join(f"{v:.2f}" for v in xyz)+" mm")
                    self.trial_button.setEnabled(True)
                else:
                    self.readout.setText(self.readout.text()+"  ·  尚无已检验的世界坐标")
            except ValueError as exc:
                self.readout.setText(str(exc))
        self.canvas.set_frame(image)

    def pick(self,x,y):
        h,w=self.image.shape[:2]
        self.uv=(min(w-1,int(x*w)),min(h-1,int(y*h)))
        self.refresh()

    def add(self,role):
        if self.uv is None:
            self.note.setText("请先点击图上的同名点。")
            return
        try:
            xy=self.plane.xy_mm([self.uv])[0]
            i=self.table.rowCount()
            self.append([role,f"P{i+1}",*xy,None,None,None])
            self.table.selectRow(i)
            self.invalidate()
        except ValueError as exc:
            self.note.setText(str(exc))

    def append(self,row):
        i=self.table.rowCount()
        self.table.insertRow(i)
        role=W.QComboBox()
        for text,code in (("拟合","fit"),("留出","check")):
            role.addItem(text,code)
        role.setCurrentIndex(role.findData(row[0]))
        role.currentIndexChanged.connect(self.invalidate)
        self.table.setCellWidget(i,0,role)
        with C.QSignalBlocker(self.table):
            for c,v in enumerate(row[1:],1):
                text="" if v is None else str(v) if c==1 else f"{v:.6f}".rstrip("0").rstrip(".")
                item=W.QTableWidgetItem(text)
                if v is not None:
                    item.setToolTip(str(v))
                self.table.setItem(i,c,item)

    def remove(self):
        if self.table.currentRow()>=0:
            self.table.removeRow(self.table.currentRow())
            self.invalidate()

    def use_sim_tcp(self):
        i=self.table.currentRow()
        if i<0 or self.host.session is not self.session or not self.plane.identity['source'].startswith("simulation:"):
            return
        xyz=np.asarray(self.session.pose()["pos"])*1000
        with C.QSignalBlocker(self.table):
            for j,v in enumerate(xyz,4):
                self.table.item(i,j).setText(f"{v:.6f}")
        self.invalidate()

    def fit(self):
        try:
            rows=[[self.table.cellWidget(i,0).currentData(),self.table.item(i,1).text(),
                   *[float(self.table.item(i,j).text()) for j in range(2,7)]] for i in range(self.table.rowCount())]
            self.show_fit(fit_world(self.plane,self.robot,rows,self.tolerance.value(),self.provenance.text()))
            self.note.setText("已检验。点击有效区域选目标，并填写 TCP 相对该点的世界 Z 偏移。")
        except (TypeError,ValueError,np.linalg.LinAlgError) as exc:
            self.world=None
            self.note.setText(str(exc))
            self.refresh()

    def show_fit(self,world):
        self.world=world
        f,c=world.metrics["fit"],world.metrics["check"]
        self.metrics.setText(f"拟合 {f['count']} 点 RMS {f['rms_mm']:.3f} mm  ·  独立留出 {c['count']} 点，"
                             f"RMS {c['rms_mm']:.3f} mm，最大 {c['max_mm']:.3f} mm")
        self.refresh()

    def may_discard(self):
        return not self.dirty or W.QMessageBox.question(self,"世界配准","放弃尚未保存的世界测点改动？",
            W.QMessageBox.Discard|W.QMessageBox.Cancel,W.QMessageBox.Cancel)==W.QMessageBox.Discard

    def browse(self):
        path,_=W.QFileDialog.getOpenFileName(self,"载入世界配准",str(self.folder),"世界配准 (*.json)")
        if path and self.may_discard():
            self.load(path)

    def load(self,path):
        try:
            world=load_world(path,self.plane,self.robot)
            self.table.setRowCount(0)
            for r in world.rows:
                self.append(r)
            self.provenance.setText(world.provenance)
            self.tolerance.setValue(world.tolerance_mm)
            self.show_fit(world)
            self.dirty=False
            self.note.setText("已用原始测点重新计算并验证世界配准。")
            return True
        except (OSError,TypeError,KeyError,ValueError,np.linalg.LinAlgError) as exc:
            self.world=None
            self.metrics.setText("所选文件未通过当前原图和模型核验。")
            self.note.setText(str(exc))
            self.refresh()
            return False

    def save(self):
        if self.world:
            try:
                path=self.world.save(self.folder)
                self.dirty=False
                self.note.setText("已保存至 "+str(path.relative_to(self.session.project.root)))
            except (OSError,ValueError) as exc:
                self.note.setText(str(exc))

    def trial(self):
        try:
            if self.host.session is not self.session or self.parentWidget().mapping is not self.plane:
                raise ValueError("工程、仿真会话或图像标定已更换，请重新打开")
            if not self.world or self.uv is None or robot_id(self.session)!=self.world.robot:
                raise ValueError("请核对当前图像及机器人安装，再选取已配准的目标")
            xyz=self.world.xyz_mm(self.plane.xy_mm([self.uv]),self.lift.value())[0]
            self.host.show_tool("planning")
            planner=self.host.workbenches["planning"]
            planner.trial_world_point(xyz/1000,self.session)
            self.note.setText("目标已送至避障路径试算窗口。关闭测点窗口后可查看路径、关节解或受阻原因。")
        except (TypeError,ValueError,RuntimeError) as exc:
            self.note.setText(str(exc))

    def reject(self):
        if self.may_discard():
            super().reject()
