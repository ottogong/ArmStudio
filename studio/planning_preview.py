"""逐项查看冻结几何的已检查路径和受阻姿态，不推进现场动力学。"""
from bisect import bisect_left
from copy import copy, deepcopy
from math import ceil, degrees
from time import monotonic

import mujoco as mj
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .simulation import Engine
from .ui_widgets import Viewport


class PathSamples:
    def __init__(self,scene,points):
        self.ends=[0]
        self.points=[np.array([row[n] for n in scene.names]) for row in points]
        for a,b in zip(self.points,self.points[1:]):
            self.ends.append(self.ends[-1]+max(1,ceil(float(np.max(abs(b-a)/scene.res)))))

    def at(self,i):
        if i==0:
            return self.points[0]
        edge=bisect_left(self.ends,i)
        a,b=self.points[edge-1:edge+1]
        lo,hi=self.ends[edge-1:edge+1]
        return a+(b-a)*((i-lo)/(hi-lo))


class ContactViewport(Viewport):
    def __init__(self):
        super().__init__()
        self.contact=None

    def paintEvent(self,event):
        super().paintEvent(event)
        if self.contact is None or self.tools.frame is None:
            return
        uv=self.tools.frame.project(self.contact["pos"])
        if uv is None:
            return
        point=C.QPointF(uv[0]*self.width(),uv[1]*self.height())
        p=G.QPainter(self)
        p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        for size,color in ((4,"#152930"),(2,"#ffcd72")):
            p.setPen(G.QPen(G.QColor(color),size))
            p.drawEllipse(point,7,7)
            p.drawLine(point+C.QPointF(-12,0),point+C.QPointF(12,0))
            p.drawLine(point+C.QPointF(0,-12),point+C.QPointF(0,12))
        p.end()


