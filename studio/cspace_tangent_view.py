"""在冻结构型的游标处展示两根关节正向微转的端面切向量。"""
from math import degrees,hypot

from PySide6 import QtCore as C,QtGui as G,QtWidgets as W


COLORS=("#1264ad","#985012")
PROJECTIONS=((0,1),(0,2),(1,2))


class DirectionPlot(W.QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("configurationTangentPlot")
        self.setAccessibleName("两个关节正转的世界切向投影")
        self.setMinimumHeight(96)
        self.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed)
        self.result=None
        self.axes=(0,1)

    def sizeHint(self):
        return C.QSize(245,max(96,6*self.fontMetrics().height()))

    def set_vectors(self,result,choice):
        self.result=result
        if result:
            normal=result["plane_normal_world"]
            omit=max(range(3),key=lambda i:abs(normal[i]))
            self.axes=PROJECTIONS[choice-1] if choice else tuple(i for i in range(3) if i!=omit)
        self.update()

    def paintEvent(self,event):
        if not self.result:
            return
        p=G.QPainter(self)
        try:
            p.setRenderHint(G.QPainter.Antialiasing)
            x,y=self.axes
            names=self.result["names"]
            vectors=[self.result["tangent_mm_per_deg"][n] for n in names]
            # A shared world-vector scale is retained when the projection changes.
            max_length=max(hypot(*v) for v in vectors)
            origin=C.QPointF(.5*self.width(),.5*self.height())
            r=max(1.,min(origin.x()-35,origin.y()-12))
            p.fillRect(self.rect(),G.QColor("#f6f8fa"))
            p.setPen(G.QPen(G.QColor("#aeb8c2"),1))
            p.drawLine(C.QPointF(origin.x()-r-6,origin.y()),C.QPointF(origin.x()+r+6,origin.y()))
            p.drawLine(C.QPointF(origin.x(),origin.y()+r+5),C.QPointF(origin.x(),origin.y()-r-5))
            p.setPen(G.QColor("#475461"))
            p.drawText(C.QPointF(origin.x()+r+8,origin.y()+4),"+"+"XYZ"[x])
            p.drawText(C.QPointF(origin.x()+5,origin.y()-r+3),"+"+"XYZ"[y])
            p.drawText(self.rect().adjusted(6,3,-4,-3),C.Qt.AlignTop|C.Qt.AlignLeft,
                       "世界 "+"XYZ"[x]+"XYZ"[y])
            if max_length<1e-12:
                return
            scale=r/max_length
            for i in sorted(range(2),key=lambda i:-hypot(vectors[i][x],vectors[i][y])):
                dx,dy=scale*vectors[i][x],-scale*vectors[i][y]
                length=hypot(dx,dy)
                color=G.QColor(COLORS[i])
                p.setPen(G.QPen(color,2.1,C.Qt.SolidLine if i==0 else C.Qt.DashLine))
                if length<1.2:
                    p.drawEllipse(origin,2.7+i,2.7+i)
                    continue
                end=origin+C.QPointF(dx,dy)
                p.drawLine(origin,end)
                unit=C.QPointF(dx/length,dy/length)
                left=C.QPointF(-unit.y(),unit.x())
                head=min(length*.55,6.5)
                p.setPen(C.Qt.NoPen)
                p.setBrush(color)
                p.drawPolygon(G.QPolygonF([end,end-head*unit+.50*head*left,end-head*unit-.50*head*left]))
                p.setBrush(C.Qt.NoBrush)
        finally:
            p.end()


