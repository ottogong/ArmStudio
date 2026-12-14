"""Desktop joint path trial and step-by-step observation against the current project."""
from math import degrees, floor, log10
from time import monotonic

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .collision_planning import CheckedExecution, FrozenScene, KIND_LABEL, Plan, plan
from .planning_orientation import Orientation, draw_axes
from .tool_position import plan_tool, world_goal


class PlanJob(C.QThread):
    def __init__(self,scene,targets,search,budget,parent,xyz=None,quat=None):
        super().__init__(parent)
        self.scene,self.targets,self.search,self.budget=scene,targets,search,budget
        self.xyz=xyz
        self.quat=quat
        self.pose_result=None
        self.result=None
        self.error=""

    def run(self):
        try:
            options=dict(search=self.search,max_checks=self.budget,cancelled=self.isInterruptionRequested)
            if self.quat is not None:
                from .pose_ik import solve_pose
                found=solve_pose(self.scene,self.xyz,self.quat,cancelled=self.isInterruptionRequested)
                self.pose_result=found
                if found["ok"]:
                    self.result=plan(self.scene,found["targets"],**options)
                    self.result.pose_goal=(self.xyz,self.quat)
                else:
                    self.result=Plan(found["code"],found["reason"],scene=self.scene)
            elif self.xyz is None:
                self.result=plan(self.scene,self.targets,**options)
            else:
                self.result=plan_tool(self.scene,self.xyz,**options)
        except Exception as exc:
            self.error=str(exc)


class RehearsalJob(C.QThread):
    def __init__(self,shadow,plan,parent):
        super().__init__(parent)
        self.shadow,self.plan=shadow,plan
        self.report=None
        self.error=""

    def run(self):
        from .path_rehearsal import rehearse
        try:
            with self.shadow:
                self.report=rehearse(self.shadow,self.plan,self.isInterruptionRequested)
        except Exception as exc:
            self.error=str(exc)


def _configuration_route(scene,live,poses):
    from .configuration_space import ConfigurationSpace
    if any(set(p)!=set(scene.names) for p in poses):
        raise ValueError("路径缺少参与规划关节的完整记录，请重新试算。")
    same_axes=(len(scene.names)==2 and list(live.engine.tip_chain[:2])==list(scene.names)
               and all(scene.joints[n].kind=="hinge" for n in scene.names))
    if same_axes:
        space=ConfigurationSpace.from_frozen(scene)
    else:
        # A new two-axis slice needs the exact original pose of every joint and body.
        from numpy import array_equal
        d=live.engine.data
        if (not array_equal(d.qpos,scene.start_pose) or
                any(not array_equal(a,b) for a,b in zip((d.mocap_pos,d.mocap_quat),scene.start_mocap))):
            raise ValueError("冻结姿态已发生变化，请重新试算后再查看两轴构型。")
        space=ConfigurationSpace.from_session(live)
        for name in (n for n in scene.names if n not in space.names):
            at_start=scene.start_pose[scene.joints[name].q]
            if any(abs(p[name]-at_start)>1e-12 for p in poses):
                raise ValueError(f"这条路径中的 {name} 也在运动，{'、'.join(space.names)} 两个坐标无法完整表示。")
        # A pair ignored as rigidly connected remains fixed along this route.
        # Existing contact on such a pair may be classified differently in another slice.
        original={tuple(hit['pair']) for hit in scene.contacts(d)}
        chart={tuple(hit['pair']) for hit in space.point(space.start)['contacts']}
        if original!=chart:
            raise ValueError("两轴构型图与原规划对固定构件接触的判定不同，无法完整表示这条路线。")
    start=dict(zip(space.names,space.start))
    rows=[tuple(p.get(n,start[n]) for n in space.names) for p in poses]
    if any(not lo<=q<=hi for row in rows for q,(lo,hi) in zip(row,space.limits)):
        raise ValueError("路径姿态超出构型图的关节限位，请核对目标。")
    return space,rows


def hull(points):
    pts=sorted(set(points))
    def side(items):
        out=[]
        for p in items:
            while len(out)>=2:
                a,b=out[-2:]
                if (b[0]-a[0])*(p[1]-a[1])>(b[1]-a[1])*(p[0]-a[0]):
                    break
                out.pop()
            out.append(p)
        return out
    return side(pts)[:-1]+side(pts[::-1])[:-1]