class PlanningPreview(W.QDialog):
    def __init__(self,owner):
        super().__init__(owner)
        self.setWindowTitle("路径几何预览")
        area=self.screen().availableGeometry()
        self.resize(min(820,area.width()-35),min(600,area.height()-55))
        self.result=owner.result
        self.scene=copy(owner.scene)
        self.engine=Engine.__new__(Engine)
        model=copy(self.scene.model)
        self.engine._initialize(deepcopy(owner.bound.project),(model,[],[],{}))
        self.engine.viewport_rects = owner.bound.engine.viewport_rects.copy()
        self.engine.dead_zone = owner.bound.engine.dead_zone
        mj.mj_copyData(self.engine.data,model,owner.scene.data)
        self.scene.model,self.scene.data=model,self.engine.data
        self.path=PathSamples(self.scene,self.result.points)
        layout=W.QVBoxLayout(self)
        row=W.QHBoxLayout()
        self.source=W.QComboBox()
        if self.result.points:
            self.source.addItem("已通过的路径","route")
        if self.result.hits:
            self.source.addItem("受阻姿态","hits")
        row.addWidget(self.source)
        self.colliders=W.QCheckBox("显示碰撞体")
        row.addWidget(self.colliders)
        row.addStretch()
        self.clock=W.QLabel(f"冻结于 {owner.snapshot_time:.3f} s")
        row.addWidget(self.clock)
        layout.addLayout(row)
        self.viewport=ContactViewport()
        self.viewport.tools.bind(owner.bound.project.root)
        layout.addWidget(self.viewport,1)
        controls=W.QHBoxLayout()
        self.play=W.QPushButton("播放")
        self.slider=W.QSlider(C.Qt.Orientation.Horizontal)
        self.number=W.QLabel()
        controls.addWidget(self.play)
        controls.addWidget(self.slider,1)
        controls.addWidget(self.number)
        layout.addLayout(controls)
        contact=W.QHBoxLayout()
        self.pairs=W.QComboBox()
        self.focus=W.QPushButton("定位受阻点")
        contact.addWidget(self.pairs,1)
        contact.addWidget(self.focus)
        layout.addLayout(contact)
        self.detail=W.QLabel()
        self.detail.setTextFormat(C.Qt.TextFormat.PlainText)
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(C.Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.detail)
        self.timer=C.QTimer(self,interval=32)
        self.timer.timeout.connect(self.tick)
        self.running=False
        self.play.clicked.connect(self.toggle)
        self.slider.valueChanged.connect(self.present)
        self.slider.sliderPressed.connect(self.pause)
        self.pairs.currentIndexChanged.connect(self.inspect)
        self.focus.clicked.connect(self.focus_pair)
        self.colliders.toggled.connect(self.request_draw)
        self.source.currentIndexChanged.connect(self.select)
        self.select()
        self.viewport.home(self.engine.project.data["scene"],self.engine.framing())
        self.timer.start()

    def request_draw(self,*_):
        self.viewport.dirty=True

    def select(self):
        self.pause()
        route=self.source.currentData()=="route"
        self.play.setVisible(route)
        end=self.path.ends[-1] if route else len(self.result.hits)-1
        with C.QSignalBlocker(self.slider):
            self.slider.setRange(0,end)
            self.slider.setValue(0)
        self.colliders.setChecked(not route)
        self.present(0)

    def present(self,i):
        route=self.source.currentData()=="route"
        hit=None if route else self.result.hits[i]
        q=self.path.at(i) if route else np.array(hit["q"])
        self.scene.pose(q)
        self.number.setText(f"{'路径采样' if route else '受阻姿态'} {i+1}/{self.slider.maximum()+1}")
        components=[]
        for name,val in zip(self.scene.names,q):
            hinge=self.scene.joints[name].kind=="hinge"
            components.append(f"{name} {(degrees(val) if hinge else val*1000):.2f}{'°' if hinge else ' mm'}")
        self.joints="  ·  ".join(components)
        contacts=hit["contacts"] if hit else ()
        self.limit=hit["limit"] if hit else ""
        with C.QSignalBlocker(self.pairs):
            self.pairs.clear()
            for c in contacts:
                self.pairs.addItem(" ↔ ".join(c["pair"])+f"   {1000*c['distance']:.3f} mm",c)
        self.pairs.setVisible(bool(contacts))
        self.focus.setVisible(bool(contacts))
        self.inspect()

    def inspect(self):
        contact=self.pairs.currentData()
        self.viewport.contact=contact
        self.request_draw()
        note=self.joints
        if contact:
            xyz=" / ".join(f"{1000*v:.2f}" for v in contact["pos"])
            note+=f"\n所选作用点 · 世界 XYZ {xyz} mm"
        if self.limit:
            note+=f"\n从动关节 {self.limit} 超限"
        self.detail.setText(note)

    def focus_pair(self):
        contact=self.pairs.currentData()
        if contact:
            self.viewport.center=list(contact["pos"])
            self.viewport.distance=min(self.viewport.distance,max(.07,.32*self.scene.model.stat.extent))
            self.request_draw()

    def pause(self):
        self.running=False
        self.play.setText("播放")

    def toggle(self):
        if self.running:
            self.pause()
            return
        if self.slider.value()==self.slider.maximum():
            self.slider.setValue(0)
        self.origin=self.slider.value()
        self.started=monotonic()
        self.running=True
        self.play.setText("暂停")

    def tick(self):
        if self.running:
            i=min(self.slider.maximum(),self.origin+int(24*(monotonic()-self.started)))
            self.slider.setValue(i)
            if i==self.slider.maximum():
                self.pause()
        if self.viewport.dirty:
            try:
                self.viewport.draw_scene(self.engine,self.colliders.isChecked(),True,False)
            except (RuntimeError,ValueError) as exc:
                self.pause()
                self.viewport.dirty=False
                self.detail.setText(f"三维预览绘制失败 · {exc}")

    def closeEvent(self,event):
        self.timer.stop()
        self.pause()
        self.engine.close()
        super().closeEvent(event)