class TangentPanel(W.QFrame):
    def __init__(self,dock,menu):
        super().__init__(dock.box)
        self.dock=dock
        self.setObjectName("configurationTangents")
        self.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Preferred)
        self.action=menu.addAction("每转一度，端面往哪走")
        self.action.setObjectName("configurationTangentLayer")
        self.action.setCheckable(True)
        self.stamp=None
        self.result=None
        box=W.QVBoxLayout(self)
        box.setContentsMargins(4,4,4,2)
        box.setSpacing(3)
        header=W.QHBoxLayout()
        self.heading=W.QLabel("正转切向（mm/°）")
        self.heading.setToolTip("世界坐标对关节角的局部变化率。完整转动 1° 的实际位移可由前后两个构型的坐标相减得到。")
        self.heading.setStyleSheet("font-weight:600; color:#283440")
        header.addWidget(self.heading,1)
        self.projection=W.QComboBox()
        self.projection.setObjectName("configurationTangentProjection")
        self.projection.setAccessibleName("切向图的世界坐标投影")
        self.projection.addItems(("自动投影","XY","XZ","YZ"))
        self.projection.setToolTip("自动选择最接近运动平面正视的世界投影。箭头共用比例尺。")
        self.projection.currentIndexChanged.connect(self.update_plot)
        header.addWidget(self.projection)
        close=W.QToolButton()
        close.setObjectName("configurationTangentClose")
        close.setAccessibleName("收起局部切向读数")
        close.setText("×")
        close.setToolTip("收起局部切向读数")
        close.clicked.connect(lambda:self.action.setChecked(False))
        header.addWidget(close)
        box.addLayout(header)
        self.origin=W.QLabel()
        self.origin.setWordWrap(True)
        self.origin.setTextFormat(C.Qt.PlainText)
        box.addWidget(self.origin)
        self.plot=DirectionPlot()
        box.addWidget(self.plot)
        self.table=W.QWidget()
        grid=W.QGridLayout(self.table)
        grid.setContentsMargins(0,0,0,0)
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(0)
        self.rows=[]
        for col,axis in enumerate(("", "X", "Y", "Z")):
            grid.addWidget(W.QLabel(axis),0,col,alignment=C.Qt.AlignLeft if col==0 else C.Qt.AlignRight)
        for row,color in enumerate(COLORS,1):
            cells=[]
            for col in range(4):
                label=W.QLabel()
                label.setTextFormat(C.Qt.PlainText)
                label.setAlignment((C.Qt.AlignLeft if not col else C.Qt.AlignRight)|C.Qt.AlignVCenter)
                if not col:
                    label.setStyleSheet(f"color:{color};font-weight:600")
                    label.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Preferred)
                grid.addWidget(label,row,col)
                cells.append(label)
            self.rows.append(cells)
        grid.setColumnStretch(0,1)
        for col in range(1,4):
            grid.setColumnStretch(col,2)
        box.addWidget(self.table)
        self.note=W.QLabel()
        self.note.setTextFormat(C.Qt.PlainText)
        self.note.setWordWrap(True)
        self.note.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Preferred)
        self.note.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        box.addWidget(self.note)
        self.action.toggled.connect(self.toggle)
        self.hide()

    def toggle(self,on):
        self.setVisible(on)
        if on:
            self.refresh()
            C.QTimer.singleShot(0,self,self.reveal)
        else:
            self.result=self.stamp=None
            self.plot.set_vectors(None,0)
            if self.dock.isVisible():
                self.dock.view.canvas.setFocus(C.Qt.ShortcutFocusReason)

    def reveal(self):
        if self.isVisible():
            self.dock.scroll.ensureWidgetVisible(self,0,3)

    def update_plot(self):
        self.plot.set_vectors(self.result,self.projection.currentIndex())
        r=self.result
        if r:
            if r["rank"]<2:
                pose={"extended":"手臂伸直","folded":"两段手臂折叠"}.get(r["posture"],"当前姿态")
                motion=("合用两轴也只能沿同一直线微动，第二个独立方向消失。" if r["rank"]==1 else
                        "两轴微转时，端面的一阶位移均为零。")
                self.note.setText(f"{pose}。{motion}")
            else:
                omitted=next(i for i in range(3) if i not in self.plot.axes)
                edge_on=abs(r["plane_normal_world"][omitted])<1e-8
                self.note.setText("两轴微转可产生两个独立方向。当前投影从侧面看运动平面，两个箭头共线。"
                                  if edge_on else "两轴微转可产生两个独立方向。读数为局部变化率。")
            self.note.setStyleSheet("color:#805000" if r["rank"]<2 else "color:#344454")

    def refresh(self):
        d=self.dock
        if not self.action.isChecked() or not d.isVisible() or d.host.isMinimized():
            return
        space=d.line_space if d.frame else d.space
        q=source=None
        if space and d.key==d.identity():
            if d.frame:
                source,q="路线游标",d.frame["q"]
            elif d.view.cursor:
                source,q="试走游标",d.view.cursor
            elif d.view.preview:
                source,q="预览构型",d.view.preview
            else:
                source,q="冻结起姿",space.start
        stamp=(id(space),source,tuple(q) if q is not None else None)
        if stamp==self.stamp:
            return
        self.stamp=stamp
        self.result=None
        if q is not None:
            from .cspace_differential import local_mapping
            try:
                self.result=local_mapping(space,q)
            except ValueError as error:
                self.note.setText(str(error))
        else:
            self.note.setText("请选择两根支持端面切向计算的旋转关节。")
        r=self.result
        for item in (self.plot,self.table,self.origin):
            item.setVisible(r is not None)
        self.projection.setEnabled(r is not None)
        self.update_plot()
        if not r:
            return
        angles="　".join(f"{n} {degrees(v):.2f}°" for n,v in zip(r["names"],r["q_rad"]))
        self.origin.setText(f"{source}　{angles}")
        for row,name in enumerate(r["names"]):
            vec=r["tangent_mm_per_deg"][name]
            cells=self.rows[row]
            cells[0].setText(name)
            cells[0].setToolTip(name+(" · 蓝色实线" if row==0 else " · 棕色虚线"))
            for col,val in enumerate(vec,1):
                cells[col].setText(f"{val:+.3f}" if abs(val)>=.0005 else "0.000")
                cells[col].setAccessibleName(f"{name} 世界{'XYZ'[col-1]}切向，每度 {val:.6g} 毫米")