class PathPlot(W.QWidget):
    moved=C.Signal(float,float)
    PAPER="#ffffff"
    INK="#252a30"
    PLANNED="#244b82"
    DIRECT="#875316"
    TRAVELLED="#24655c"
    HIT="#a32623"
    def __init__(self):
        super().__init__()
        self.setMinimumSize(360,270)
        self.axes=(0,1)
        self.scene=self.result=self.execution=None
        self.goal=None
        self.quat=None
        self.transform=self.drag=None
        self.editable=False

    def mousePressEvent(self,event):
        if self.editable and self.goal is not None and self.transform and event.button()==C.Qt.MouseButton.LeftButton:
            self.drag=self.transform
            self._move(event.position())
            event.accept()
            return
        super().mousePressEvent(event)

    def _move(self,pos):
        scale,x,y=self.drag
        self.moved.emit(x+(pos.x()-self.width()/2)/scale,y-(pos.y()-self.height()/2)/scale)

    def mouseMoveEvent(self,event):
        if self.drag:
            self._move(event.position())
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self,event):
        if self.drag:
            self._move(event.position())
            self.drag=None
            self.update()
        else:
            super().mouseReleaseEvent(event)

    def paintEvent(self,event):
        p=G.QPainter(self)
        p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(),G.QColor(self.PAPER))
        p.setPen(G.QColor(self.INK))
        if self.scene is None or (self.result is None and self.goal is None):
            self.transform=None
            p.drawText(self.rect(),C.Qt.AlignmentFlag.AlignCenter,"填写关节目标后试算路径")
            return
        s,r=self.scene,self.result
        i,j=self.axes
        actual=self.execution.trace if self.execution else []
        extent=([*r.direct,*r.trace] if r else [])+[s.tip_start]+actual
        if self.goal is not None:
            extent.append(self.goal)
        if r and r.ik:
            extent.append(r.ik.best_xyz)
        for kind,name,corners in s.boxes:
            if kind!="table":
                extent.extend(corners)
        for hit in (r.hits[:1] if r else []):
            extent.append(hit["tip"])
            extent.extend(c["pos"] for c in hit["contacts"])
        xmin,xmax=min(q[i] for q in extent),max(q[i] for q in extent)
        ymin,ymax=min(q[j] for q in extent),max(q[j] for q in extent)
        scale=min((self.width()-100)/max(.04,xmax-xmin),(self.height()-85)/max(.04,ymax-ymin))
        self.transform=self.drag or (scale,(xmax+xmin)/2,(ymin+ymax)/2)
        scale,cx,cy=self.transform
        def pos(q):
            return C.QPointF(self.width()/2+(q[i]-cx)*scale,self.height()/2-(q[j]-cy)*scale)
        for kind,name,corners in sorted(s.boxes,key=lambda box:box[0]!="table"):
            polys=hull([(q[i],q[j]) for q in corners])
            if not polys:
                continue
            points=[next(q for q in corners if (q[i],q[j])==xy) for xy in polys]
            p.setPen(G.QPen(G.QColor("#aab1b9" if kind=="table" else "#72675c"),1))
            p.setBrush(G.QColor({"obstacle":"#d8c9ba","block":"#e4ddca","table":"#f1f2f3"}[kind]))
            p.drawPolygon(G.QPolygonF([pos(q) for q in points]))
            if kind!="table":
                center=pos([sum(q[k] for q in corners)/len(corners) for k in range(3)])
                p.setPen(G.QColor(self.INK))
                p.drawText(center+C.QPointF(4,-5),name)
        def line(points,color,width,style=C.Qt.PenStyle.SolidLine):
            if len(points)>1:
                p.setPen(G.QPen(G.QColor(color),width,style))
                p.setBrush(C.Qt.BrushStyle.NoBrush)
                p.drawPolyline(G.QPolygonF([pos(q) for q in points]))
        if r:
            line(r.trace,self.PLANNED,4)
            line(r.direct,self.DIRECT,1.5,C.Qt.PenStyle.DashLine)
        line(actual,self.TRAVELLED,2.5,C.Qt.PenStyle.DotLine)
        if r and r.hits:
            h=r.hits[0]
            q=pos(h["tip"])
            p.setPen(G.QPen(G.QColor(self.HIT),2))
            for dx in (-1,1):
                p.drawLine(q+C.QPointF(dx*5,-5),q+C.QPointF(-dx*5,5))
        fixed_target=(self.quat is not None and self.goal is not None and
                      (pos(s.tip_start)-pos(self.goal)).manhattanLength()<18)
        if r and r.trace and not fixed_target:
            for text,q in (("起点",r.trace[0]),("终点",r.trace[-1])):
                p.setPen(G.QColor(self.INK))
                p.setBrush(G.QColor(self.PAPER))
                if text=="起点":
                    p.drawEllipse(pos(q),4,4)
                else:
                    p.drawRect(C.QRectF(pos(q)-C.QPointF(4,4),C.QSizeF(8,8)))
                p.drawText(pos(q)+C.QPointF(6,18),text)
        if self.goal is not None:
            if r and r.ik and r.ik.code!="solved":
                line([r.ik.best_xyz,self.goal],"#60656c",1,C.Qt.PenStyle.DotLine)
                p.setPen(G.QColor(self.INK))
                p.setBrush(G.QColor("#a5adb5"))
                p.drawEllipse(pos(r.ik.best_xyz),3,3)
                if (pos(r.ik.best_xyz)-pos(self.goal)).manhattanLength()>35:
                    p.drawText(pos(r.ik.best_xyz)+C.QPointF(7,16),"最近求得位置")
            q=pos(self.goal)
            p.setPen(G.QPen(G.QColor("#343b45"),2))
            p.setBrush(C.Qt.BrushStyle.NoBrush)
            p.drawEllipse(q,6,6)
            p.drawLine(q+C.QPointF(-10,0),q+C.QPointF(10,0))
            p.drawLine(q+C.QPointF(0,-10),q+C.QPointF(0,10))
            p.drawText(q+C.QPointF(8,-8),"定点转向" if fixed_target else "目标")
            if self.quat is not None:
                draw_axes(p,self.width(),s.tip_start_quat,self.quat)
        p.setPen(G.QColor(self.INK))
        p.drawText(13,22,f"世界 {'XYZ'[i]}–{'XYZ'[j]}    端点轨迹")
        maximum=94/scale
        decade=10**floor(log10(maximum))
        size=max(n*decade for n in (1,2,5) if n*decade<=maximum)
        right=self.width()-14
        p.drawLine(C.QPointF(right-size*scale,31),C.QPointF(right,31))
        p.drawText(C.QRectF(right-105,6,105,21),C.Qt.AlignmentFlag.AlignRight,f"{size*1000:g} mm")
        self._legend(p)

    def _legend(self,p):
        entries=(("规划",self.PLANNED,C.Qt.PenStyle.SolidLine),
                 ("直线检查",self.DIRECT,C.Qt.PenStyle.DashLine),
                 ("实际",self.TRAVELLED,C.Qt.PenStyle.DotLine),
                 ("首次受阻",self.HIT,None))
        metrics=p.fontMetrics()
        row_h=metrics.height()+4
        x,y=10,0
        positions=[]
        for label,color,style in entries:
            width=23+metrics.horizontalAdvance(label)+14
            if x>10 and x+width>self.width():
                x,y=10,y+row_h
            positions.append((x,y,label,color,style))
            x+=width
        top=self.height()-row_h-y-3
        p.fillRect(C.QRectF(0,top,self.width(),self.height()-top),G.QColor(self.PAPER))
        for x,y,label,color,style in positions:
            mid=top+y+row_h/2
            if style is None:
                p.setPen(G.QPen(G.QColor(color),2))
                for sign in (-1,1):
                    p.drawLine(C.QPointF(x+9-4,mid-sign*4),C.QPointF(x+9+4,mid+sign*4))
            else:
                p.setPen(G.QPen(G.QColor(color),2,style))
                p.drawLine(C.QPointF(x,mid),C.QPointF(x+18,mid))
            p.setPen(G.QColor(self.INK))
            p.drawText(C.QRectF(x+23,top+y,metrics.horizontalAdvance(label)+4,row_h),
                       C.Qt.AlignmentFlag.AlignLeft|C.Qt.AlignmentFlag.AlignVCenter,label)


