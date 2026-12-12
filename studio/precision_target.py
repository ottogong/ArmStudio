"""World XYZ and orthonormal in-plane millimetre adjustments for the existing tip preview."""
from math import ceil, log10

import numpy as np
from PySide6 import QtCore as C, QtWidgets as W


class PlaneCoordinates:
    def __init__(self,arm):
        self.normal = arm.normal
        self.origin = self.normal * (self.normal @ arm.center)
        self.u = np.array([1.,0.,0.]) - self.normal*self.normal[0]
        if np.linalg.norm(self.u)<1e-6:
            self.u = np.array([0.,1.,0.]) - self.normal*self.normal[1]
        self.u /= np.linalg.norm(self.u)
        self.v = np.cross(self.normal,self.u)

    def uv_mm(self,point):
        relative = np.asarray(point)-self.origin
        return 1000*np.array([relative@self.u,relative@self.v])

    def snap(self,point,pitch_mm):
        # Grid belongs to the motion plane; typed world coordinates bypass snapping.
        u,v = np.rint(self.uv_mm(point)/pitch_mm)*pitch_mm/1000
        return self.origin+u*self.u+v*self.v

    def draw_grid(self,overlay,point,pitch_mm):
        center = self.snap(point,pitch_mm)
        start = overlay.point(center)
        if start is None:
            return
        spans = []
        for axis in (self.u,self.v):
            endpoint = overlay.point(center+axis*pitch_mm/1000)
            if endpoint is not None:
                spans.append(C.QLineF(start,endpoint).length())
        pixels = max(spans,default=0.)
        if pixels<1e-6:
            return
        # At small scales draw major graduations only, still anchored to the same grid.
        multiple = 10**max(0,ceil(log10(8/pixels)))
        spacing = pitch_mm*multiple
        center = self.snap(point,spacing)
        for delta,other in ((self.u,self.v),(self.v,self.u)):
            for i in range(-2,3):
                mid = center+i*spacing/1000*other
                half = delta*(2*spacing/1000)
                overlay.curve([mid-half,mid+half],"#96c2d3dc",1.,dotted=True)


