"""在路径试算中查看按世界坐标投影的可达采样，并把已见构型送回试算。"""
from math import degrees, exp, floor

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .collision_planning import FrozenScene
from .reach_map import sample
from .workbench_planning import hull

COLORS = ("#51bdb0","#e38e70","#ccbb68")
PLANES = ((0,1),(0,2),(1,2))


class Scan(C.QThread):
    advanced=C.Signal(int,int)

    def __init__(self, scene, budget, owner):
        super().__init__(owner)
        self.scene,self.budget=scene,budget
        self.result=None
        self.error=""

    def run(self):
        try:
            self.result=sample(self.scene,self.budget,cancelled=self.isInterruptionRequested,
                               progress=self.advanced.emit)
        except Exception as exc:
            self.error=str(exc)


class MapPlot(W.QWidget):
    picked=C.Signal(object)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(240,165)
        self.section=None
        self.bounds=None
        self.selected=None
        self.layer=None
        self.zoom=1.
        self.pan=np.zeros(2)
        self.drag=None
        self.query=None
        self.setToolTip("单击选格，滚轮缩放，按住右键移动图面，双击恢复全图")

    def show_section(self,section):
        self.section=section
        self.selected=None
        self.query=None
        self.layer=None
        if section is not None:
            coords=section.samples.xyz[:,list(section.axes)]
            self.bounds=np.vstack((coords.min(axis=0),coords.max(axis=0)))
        self.update()

    def transform(self):
        center=self.bounds.mean(axis=0)+self.pan
        du,dv=self.bounds[1]-self.bounds[0]+2*self.section.pitch
        r=C.QRectF(65,20,max(10,self.width()-90),max(10,self.height()-65))
        scale=self.zoom*min(r.width()/max(du,.01),r.height()/max(dv,.01))
        return r,scale,r.center().x()-scale*center[0],r.center().y()+scale*center[1]

    def pixel(self,u,v):
        _,s,x,y=self.transform()
        return C.QPointF(x+u*s,y-v*s)

    def mousePressEvent(self,event):
        if self.section is not None and event.button()==C.Qt.MouseButton.RightButton:
            self.drag=event.position()
            self.setCursor(C.Qt.CursorShape.ClosedHandCursor)
            return
        if self.section is None or event.button()!=C.Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        r,s,x,y=self.transform()
        if r.contains(event.position()):
            size=self.section.pitch
            key=(floor((event.position().x()-x)/s/size),floor((y-event.position().y())/s/size))
            self.picked.emit(key)

    def mouseMoveEvent(self,event):
        if self.drag is not None:
            delta=event.position()-self.drag
            self.drag=event.position()
            self.pan+=np.array([-delta.x(),delta.y()])/self.transform()[1]
            self.layer=None
            self.update()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self,event):
        if event.button()==C.Qt.MouseButton.RightButton:
            self.drag=None
            self.unsetCursor()
        super().mouseReleaseEvent(event)

    def fit(self):
        self.zoom=1.
        self.pan[:]=0.
        self.layer=None
        self.update()

    def mouseDoubleClickEvent(self,event):
        if event.button()==C.Qt.MouseButton.LeftButton:
            self.fit()
        else:
            super().mouseDoubleClickEvent(event)

    def wheelEvent(self,event):
        if self.section is None:
            return super().wheelEvent(event)
        r,old,_,_=self.transform()
        delta=event.position()-r.center()
        self.zoom=min(30.,max(.5,self.zoom*exp(max(-1.,min(1.,event.angleDelta().y()/600)))))
        new=self.transform()[1]
        self.pan+=np.array([delta.x(),-delta.y()])*(1/old-1/new)
        self.layer=None
        self.update()
        event.accept()

    def resizeEvent(self,event):
        self.layer=None
        super().resizeEvent(event)

    def draw_background(self,p):
        p.fillRect(self.rect(),G.QColor("#192c33"))
        p.setPen(G.QColor("#d0e3e3"))
        sub=self.section
        if sub is None:
            p.drawText(self.rect(),C.Qt.AlignmentFlag.AlignCenter,"读取参与关节并采样后显示工作空间")
            return
        r,s,x,y=self.transform()
        u,v=sub.axes
        def screen(a,b):
            return C.QPointF(x+s*a,y-s*b)
        size=sub.pitch
        p.save()
        p.setClipRect(r)
        p.setPen(C.Qt.PenStyle.NoPen)
        brushes=[G.QBrush(G.QColor(c)) for c in COLORS]
        for (a,b),cell in sub.cells.items():
            which=2 if cell.clear and cell.blocked else 0 if cell.clear else 1
            p.fillRect(C.QRectF(screen(a*size,(b+1)*size),C.QSizeF(max(.9,s*size),max(.9,s*size))),brushes[which])
        p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        for kind,name,corners in sub.samples.scene.boxes:
            normal=3-u-v
            coords=[pt[normal] for pt in corners]
            if sub.center is not None and (min(coords)>sub.center+sub.thickness/2 or max(coords)<sub.center-sub.thickness/2):
                continue
            contour=hull([(pt[u],pt[v]) for pt in corners])
            if not contour:
                continue
            p.setBrush(C.Qt.BrushStyle.NoBrush)
            p.setPen(G.QPen(G.QColor("#bac9d2" if kind=="table" else "#efe3b8"),1,C.Qt.PenStyle.DashLine))
            p.drawPolygon(G.QPolygonF([screen(a,b) for a,b in contour]))
            if kind!="table":
                center=np.mean(corners,axis=0)
                p.drawText(screen(center[u],center[v])+C.QPointF(5,-4),name)
        start=sub.samples.scene.tip_start
        if sub.center is None or abs(start[3-u-v]-sub.center)<=sub.thickness/2:
            pt=screen(start[u],start[v])
            p.setPen(G.QPen(G.QColor("#152a32"),3))
            p.setBrush(G.QColor("white"))
            p.drawEllipse(pt,4.5,4.5)
        p.restore()
        for i in range(5):
            px=r.left()+i*r.width()/4
            py=r.bottom()-i*r.height()/4
            p.setPen(G.QColor("#c8dde3"))
            p.drawText(C.QRectF(px-38,r.bottom()+1,76,18),C.Qt.AlignmentFlag.AlignCenter,str(round(1000*(px-x)/s)))
            p.drawText(C.QRectF(0,py-9,r.left()-6,18),C.Qt.AlignmentFlag.AlignRight|C.Qt.AlignmentFlag.AlignVCenter,str(round(1000*(y-py)/s)))
        p.drawText(C.QPointF(r.left(),15),"XYZ"[v]+" (mm)")
        p.drawText(C.QPointF(r.right()-42,self.height()-6),"XYZ"[u]+" (mm)")
        if not len(sub.indices):
            p.drawText(r,C.Qt.AlignmentFlag.AlignCenter,"这一层没有采到末端位置")

    def paintEvent(self,event):
        if self.layer is None:
            ratio=self.devicePixelRatioF()
            self.layer=G.QPixmap(round(self.width()*ratio),round(self.height()*ratio))
            self.layer.setDevicePixelRatio(ratio)
            painter=G.QPainter(self.layer)
            try:
                self.draw_background(painter)
            finally:
                painter.end()
        p=G.QPainter(self)
        p.drawPixmap(0,0,self.layer)
        if self.section is not None and self.selected is not None:
            a,b=self.selected
            pitch=self.section.pitch
            p.setPen(G.QPen(G.QColor("#ffffff"),2))
            p.drawRect(C.QRectF(self.pixel(a*pitch,(b+1)*pitch),self.pixel((a+1)*pitch,b*pitch)).adjusted(-1,-1,1,1))
            if self.query is not None:
                u,v=self.section.axes
                src,dst=self.query
                p.setClipRect(self.transform()[0])
                p.setPen(G.QPen(G.QColor("#eed0ff"),2,C.Qt.PenStyle.DashLine))
                p.drawLine(self.pixel(src[u],src[v]),self.pixel(dst[u],dst[v]))
                p.setPen(G.QPen(G.QColor("#eed0ff"),2))
                p.drawEllipse(self.pixel(src[u],src[v]),5,5)


