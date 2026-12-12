"""Batch STL/OBJ placement from a common CAD frame with a private pose preview."""
from math import degrees,radians
from pathlib import Path

import numpy as np
from PySide6 import QtCore as C, QtWidgets as W

from .cad_parts import AssemblyPose,BatchPreview,HISTORY,undo
from .ui_widgets import Viewport


class CadPartsWindow(W.QDialog):
    def __init__(self,host):
        super().__init__(host,C.Qt.Window)
        self.host=host
        self.pose=self.preview=None
        self.paths=[]
        self.setWindowTitle("批量挂载 CAD 分件")
        self.resize(928,525)
        outer=W.QVBoxLayout(self)
        split=W.QSplitter()
        outer.addWidget(split,1)
        panel=W.QWidget()
        left=W.QVBoxLayout(panel)
        self.snapshot=W.QLabel()
        left.addWidget(self.snapshot)
        freeze=W.QPushButton("读取当前模型和姿态")
        freeze.clicked.connect(self.freeze)
        left.addWidget(freeze)
        choose=W.QPushButton("选择同一坐标系的 STL / OBJ…")
        choose.clicked.connect(self.choose)
        left.addWidget(choose)
        self.files=W.QListWidget()
        self.files.setMaximumHeight(120)
        left.addWidget(self.files)
        form=W.QFormLayout()
        left.addLayout(form)
        self.source,self.target,self.units,self.orientation=[W.QComboBox() for _ in range(4)]
        self.units.addItems(["mm","cm","m"])
        self.orientation.addItem("与来源坐标轴相同","xyz")
        self.orientation.addItem("CAD +Y 向上（X, −Z, Y）","y_up")
        for title,box in (("CAD 原点所在坐标系",self.source),("挂到刚体",self.target),("文件顶点单位",self.units),
                          ("CAD 轴向",self.orientation)):
            form.addRow(title,box)
            box.currentIndexChanged.connect(self.invalidate)
        self.offset=[]
        off=W.QHBoxLayout()
        form.addRow("原点偏移（来源系 mm）",off)
        for axis in "XYZ":
            field=W.QDoubleSpinBox(decimals=3,minimum=-1e7,maximum=1e7)
            field.setPrefix(axis+" ")
            field.setMinimumWidth(66)
            field.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed)
            field.valueChanged.connect(self.invalidate)
            self.offset.append(field)
            off.addWidget(field)
        left.addStretch()
        split.addWidget(panel)
        right=W.QWidget()
        box=W.QVBoxLayout(right)
        self.view=Viewport()
        self.view.tools.button.hide()
        self.view.navigated.connect(self.draw)
        box.addWidget(self.view,1)
        self.bounds=W.QLabel("先选择分件并生成预览。")
        self.bounds.setWordWrap(True)
        box.addWidget(self.bounds)
        self.only=W.QCheckBox("只看新增分件")
        self.only.toggled.connect(self.isolate)
        box.addWidget(self.only)
        row=W.QHBoxLayout()
        box.addLayout(row)
        row.addWidget(W.QLabel("预览关节"))
        self.joint=W.QComboBox()
        self.joint.currentIndexChanged.connect(self.change_joint)
        self.value=W.QDoubleSpinBox(decimals=3)
        self.value.valueChanged.connect(self.move)
        row.addWidget(self.joint,1)
        row.addWidget(self.value)
        split.addWidget(right)
        split.setSizes([375,510])
        self.note=W.QLabel()
        self.note.setWordWrap(True)
        outer.addWidget(self.note)
        actions=W.QHBoxLayout()
        outer.addLayout(actions)
        self.back=W.QPushButton("撤销最近一批并复位")
        self.back.clicked.connect(self.undo)
        self.build=W.QPushButton("生成独立预览")
        self.build.clicked.connect(self.build_preview)
        self.apply=W.QPushButton("应用整批并复位")
        self.apply.clicked.connect(self.install)
        actions.addWidget(self.back)
        actions.addStretch()
        actions.addWidget(self.build)
        actions.addWidget(self.apply)
        self.redraw_timer=C.QTimer(self,singleShot=True,interval=60)
        self.redraw_timer.timeout.connect(self.draw)
        self.view.installEventFilter(self)
        self.freeze()

    def eventFilter(self,watched,event):
        if watched is self.view and event.type()==C.QEvent.Resize and self.preview:
            self.redraw_timer.start()
        return super().eventFilter(watched,event)

    def invalidate(self,*_):
        if self.preview:
            self.preview.close()
            self.preview=None
        self.apply.setEnabled(False)
        self.only.setEnabled(False)
        self.joint.setEnabled(False)
        self.value.setEnabled(False)
        self.view.image=self.view.image.__class__()
        self.view.update()
        self.bounds.setText("更改来源、单位或挂载体后，请重新预览。")

    def freeze(self):
        self.invalidate()
        self.pose=AssemblyPose(self.host.session)
        self.snapshot.setText(f"{self.host.project.data['name']}  ·  冻结 {self.pose.stamp:.3f} s")
        old=self.source.currentData() if self.source.count() else self.host._link_choice()
        target=self.target.currentText() or self.host._link_choice()
        self.source.clear()
        self.target.clear()
        self.source.addItem("仿真世界 XYZ",None)
        for name in self.pose.frames:
            if name is not None:
                self.source.addItem(name,name)
                self.target.addItem(name)
        self.source.setCurrentIndex(max(0,self.source.findData(old)))
        self.target.setCurrentText(target)
        history=self.host.project.data.get(HISTORY,[])
        self.back.setEnabled(bool(history and history[-1]["after"]==self.host.project.data["robot"]))
        self.note.setText("所有文件需保留同一 CAD 原点与朝向。预览使用冻结姿态，颜色为新分件的统一外观。")

    def choose(self):
        paths,_=W.QFileDialog.getOpenFileNames(self,"选择同一 CAD 坐标系导出的多个分件",str(self.host.project.root),"网格 (*.stl *.obj)")
        if paths:
            self.set_paths(paths)

    def set_paths(self,paths):
        self.invalidate()
        self.paths=[Path(p) for p in paths]
        self.files.clear()
        for path in self.paths:
            item=W.QListWidgetItem(path.name)
            item.setToolTip(str(path))
            self.files.addItem(item)

    def build_preview(self):
        self.invalidate()
        try:
            if self.pose.session is not self.host.session:
                raise ValueError("工程或模型已更换，请先读取当前模型和姿态")
            self.preview=BatchPreview(self.pose,self.paths,self.source.currentData(),self.target.currentText(),self.units.currentText(),
                                      self.orientation.currentData(),[w.value() for w in self.offset])
            session=self.preview.session
            self.colors=session.engine.model.geom_rgba.copy()
            self.joints={n:j for n,j in session.joints().items() if j["target"] is not None}
            with C.QSignalBlocker(self.joint):
                self.joint.clear()
                self.joint.addItems(list(self.joints))
            self.joint.setEnabled(bool(self.joints))
            self.value.setEnabled(bool(self.joints))
            self.only.setEnabled(True)
            self.view.home(session.project.data["scene"],self.preview.bounds())
            self.change_joint()
            self.isolate(self.only.isChecked())
            self.apply.setEnabled(True)
            trans=np.array(self.preview.translation)*1000
            self.note.setText(f"已整体编译 {len(self.paths)} 个分件；挂载体内 CAD 原点 ({trans[0]:.3f}, {trans[1]:.3f}, {trans[2]:.3f}) mm。")
        except (OSError,ValueError,RuntimeError,KeyError) as exc:
            self.invalidate()
            self.note.setText(str(exc))

    def isolate(self,enabled):
        if self.preview:
            m=self.preview.session.engine.model
            m.geom_rgba[:]=self.colors
            if enabled:
                keep={m.geom(n).id for n in self.preview.geoms}
                for i in range(m.ngeom):
                    if i not in keep:
                        m.geom_rgba[i,3]=0
            self.draw()

    def change_joint(self,*_):
        if not self.preview:
            return
        self.preview.apply_pose()
        name=self.joint.currentText()
        if name:
            j=self.joints[name]
            angular=j["kind"]=="hinge"
            convert=degrees if angular else lambda x:x*1000
            e=self.preview.session.engine
            with C.QSignalBlocker(self.value):
                self.value.setRange(convert(j["minimum"]),convert(j["maximum"]))
                self.value.setSuffix(" °" if angular else " mm")
                self.value.setValue(convert(self.pose.qpos[e._joints[name].q]))
        self.draw()

    def move(self,value):
        if self.preview and self.joint.currentText():
            name=self.joint.currentText()
            j=self.joints[name]
            q=radians(value) if j["kind"]=="hinge" else value/1000
            self.preview.apply_pose(name,max(j["minimum"],min(j["maximum"],q)))
            self.draw()

    def draw(self,*_):
        if self.preview:
            self.view.draw_scene(self.preview.session.engine,False,False,False)
            _,extent=self.preview.bounds()
            self.bounds.setText("新增外观在该姿态的世界包围尺寸 X / Y / Z  ·  "+" / ".join(f"{v*1000:.3f}" for v in extent)+" mm")

    def install(self):
        if self.preview:
            try:
                if self.host.session is not self.pose.session:
                    raise ValueError("活动模型已更换，请重新预览")
                n=len(self.preview.geoms)
                self.host._change(self.preview.install,("link",self.preview.target))
                self.freeze()
                self.note.setText(f"{n} 个外观已作为同一批次保存到工程，仿真已复位。")
            except (OSError,ValueError,RuntimeError) as exc:
                self.note.setText(str(exc))

    def undo(self):
        try:
            self.host._change(undo)
            self.freeze()
            self.note.setText("已恢复批量导入前的机器人版本。")
        except (KeyError,OSError,ValueError,RuntimeError) as exc:
            self.note.setText(str(exc))

    def closeEvent(self,event):
        self.redraw_timer.stop()
        self.invalidate()
        super().closeEvent(event)