class PlanningWindow(W.QMainWindow):
    def __init__(self,host):
        super().__init__(host)
        self.preview_window=None
        self.snapshot_time=0.
        self.snapshot_generation=self.snapshot_command=None
        self.host=host
        self.bound=None
        self.preview_scene=None
        self.worker=self.scene=self.result=self.execution=None
        self.shadow_job=self.last_rehearsal=None
        self.closing=False
        self.reach_window=None
        self.setWindowTitle("避障路径试算 · ArmStudio")
        self.resize(1000,660)
        body=W.QWidget()
        self.setCentralWidget(body)
        layout=W.QVBoxLayout(body)
        self.title=W.QLabel()
        layout.addWidget(self.title)
        split=W.QSplitter()
        fields=W.QWidget()
        left=W.QVBoxLayout(fields)
        left.setContentsMargins(0,0,4,0)
        self.mode=W.QComboBox()
        self.mode.setObjectName("planningMode")
        self.mode.addItems(["具名关节目标","末端 · 世界 XYZ","末端 · 物体中心 + 世界偏移","末端 · 世界 XYZ 与朝向"])
        left.addWidget(self.mode)
        self.cart=W.QWidget()
        cart=W.QVBoxLayout(self.cart)
        cart.setContentsMargins(0,0,0,0)
        self.object_box=W.QComboBox()
        self.object_box.setObjectName("planningObject")
        cart.addWidget(self.object_box)
        self.xyz=[]
        axes=W.QFormLayout()
        for name in "XYZ":
            field=W.QDoubleSpinBox()
            field.setObjectName("planning"+name)
            field.setRange(-1e9,1e9)
            field.setDecimals(3)
            field.setSuffix(" mm")
            axes.addRow(name,field)
            self.xyz.append(field)
        cart.addLayout(axes)
        self.orientation=Orientation()
        cart.addWidget(self.orientation)
        self.orientation.hide()
        self.get_tip=self._button("取当前末端","planningUseTip",self._take_tip)
        cart.addWidget(self.get_tip)
        self.cart_hint=W.QLabel()
        self.cart_hint.setWordWrap(True)
        cart.addWidget(self.cart_hint)
        left.addWidget(self.cart)
        self.cart.hide()
        self.table=W.QTableWidget(0,3)
        self.table.setObjectName("planningJoints")
        self.table.setHorizontalHeaderLabels(["参与关节","当前反馈","目标"])
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setMinimumSectionSize(94)
        # 嵌入窄区域时优先保留可编辑的目标列，避免用 ±1e9 的输入宽度分配空间。
        self.table.horizontalHeader().setSectionResizeMode(2, W.QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumWidth(316)
        left.addWidget(self.table,1)
        self.table.itemChanged.connect(self._invalidate)
        budget=W.QHBoxLayout()
        budget.addWidget(W.QLabel("几何检查预算"))
        self.budget=W.QSpinBox()
        self.budget.setRange(50,200000)
        self.budget.setValue(18000)
        self.budget.setToolTip("达到次数或 5 秒时结束本次搜索")
        budget.addWidget(self.budget)
        left.addLayout(budget)
        actions=W.QHBoxLayout()
        self.line_button=self._button("检查直线","planningDirect",lambda:self.trial(False))
        self.search_button=self._button("搜索绕行","planningSearch",lambda:self.trial(True))
        actions.addWidget(self.line_button)
        actions.addWidget(self.search_button)
        left.addLayout(actions)
        split.addWidget(fields)
        right=W.QWidget()
        right_layout=W.QVBoxLayout(right)
        right_layout.setContentsMargins(5,0,0,0)
        toolbar=W.QHBoxLayout()
        toolbar.addWidget(W.QLabel("冻结场景"))
        toolbar.addStretch()
        self.preview_button=self._button("三维查看…","planningViewGeometry",self.show_preview)
        toolbar.addWidget(self.preview_button)
        self.cspace_button=W.QToolButton()
        self.cspace_button.setObjectName("planningConfiguration")
        self.cspace_button.setText("在构型图中查看")
        self.cspace_button.setPopupMode(W.QToolButton.MenuButtonPopup)
        self.cspace_button.setToolTip("在主工作台同步浏览关节角与世界坐标。下拉可切换直线、绕行。")
        routes=W.QMenu(self.cspace_button)
        self.direct_chart=routes.addAction("查看原关节直线")
        self.detour_chart=routes.addAction("查看规划绕行")
        self.direct_chart.triggered.connect(lambda:self.show_configuration(False))
        self.detour_chart.triggered.connect(lambda:self.show_configuration(True))
        self.cspace_button.setMenu(routes)
        self.cspace_button.clicked.connect(lambda:self.show_configuration(self.result is not None and self.result.code=="detour"))
        toolbar.addWidget(self.cspace_button)
        self.view=W.QComboBox()
        for label,axes in (("俯视 XY",(0,1)),("正视 XZ",(0,2)),("侧视 YZ",(1,2))):
            self.view.addItem(label,axes)
        self.view.currentIndexChanged.connect(self._projection)
        toolbar.addWidget(self.view)
        right_layout.addLayout(toolbar)
        self.plot=PathPlot()
        self.plot.setObjectName("planningPlot")
        self.plot.moved.connect(self._move_target)
        right_layout.addWidget(self.plot,1)
        split.addWidget(right)
        split.setSizes([300,635])
        layout.addWidget(split,1)
        self.detail=W.QLabel("选择可参与运动的主动关节，填写目标后试算。")
        self.detail.setObjectName("planningStatus")
        self.detail.setWordWrap(True)
        self.detail.setTextFormat(C.Qt.TextFormat.PlainText)
        layout.addWidget(self.detail)
        self.contacts=W.QLabel()
        self.contacts.setWordWrap(True)
        self.contacts.setTextFormat(C.Qt.TextFormat.PlainText)
        layout.addWidget(self.contacts)
        explain=W.QLabel("每段按关节增量 ≤1.5° / 1.5 mm 采样。狭小障碍可能落在采样之间；执行时逐个物理步检查实际接触。")
        explain.setWordWrap(True)
        layout.addWidget(explain)
        bar=W.QHBoxLayout()
        self.refresh=self._button("读取当前姿态","planningRefresh",self.refresh_inputs)
        self.reach_button=self._button("工作空间采样…","planningReachMap",self.open_reach)
        self.execute=self._button("执行已检查路径","planningExecute",self.run_result)
        self.rehearse_button=W.QToolButton()
        self.rehearse_button.setText("副本试跑")
        self.rehearse_button.setObjectName("planningRehearse")
        self.rehearse_button.setToolTip("在当前求解器状态的独立副本上逐物理步试跑，并保存可回放的记录")
        self.rehearse_button.setPopupMode(W.QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        menu=W.QMenu(self.rehearse_button)
        self.open_rehearsal=menu.addAction("查看上次试跑的三维记录")
        self.open_rehearsal.triggered.connect(self.replay_rehearsal)
        self.rehearse_button.setMenu(menu)
        self.rehearse_button.clicked.connect(self.start_rehearsal)
        self.abort=self._button("中止","planningCancel",self.cancel)
        bar.addWidget(self.refresh)
        bar.addWidget(self.reach_button)
        bar.addStretch()
        bar.addWidget(self.abort)
        bar.addWidget(self.rehearse_button)
        bar.addWidget(self.execute)
        layout.addLayout(bar)
        self.timer=C.QTimer(self,interval=20)
        self.timer.timeout.connect(self._tick)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.object_box.currentIndexChanged.connect(self._invalidate)
        self.orientation.changed.connect(self._invalidate)
        for spin in self.xyz:
            spin.valueChanged.connect(self._invalidate)
        self.refresh_inputs()
        self.timer.start()

    def _button(self,title,name,callback):
        b=W.QPushButton(title)
        b.setObjectName(name)
        b.clicked.connect(callback)
        return b

    def _projection(self):
        self.plot.axes=tuple(self.view.currentData())
        self.plot.update()

    def open_reach(self):
        if self.reach_window is None:
            from .workbench_reach_map import ReachMapWindow
            self.reach_window=ReachMapWindow(self)
        self.reach_window.show()
        self.reach_window.raise_()
        self.reach_window.activateWindow()
        return self.reach_window

    def set_sampled_goal(self,names,values):
        """接收地图格中真实采过的具名关节目标，交给正常路径检查。"""
        goals=dict(zip(names,values))
        self.mode.setCurrentIndex(0)
        with C.QSignalBlocker(self.table):
            for i in range(self.table.rowCount()):
                name=self.table.item(i,0)
                active=name.text() in goals
                name.setCheckState(C.Qt.CheckState.Checked if active else C.Qt.CheckState.Unchecked)
                if active:
                    spin=self.table.cellWidget(i,2)
                    with C.QSignalBlocker(spin):
                        spin.setValue(goals[name.text()]*spin.property("factor"))
        self._invalidate()
        self.detail.setText("已带入所选样本的关节构型，可检查直线或搜索绕行。")

    def _set_xyz(self,metres):
        for spin,value in zip(self.xyz,metres):
            with C.QSignalBlocker(spin):
                spin.setValue(1000*float(value))

    def trial_world_point(self,metres,session):
        """A registered image point enters the same frozen Cartesian path trial as typed XYZ."""
        if self.host.session is not session or self.worker or (self.execution and not self.execution.done):
            raise ValueError("规划会话已变更或正忙，请先结束本次试算")
        if self.bound is not session:
            self.refresh_inputs()
        if not self.targets():
            raise ValueError("该场景没有已勾选的主动关节，无法试算")
        self.mode.setCurrentIndex(1)
        self._set_xyz(metres)
        self.trial(False)

    def _object(self):
        return self.object_box.currentText() if self.mode.currentIndex()==2 else None

    def _coordinates(self):
        return [spin.value()/1000 for spin in self.xyz]

    def _take_tip(self):
        state=self.bound.state()
        origin=state["objects"].get(self._object(),(0,0,0))
        self._set_xyz([a-b for a,b in zip(state["tip"]["pos"],origin)])
        if self.mode.currentIndex()==3:
            self.orientation.set_value(state["tip"]["quat"])
        self.preview_scene=None
        self._invalidate()

    def _mode_changed(self):
        index=self.mode.currentIndex()
        self.cart.setVisible(index>0)
        self.object_box.setVisible(index==2)
        self.orientation.setVisible(index==3)
        self.table.setColumnHidden(2,index>0)
        if index in (1,3):
            self._take_tip()
        else:
            self._set_xyz((0,0,0))
            self._invalidate()

    def _preview(self):
        self.plot.goal=None
        self.plot.quat=None
        if not self.mode.currentIndex() or not self.table.rowCount():
            return
        if self.preview_scene is None:
            self.preview_scene=FrozenScene(self.bound)
        self.plot.scene=self.preview_scene
        goal=world_goal(self.preview_scene,self._coordinates(),self._object())
        self.plot.goal=goal.tolist()
        values=" / ".join(f"{v*1000:.2f}" for v in goal)
        if self.mode.currentIndex()==3:
            self.plot.quat=self.orientation.value()
            self.cart_hint.setText(f"世界 XYZ {values} mm\n红、绿、蓝为目标工具的 X、Y、Z 轴。")
        else:
            self.cart_hint.setText(f"仅位置 · 世界 XYZ {values} mm\n在图中拖动可改变投影面内的目标。")

    def _move_target(self,u,v):
        if not self.plot.editable or self.plot.goal is None:
            return
        origin=self.preview_scene.objects.get(self._object(),(0.,0.,0.))
        for axis,value in zip(self.plot.axes,(u,v)):
            with C.QSignalBlocker(self.xyz[axis]):
                self.xyz[axis].setValue((value-origin[axis])*1000)
        self._invalidate()

    def _invalidate(self,*_):
        if self.worker or self.shadow_job or self.execution and not self.execution.done:
            return
        self.close_preview()
        self.scene=self.result=self.execution=None
        self.plot.scene=self.plot.result=self.plot.execution=None
        self.plot.update()
        self.contacts.clear()
        self.detail.setText("请检查当前目标。")
        try:
            self._preview()
        except ValueError as exc:
            self.detail.setText(str(exc))
        self._controls()

    def refresh_inputs(self):
        s=self.host.session
        if self.bound is not s:
            self.last_rehearsal=None
        self.bound=s
        self.preview_scene=None
        self.object_box.blockSignals(True)
        self.object_box.clear()
        self.object_box.addItems([o["name"] for o in s.project.data["scene"]])
        block=next((o["name"] for o in s.project.data["scene"] if o["kind"]=="block"),None)
        if block:
            self.object_box.setCurrentText(block)
        self.object_box.blockSignals(False)
        self._set_xyz(s.pose()["pos"] if self.mode.currentIndex() in (1,3) else (0,0,0))
        if self.mode.currentIndex()==3:
            self.orientation.set_value(s.pose()["quat"])
        rows=[(n,d) for n,d in s.joints().items() if d["target"] is not None]
        preset=s.project.data.get("planning_targets",{})
        self.title.setText(f"{s.project.data['name']}    ·    姿态采集 {s.clock:.3f} s")
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        for i,(n,d) in enumerate(rows):
            hinge=d["kind"]=="hinge"
            factor=degrees(1) if hinge else 1000.
            unit="°" if hinge else " mm"
            name=W.QTableWidgetItem(n)
            name.setFlags(C.Qt.ItemFlag.ItemIsUserCheckable|C.Qt.ItemFlag.ItemIsSelectable|C.Qt.ItemFlag.ItemIsEnabled)
            name.setCheckState(C.Qt.CheckState.Checked)
            self.table.setItem(i,0,name)
            feedback=W.QTableWidgetItem(f"{d['value']*factor:.3f}{unit}")
            feedback.setFlags(C.Qt.ItemFlag.ItemIsEnabled|C.Qt.ItemFlag.ItemIsSelectable)
            self.table.setItem(i,1,feedback)
            spin=W.QDoubleSpinBox()
            spin.setObjectName("planningGoal_"+n)
            spin.setDecimals(4)
            lo,hi=d["minimum"]*factor,d["maximum"]*factor
            spin.setRange(min(lo,-1e9),max(hi,1e9))
            spin.setToolTip(f"允许范围 {lo:g} 至 {hi:g}{unit}")
            spin.setSuffix(unit)
            spin.setValue(preset.get(n,d["target"])*factor)
            spin.setProperty("factor",factor)
            spin.valueChanged.connect(self._invalidate)
            self.table.setCellWidget(i,2,spin)
        self.table.blockSignals(False)
        self._invalidate()
        self.detail.setText("选择关节、填写目标后检查直线或搜索绕行。" if rows else "此模型没有具名主动关节。")
        self._controls()

    def targets(self):
        goals={}
        for i in range(self.table.rowCount()):
            name=self.table.item(i,0)
            if name and name.checkState()==C.Qt.CheckState.Checked:
                w=self.table.cellWidget(i,2)
                j=self.bound.engine._joints[name.text()]
                val=w.value()/w.property("factor")
                # An exact bound may have been rounded to the last displayed decimal.
                epsilon=.51*10**(-w.decimals())/w.property("factor")
                if j.minimum-epsilon<=val<=j.maximum+epsilon:
                    val=min(j.maximum,max(j.minimum,val))
                goals[name.text()]=val
        return goals

    def _controls(self):
        busy=bool(self.worker or self.shadow_job or (self.execution and not self.execution.done))
        self.refresh.setEnabled(not busy)
        self.reach_button.setEnabled(not busy and self.table.rowCount()>0)
        self.table.setEnabled(not busy)
        self.budget.setEnabled(not busy)
        self.mode.setEnabled(not busy)
        self.cart.setEnabled(not busy)
        self.plot.editable=not busy and self.mode.currentIndex()>0
        self.plot.setCursor(C.Qt.CursorShape.CrossCursor if self.plot.editable else C.Qt.CursorShape.ArrowCursor)
        for b in (self.line_button,self.search_button):
            b.setEnabled(not busy and self.table.rowCount()>0 and
                         (self.mode.currentIndex()!=3 or self.plot.quat is not None))
        self.abort.setEnabled(busy)
        self.execute.setEnabled(not busy and bool(self.result and self.result.ok) and self.execution is None)
        self.rehearse_button.setEnabled(not busy and bool(self.result and self.result.ok or self.last_rehearsal))
        self.open_rehearsal.setEnabled(self.last_rehearsal is not None)
        self.preview_button.setEnabled(not self.worker and bool(self.result and (self.result.points or self.result.hits)))
        self.cspace_button.setEnabled(not busy and self.result is not None)
        self.detour_chart.setEnabled(bool(self.result and self.result.code=="detour"))

    def show_configuration(self, detour):
        result,scene,live=self.result,self.scene,self.host.session
        try:
            if self.worker or self.shadow_job or self.execution and not self.execution.done:
                raise ValueError("请等当前试算、试跑或路径执行结束。")
            if self.bound is not live or result is None or scene is None or result.scene is not scene:
                raise ValueError("工程或规划快照已改变，请重新试算。")
            reason=scene.stale(live)
            if reason:
                raise ValueError(reason)
            if (self.snapshot_generation!=live.reset_generation or self.snapshot_command!=live.command_timestamp):
                raise ValueError("现场已复位或有新关节命令，请重新试算。")
            if self.snapshot_time!=live.clock:
                raise ValueError("现场仿真时钟已前进，请暂停后重新试算。")
            if detour:
                if result.code!="detour" or len(result.points)<2:
                    raise ValueError("本次没有已通过的绕行路径。")
                poses=result.points
                title="规划绕行"
            else:
                poses=result.straight_knots()
                if not poses:
                    raise ValueError("本次没有已检查的关节直线，请先核对目标并试算。")
                title="原关节直线"
            space,rows=_configuration_route(scene,live,poses)
            dock=self.host.show_tool("cspace")
            dock.show_segments(space,rows,title)
            self.detail.setText(f"构型图已显示{title}，可拖动滑块查看对应世界坐标。")
            # Keep the result when returning via Tools, but uncover the main chart.
            self.showMinimized()
            self.host.raise_()
            self.host.activateWindow()
        except (ValueError,RuntimeError) as exc:
            self.detail.setText(str(exc))

    def close_preview(self):
        if self.preview_window is not None:
            self.preview_window.close()
            self.preview_window.deleteLater()
            self.preview_window=None

    def show_preview(self):
        from .planning_preview import PlanningPreview
        if self.preview_window is None or not self.preview_window.isVisible():
            self.close_preview()
            self.preview_window=PlanningPreview(self)
        self.preview_window.show()
        self.preview_window.raise_()
        self.preview_window.activateWindow()

    def trial(self,search):
        if self.worker or self.bound is not self.host.session:
            return
        self._invalidate()
        try:
            targets=self.targets()
            self.scene=FrozenScene(self.bound,targets)
            self.snapshot_time=self.bound.clock
            self.snapshot_generation=self.bound.reset_generation
            self.snapshot_command=self.bound.command_timestamp
            xyz=None
            if self.mode.currentIndex():
                self.preview_scene=self.scene
                self._preview()
                xyz=self.plot.goal
            for i in range(self.table.rowCount()):
                name=self.table.item(i,0).text()
                j=self.scene.joints[name]
                w=self.table.cellWidget(i,2)
                with C.QSignalBlocker(self.table):
                    self.table.item(i,1).setText(f"{self.scene.start_pose[j.q]*w.property('factor'):.3f}{w.suffix()}")
            self.title.setText(f"{self.bound.project.data['name']}    ·    冻结时刻 {self.bound.clock:.3f} s")
            quat=self.orientation.value() if self.mode.currentIndex()==3 else None
            self.worker=PlanJob(self.scene,targets,search,self.budget.value(),self,xyz,quat)
            self.worker.finished.connect(self._finished)
            self.worker.start()
            self.detail.setText("正在检查冻结场景…")
        except Exception as exc:
            self.detail.setText(str(exc))
        self._controls()

    def _finished(self):
        job=self.worker
        if job is None:
            return
        self.worker=None
        self.result=job.result
        job.deleteLater()
        if self.closing:
            self.close()
            return
        if self.host.session is not self.bound:
            self.refresh_inputs()
            return
        if self.result is None:
            self.detail.setText(job.error or "试算已结束")
        else:
            r=self.result
            detail=f"{r.message}   ·   {r.checks} 次几何检查   ·   {len(r.points)} 个路径点"
            if job.pose_result:
                pose=job.pose_result
                self.cart_hint.setText(f"位姿逆解    平移误差 {pose['error_m']*1000:.3f} mm"
                                       f"    朝向误差 {degrees(pose['error_rad']):.3f}°")
            if r.ik:
                ik=r.ik
                names="、".join(ik.names) or "无"
                xyz=" / ".join(f"{v*1000:.2f}" for v in ik.goal)
                self.cart_hint.setText(f"世界 XYZ {xyz} mm\n仅位置 · 位置链 {names}\n起态瞬时平移自由度 {ik.rank} / 3")
                if ik.code=="solved":
                    detail=f"逆解可达 · 位置残差 {ik.residual*1000:.3f} mm\n"+detail
                else:
                    detail=f"{ik.reason} · 位置残差 {ik.residual*1000:.3f} mm"
            self.detail.setText(detail)
            if r.hits and r.hits[0]["limit"]:
                self.contacts.setText(f"首次受阻 · 从动关节 {r.hits[0]['limit']} 超限")
            elif r.hits:
                info=r.hits[0]["contacts"][0]
                label="直线首次受阻" if r.code=="detour" else "首次受阻"
                self.contacts.setText(f"{label} · {KIND_LABEL[info['kind']]}  {' ↔ '.join(info['pair'])}    "
                                      f"几何间距 {info['distance']*1000:.3f} mm")
        self.plot.scene,self.plot.result=self.scene,self.result
        self.plot.update()
        self._controls()

    def run_result(self):
        if self.host.runner.active:
            self.detail.setText("当前脚本正在运行，请结束后再次执行。")
            return
        try:
            self.execution=CheckedExecution(self.scene,self.result,self.host.session)
            self.plot.execution=self.execution
            self.last_wall=monotonic()
            self.detail.setText("正在逐步执行与观测…")
        except Exception as exc:
            self.detail.setText(str(exc))
        self._controls()

    def start_rehearsal(self):
        from .path_rehearsal import prepare
        if self.shadow_job:
            return
        if self.result is None or not self.result.ok:
            self.replay_rehearsal()
            return
        try:
            if self.host.runner.active:
                raise ValueError("请在当前脚本结束后取得试跑起态")
            shadow=prepare(self.host.session,self.scene,self.result)
            self.shadow_job=RehearsalJob(shadow,self.result,self)
            self.shadow_job.finished.connect(self._rehearsed)
            self.detail.setText("正在副本上试跑并检查每个物理步…")
            self.shadow_job.start()
        except Exception as exc:
            self.detail.setText(str(exc))
        self._controls()

    def _rehearsed(self):
        job=self.shadow_job
        self.shadow_job=None
        job.deleteLater()
        if self.closing:
            self.close()
            return
        if self.bound is not self.host.session:
            self.refresh_inputs()
            return
        if job.report:
            self.last_rehearsal=r=job.report
            self.detail.setText(f"副本试跑 · {r.message}\n相对计划末端 {r.tip_error_mm:.3f} mm · "
                                "从副本试跑下拉菜单查看三维记录")
        else:
            self.detail.setText(job.error)
        self._controls()

    def replay_rehearsal(self):
        if self.last_rehearsal:
            r=self.last_rehearsal
            self.host.show_tool("replay").open_at(r.log,0,round(r.end,8))

    def cancel(self):
        if self.worker:
            self.worker.requestInterruption()
        elif self.shadow_job:
            self.shadow_job.requestInterruption()
        elif self.execution and not self.execution.done:
            self.execution.stop()
            self.detail.setText(self.execution.message)
        self._controls()

    def _tick(self):
        if self.bound is not self.host.session:
            if self.worker:
                self.worker.requestInterruption()
            elif self.shadow_job:
                self.shadow_job.requestInterruption()
            else:
                self.execution=None
                self.refresh_inputs()
            return
        x=self.execution
        if x and not x.done:
            now=monotonic()
            n=min(32,int((now-self.last_wall)/self.bound.dt))
            if n:
                self.last_wall=now
            if self.host.runner.active:
                x.stop("脚本已接管仿真")
            for _ in range(n):
                x.step()
                if x.done:
                    break
            self.plot.update()
            if x.done:
                self.detail.setText(x.message)
                self._controls()

    def closeEvent(self,event):
        self.close_preview()
        if self.reach_window is not None and not self.reach_window.close():
            event.ignore()
            return
        self.cancel()
        active=self.worker or self.shadow_job
        if active and active.isRunning() and not active.wait(400):
            self.closing=True
            event.ignore()
            return
        self.timer.stop()
        super().closeEvent(event)