class ReachMapWindow(W.QMainWindow):
    def __init__(self, planner):
        super().__init__(planner)
        self.planner=planner
        self.bound=planner.host.session
        self.worker=self.data=self.section=None
        self.chosen=None
        self.setWindowTitle("工作空间采样 · ArmStudio")
        self.resize(900,620)
        body=W.QWidget()
        self.setCentralWidget(body)
        layout=W.QVBoxLayout(body)
        bar=W.QHBoxLayout()
        bar.addWidget(W.QLabel("姿态预算"))
        self.budget=W.QSpinBox()
        self.budget.setRange(16,100000)
        self.budget.setValue(4096)
        self.budget.setSingleStep(512)
        bar.addWidget(self.budget)
        self.start=W.QPushButton("读取当前场景并采样")
        self.start.clicked.connect(self.scan)
        bar.addWidget(self.start)
        self.abort=W.QPushButton("中止")
        self.abort.clicked.connect(self.stop)
        self.abort.setEnabled(False)
        bar.addWidget(self.abort)
        bar.addStretch()
        self.export=W.QPushButton("导出当前切片 CSV…")
        self.export.clicked.connect(self.export_slice)
        bar.addWidget(self.export)
        layout.addLayout(bar)
        filters=W.QHBoxLayout()
        self.plane=W.QComboBox()
        self.plane.addItems(["俯视 XY","正视 XZ","侧视 YZ"])
        filters.addWidget(self.plane)
        self.pitch=self.spin(filters,"格宽",.05,5000,10)
        self.slice_box=W.QCheckBox("切片")
        filters.addWidget(self.slice_box)
        self.level=self.spin(filters,"", -1e8,1e8,0)
        self.width_mm=self.spin(filters,"厚度",.01,1e7,8)
        filters.addStretch()
        layout.addLayout(filters)
        for field in (self.pitch,self.level,self.width_mm):
            field.valueChanged.connect(self.refresh)
        self.plane.currentIndexChanged.connect(self.change_plane)
        self.slice_box.toggled.connect(self.refresh)
        self.plot=MapPlot()
        self.plot.picked.connect(self.select)
        layout.addWidget(self.plot,1)
        legend=W.QHBoxLayout()
        for color,title in zip(COLORS,("无接触样本","仅找到受阻样本","两类样本均有")):
            legend.addWidget(W.QLabel(f"<span style='background:{color}'>&nbsp;&nbsp;&nbsp;</span> {title}"))
        legend.addStretch()
        legend.addWidget(W.QLabel("● 起态   ·   虚线为对象投影"))
        layout.addLayout(legend)
        objects=W.QHBoxLayout()
        objects.addWidget(W.QLabel("对象中心"))
        self.objects=W.QComboBox()
        self.objects.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.objects.currentIndexChanged.connect(lambda:self.select(None))
        objects.addWidget(self.objects,1)
        self.nearest=W.QPushButton("找最近无接触样本")
        self.nearest.clicked.connect(self.nearest_object)
        objects.addWidget(self.nearest)
        fit=W.QPushButton("适应全图")
        fit.clicked.connect(self.plot.fit)
        objects.addWidget(fit)
        layout.addLayout(objects)
        self.summary=W.QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.details=W.QLabel("点击网格查看代表姿态。")
        self.details.setTextFormat(C.Qt.TextFormat.PlainText)
        self.details.setWordWrap(True)
        self.details.setMinimumHeight(35)
        layout.addWidget(self.details)
        actions=W.QHBoxLayout()
        self.alternative=W.QCheckBox("查看受阻姿态")
        self.alternative.toggled.connect(lambda:self.select(self.plot.selected))
        actions.addWidget(self.alternative)
        actions.addStretch()
        self.send=W.QPushButton("带入路径试算")
        self.send.clicked.connect(self.transfer)
        actions.addWidget(self.send)
        layout.addLayout(actions)
        self.refresh()

    @staticmethod
    def spin(layout,label,lo,hi,value):
        if label:
            layout.addWidget(W.QLabel(label))
        sp=W.QDoubleSpinBox()
        sp.setRange(lo,hi)
        sp.setDecimals(2)
        sp.setSuffix(" mm")
        sp.setValue(value)
        sp.setKeyboardTracking(False)
        layout.addWidget(sp)
        return sp

    def scan(self):
        if self.worker:
            return
        self.bound=self.planner.host.session
        if self.planner.bound is not self.bound:
            self.statusBar().showMessage("请先在路径试算中读取当前姿态。")
            return
        try:
            scene=FrozenScene(self.bound,self.planner.targets())
        except (ValueError,RuntimeError) as exc:
            self.statusBar().showMessage(str(exc))
            return
        self.data=None
        self.refresh()
        self.start.setEnabled(False)
        self.abort.setEnabled(True)
        self.worker=Scan(scene,self.budget.value(),self)
        self.worker.advanced.connect(self.progress)
        self.worker.finished.connect(self.finished)
        self.worker.start()

    def stop(self):
        if self.worker:
            self.worker.requestInterruption()

    def progress(self,n,total):
        if self.worker is self.sender():
            self.statusBar().showMessage(f"正在冻结场景中检查姿态  {n} / {total}")

    def finished(self):
        task=self.sender()
        if self.worker is not task:
            return
        self.worker=None
        task.deleteLater()
        self.start.setEnabled(True)
        self.abort.setEnabled(False)
        if self.bound is not self.planner.host.session:
            self.statusBar().showMessage("工程已经切换，请重新采样。")
            return
        self.data=task.result
        with C.QSignalBlocker(self.objects):
            self.objects.clear()
            if self.data:
                for name in self.data.scene.objects:
                    self.objects.addItem(name)
                first=next((o["name"] for o in self.bound.project.data["scene"] if o["kind"]=="block"),None)
                if first is not None:
                    self.objects.setCurrentText(first)
        self.change_plane()
        self.statusBar().showMessage(task.error or "白点为冻结起态。相邻采样之间的运动路径需另行试算。")

    def change_plane(self,*_):
        self.plot.fit()
        axes=PLANES[self.plane.currentIndex()]
        normal=3-sum(axes)
        self.level.setPrefix("XYZ"[normal]+"  ")
        if self.data:
            with C.QSignalBlocker(self.level):
                self.level.setValue(1000*self.data.scene.tip_start[normal])
        self.refresh()

    def refresh(self,*_):
        cut=self.slice_box.isChecked()
        self.level.setEnabled(cut)
        self.width_mm.setEnabled(cut)
        self.section=(self.data.section(PLANES[self.plane.currentIndex()],self.pitch.value()/1000,
                      self.level.value()/1000 if cut else None,self.width_mm.value()/1000) if self.data else None)
        self.plot.show_section(self.section)
        self.select(None)
        self.export.setEnabled(self.section is not None and bool(len(self.section.indices)))
        self.nearest.setEnabled(self.export.isEnabled() and self.objects.count()>0)
        if self.section is None:
            self.summary.setText("参与关节取自路径试算中的勾选项，其余关节和场景物体保持采样开始时的姿态。")
            return
        cells=self.section.cells.values()
        free=sum(c.clear for c in cells)
        blocked=sum(c.blocked for c in cells)
        self.summary.setText(f"{'、'.join(self.data.scene.names)}    采样 {len(self.data.q)} 个姿态    "
            f"当前投影 {free} 个无接触 / {blocked} 个受阻样本    {len(self.section.cells)} 个有样本网格。空白处尚无样本。")

    def nearest_object(self):
        name=self.objects.currentText()
        if self.section is None or name not in self.data.scene.objects:
            return
        target=self.data.scene.objects[name]
        found=self.section.nearest_clear(target)
        if not found:
            self.select(None)
            self.details.setText("当前切片没有无接触样本。")
            return
        i,error=found
        pt=self.data.xyz[i]
        key=tuple(floor(pt[j]/self.section.pitch) for j in self.section.axes)
        with C.QSignalBlocker(self.alternative):
            self.alternative.setChecked(False)
        self.select(key, exact=i)
        self.details.setText(f"距 {name} 中心最近的已采无接触姿态    三维距离 {1000*error:.3f} mm\n"+self.details.text())
        self.plot.query=target,pt
        self.plot.update()

    def select(self,key,exact=None):
        self.plot.selected=key
        self.plot.query=None
        self.plot.update()
        self.chosen=None
        self.send.setEnabled(False)
        cell=self.section.cells.get(key) if self.section and key is not None else None
        self.alternative.setEnabled(bool(cell and cell.clear and cell.blocked))
        if not cell:
            self.details.setText("此格内未采到构型。" if key is not None else "点击网格查看代表姿态和实际末端坐标。")
            return
        blocked=not cell.clear or cell.blocked and self.alternative.isChecked()
        i=exact if exact is not None else cell.blocked_index if blocked else cell.clear_index
        self.chosen=i
        xyz=" / ".join(f"{v*1000:.2f}" for v in self.data.xyz[i])
        pose=[]
        for name,v in zip(self.data.scene.names,self.data.q[i]):
            pose.append(f"{name} {degrees(v):.2f}°" if self.data.scene.joints[name].kind=="hinge" else f"{name} {v*1000:.2f} mm")
        reason="；".join(self.data.reasons[i]) or "未检出相关接触或超限"
        self.details.setText(f"格内 {cell.clear} 个无接触、{cell.blocked} 个受阻    代表样本的世界 XYZ  {xyz} mm\n"
                             +"    ".join(pose)+"    ·    "+reason)
        self.send.setEnabled(not blocked)

    def transfer(self):
        if self.chosen is None or self.data.reasons[self.chosen]:
            return
        scene=self.data.scene
        s=self.planner.host.session
        stale=scene.stale(s)
        if stale or self.planner.worker or self.planner.execution and not self.planner.execution.done:
            self.statusBar().showMessage(stale or "请先结束当前路径试算或执行。")
            return
        self.planner.set_sampled_goal(scene.names,self.data.q[self.chosen])
        self.planner.show()
        self.planner.raise_()
        self.planner.activateWindow()

    def export_slice(self):
        if not self.section:
            return
        file,_=W.QFileDialog.getSaveFileName(self,"导出切片中的实际关节与末端采样",
                                             str(self.bound.project.root/"工作空间采样.csv"),"CSV (*.csv)")
        if file:
            try:
                self.section.export(file)
                self.statusBar().showMessage("已导出 "+file)
            except OSError as exc:
                self.statusBar().showMessage("导出失败 · "+str(exc))

    def closeEvent(self,event):
        if self.worker:
            self.stop()
            if not self.worker.wait(1200):
                self.statusBar().showMessage("正在结束采样。")
                event.ignore()
                return
        super().closeEvent(event)