class PrecisionTarget(W.QDialog):
    def __init__(self,tip):
        super().__init__(tip.host,C.Qt.WindowType.Tool)
        self.tip = tip
        self.reference = None
        self.setWindowTitle("末端精确定位")
        self.setObjectName("precisionTarget")
        layout = W.QVBoxLayout(self)
        layout.setSpacing(7)
        form = W.QGridLayout()
        form.setHorizontalSpacing(5)
        layout.addLayout(form)
        section = W.QLabel("世界坐标（mm）")
        form.addWidget(section,0,0,1,2)
        self.fields = []
        for i,axis in enumerate("XYZ"):
            field = W.QLineEdit()
            field.setAccessibleName(f"世界 {axis} 毫米")
            field.setObjectName("precision"+axis)
            label = W.QLabel(axis)
            label.setBuddy(field)
            form.addWidget(label,1,2*i)
            form.addWidget(field,1,2*i+1)
            form.setColumnStretch(2*i+1,1)
            field.setMinimumWidth(55)
            field.setMaxLength(64)
            field.returnPressed.connect(self.apply_xyz)
            field.textEdited.connect(self.edited)
            self.fields.append(field)

        def button(label,key,fn):
            control = W.QPushButton(label)
            control.setAutoDefault(False)
            control.setObjectName(key)
            control.clicked.connect(fn)
            return control

        self.take = button("取当前末端","precisionTake",self.current)
        self.apply = button("预览坐标","precisionApply",self.apply_xyz)
        form.addWidget(self.take,2,0,1,3)
        form.addWidget(self.apply,2,3,1,3)
        adjust = W.QHBoxLayout()
        layout.addLayout(adjust)
        adjust.addWidget(W.QLabel("平面微调"))
        self.step = W.QComboBox()
        self.step.setObjectName("precisionStep")
        self.step.setAccessibleName("微调距离")
        for size in (.1,1.,5.):
            self.step.addItem(f"{size:g} mm",size)
        self.step.setCurrentIndex(1)
        adjust.addWidget(self.step)
        self.buttons = []
        for axis,sign in (("U",-1),("U",1),("V",-1),("V",1)):
            name = axis+("Minus" if sign<0 else "Plus")
            b = button(axis+("−" if sign<0 else "+"),"precision"+name,
                       lambda checked=False,a=axis,d=sign:self.nudge(a,d))
            b.setMaximumWidth(max(40,self.fontMetrics().horizontalAdvance("W+")+18))
            adjust.addWidget(b)
            self.buttons.append(b)
        line = W.QHBoxLayout()
        layout.addLayout(line)
        line.addWidget(W.QLabel("拖动网格"))
        self.grid = W.QComboBox()
        self.grid.setObjectName("precisionGrid")
        self.grid.setAccessibleName("拖动吸附的网格间距")
        self.grid.addItem("关闭",0.)
        for size in (.1,1.,5.,10.):
            self.grid.addItem(f"{size:g} mm",size)
        self.grid.currentIndexChanged.connect(self.grid_changed)
        line.addWidget(self.grid)
        self.align = button("吸附此点","precisionAlign",self.snap)
        line.addWidget(self.align)
        line.addStretch()
        self.axes = W.QLabel()
        self.axes.setStyleSheet("color:#525252")
        self.axes.setWordWrap(True)
        layout.addWidget(self.axes)
        self.status = W.QLabel()
        self.status.setTextFormat(C.Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(self.fontMetrics().height()*2+2)
        layout.addWidget(self.status)
        self.resize(365,self.sizeHint().height())

    def present(self):
        plane = self.tip.plane
        vector = lambda a:"("+", ".join(f"{v:+.2f}" if abs(v)>=.005 else "0" for v in a)+")"
        self.axes.setText(f"世界方向   U {vector(plane.u)}   V {vector(plane.v)}")
        self.axes.setToolTip("U 为世界 +X 在运动平面的投影方向。接近平行于法线时取 +Y 投影。"
                             "V 按 J1 法线右手取向。网格以世界原点在平面上的垂足为零点。")
        with C.QSignalBlocker(self.grid):
            self.grid.setCurrentIndex(self.grid.findData(self.tip.grid_mm))
        p = self.tip.preview
        if p is not None and p.point is not None:
            self.show_point(p.point,p.message,p.valid)
        else:
            point = self.tip.engine.data.site_xpos[self.tip.engine._tip].copy()
            self.show_point(point,"取自当前仿真反馈。Enter 预览世界坐标。",True)
        if not self.isVisible():
            self.adjustSize()
            screen = self.tip.host.screen().availableGeometry()
            corner = self.tip.view.mapToGlobal(C.QPoint(self.tip.view.width()+8,0))
            self.move(min(max(corner.x(),screen.left()),max(screen.left(),screen.right()-self.width()-12)),
                      min(max(corner.y(),screen.top()+28),max(screen.top()+28,screen.bottom()-self.height()-10)))
        self.show()
        self.raise_()
        self.activateWindow()
        self.fields[0].setFocus()
        self.fields[0].selectAll()

    def show_point(self,point,message,valid):
        self.reference = np.array(point) if valid and point is not None else None
        if point is not None:
            for field,value in zip(self.fields,point):
                field.setText(f"{value*1000:.6f}".rstrip("0").rstrip(".") or "0")
        if valid and self.tip.preview is not None and self.tip.preview.valid:
            message += "。确认后在主视图点“移到这里”。"
        self.status.setText(message)
        self.status.setStyleSheet("color:#262626" if valid else "color:#a3201b")
        self.update_buttons()

    def update_buttons(self):
        for btn in self.buttons:
            btn.setEnabled(self.reference is not None)
        self.align.setEnabled(self.reference is not None and self.tip.grid_mm>0)

    def grid_changed(self):
        self.tip.grid_mm = self.grid.currentData() or 0.
        self.update_buttons()
        self.tip._feedback()

    def edited(self):
        self.tip.discard_precision("坐标已编辑，按 Enter 预览。")

    def apply_xyz(self):
        try:
            point = np.array([float(f.text().strip()) for f in self.fields])/1000
            if not np.isfinite(point).all():
                raise ValueError
        except (ValueError,OverflowError):
            self.tip.discard_precision("请为世界 X、Y、Z 各输入一个有限数，单位 mm。")
            return
        self.tip.stage_point(point)

    def current(self):
        tip = self.tip
        tip.stage_point(tip.engine.data.site_xpos[tip.engine._tip].copy())

    def nudge(self,axis,sign):
        if self.reference is not None:
            unit = self.tip.plane.u if axis=="U" else self.tip.plane.v
            self.tip.stage_point(self.reference+unit*(sign*self.step.currentData()/1000))

    def snap(self):
        if self.reference is not None and self.tip.grid_mm:
            self.tip.stage_point(self.tip.plane.snap(self.reference,self.tip.grid_mm))

    def reject(self):
        if self.tip.preview and self.tip.preview.point is None:
            self.tip.clear()
        super().reject()

    def event(self,event):
        # Keep Esc local to the palette even with the viewport's existing Esc action.
        if event.type()==C.QEvent.Type.ShortcutOverride and event.key()==C.Qt.Key.Key_Escape:
            event.accept()
            return True
        return super().event(event)
