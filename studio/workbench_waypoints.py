"""Modeless joint waypoint editor. All motion is scheduled on the main fixed-step Session."""
from math import degrees, isclose, radians
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .waypoints import MAX_POINTS, Plan, TargetCurve, check_model, export_script


def shown(value, kind):
    return degrees(value) if kind=="hinge" else value*1000


def pose_from(joints, field):
    return {name:joint[field] for name,joint in joints.items() if joint["target"] is not None}


class CurvePlot(W.QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(145)
        self.curve = None
        self.name = ""
        self.kind = "hinge"
        self.actual = []
        self.cursor = 0.

    def paintEvent(self, event):
        p=G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        p.fillRect(self.rect(),G.QColor("#ffffff"))
        p.setPen(G.QColor("#393939"))
        if not self.curve or not self.name:
            p.drawText(self.rect(),C.Qt.AlignCenter,"添加有效路点以预览驱动目标曲线")
            return
        c,n=self.curve,self.name
        frames=[(t,pose[n]) for t,pose in self.actual]
        end=max(c.times[-1],frames[-1][0] if frames else 0.)
        vals=[q[n] for q in c.poses]+[v for _,v in frames]
        low,high=min(vals),max(vals)
        margin=max((high-low)*.12, .002 if self.kind=="hinge" else .0001)
        low-=margin
        high+=margin
        x0,x1,y0,y1=70,max(80,self.width()-22),28,max(38,self.height()-27)
        def xy(t,value):
            return C.QPointF(x0+(x1-x0)*t/end,y1-(y1-y0)*(value-low)/(high-low))
        p.setPen(G.QPen(G.QColor("#e0e0e0"),1))
        for f in (0.,.5,1.):
            y=int(y0+f*(y1-y0))
            p.drawLine(x0,y,x1,y)
        p.setPen(G.QColor("#393939"))
        unit="°" if self.kind=="hinge" else "mm"
        p.drawText(4,y0+5,f"{shown(high,self.kind):.2f}")
        p.drawText(4,y1+3,f"{shown(low,self.kind):.2f}")
        p.drawText(x0-4,y1+19,"0 s")
        p.drawText(x1-60,y1+19,f"{end:.3g} s")
        p.drawText(8,16,f"{n} ({unit})")
        def line(points,color,style=C.Qt.SolidLine):
            path=G.QPainterPath()
            for i,(t,v) in enumerate(points):
                if i:
                    path.lineTo(xy(t,v))
                else:
                    path.moveTo(xy(t,v))
            p.setPen(G.QPen(G.QColor(color),2,style))
            p.drawPath(path)
        times=sorted(set(c.times+[(i/240)*c.times[-1] for i in range(241)]))
        line(((t,c.value(n,t)) for t in times),"#0f62fe")
        line(frames,"#393939",C.Qt.DashLine)
        p.setPen(G.QColor("#0f62fe"))
        for t,pose in zip(c.times,c.poses):
            p.drawEllipse(xy(t,pose[n]),2.5,2.5)
        t=self.cursor*c.times[-1]
        p.setPen(G.QPen(G.QColor("#525252"),1,C.Qt.DotLine))
        x=xy(t,c.value(n,t)).x()
        p.drawLine(C.QPointF(x,y0),C.QPointF(x,y1))


class WaypointWindow(W.QDialog):
    updated = C.Signal()
    dismissed = C.Signal()

    def __init__(self, host):
        super().__init__(host,C.Qt.Window)
        self.host=host
        self.setWindowTitle("关节路点编排")
        self.resize(790,615)
        self.path = self.digest = self.run = None
        self.dirty = False
        self.retained = False
        self.loading = False
        self.session = None
        self.model = {}
        self.start_pose = {}
        self.limits = {}
        self.actual = []
        self.last_export = None
        layout=W.QVBoxLayout(self)
        def bar():
            row=W.QHBoxLayout()
            layout.addLayout(row)
            return row
        def button(row,label,fn):
            b=W.QPushButton(label)
            row.addWidget(b)
            b.clicked.connect(fn)
            return b
        row=bar()
        button(row,"新建",self.new)
        button(row,"打开…",self.open_dialog)
        button(row,"保存",self.save)
        button(row,"另存为…",lambda:self.save(other=True))
        self.recover_btn=button(row,"恢复草稿…",lambda:self.drafts.choose())
        self.recover_btn.setObjectName("recoverWaypointDraft")
        self.recover_btn.hide()
        self.export_btn=button(row,"导出 Python",self.export)
        self.fold_btn=button(row,"收回主窗口",self.fold)
        self.fold_btn.setToolTip("在三维视图下方保留这份路点，继续点选和拖动")
        row.addStretch()
        self.title=W.QLabel()
        row.addWidget(self.title)
        self.table=W.QTableWidget()
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(W.QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.Stretch)
        self.table.itemChanged.connect(self.edited)
        layout.addWidget(self.table,2)
        row=bar()
        self.capture_btn=button(row,"记录当前反馈",self.capture)
        self.up=button(row,"上移姿态",lambda:self.shift(-1))
        self.down=button(row,"下移姿态",lambda:self.shift(1))
        self.remove_btn=button(row,"移除所选",self.remove)
        row.addStretch()
        row.addWidget(W.QLabel("新增路点间隔"))
        self.spacing=W.QDoubleSpinBox()
        self.spacing.setRange(.001,86400.)
        self.spacing.setDecimals(3)
        self.spacing.setValue(1.)
        self.spacing.setSuffix(" s")
        row.addWidget(self.spacing)
        row=bar()
        row.addWidget(W.QLabel("关节"))
        self.axis=W.QComboBox()
        row.addWidget(self.axis)
        self.refresh_btn=button(row,"从当前目标刷新起点",self.refresh_start)
        row.addStretch()
        row.addWidget(W.QLabel("蓝色实线  计划目标    深灰虚线  执行时反馈"))
        self.plot=CurvePlot()
        layout.addWidget(self.plot,2)
        row=bar()
        self.slider=W.QSlider(C.Qt.Horizontal)
        self.slider.setRange(0,1000)
        row.addWidget(self.slider,1)
        self.cursor=W.QLabel()
        self.cursor.setMinimumWidth(165)
        row.addWidget(self.cursor)
        row=bar()
        self.execute_btn=button(row,"执行轨迹",self.execute)
        self.trial_btn=button(row,"三维试走",self.rehearse)
        self.trial_btn.setObjectName("trialWaypoints")
        self.trial_btn.setToolTip("暂停仿真，按当前路点和速度限制在独立副本试走，原工程不动")
        self.pause_btn=button(row,"暂停",self.pause_resume)
        self.stop_btn=button(row,"终止并保持",self.stop_owned)
        self.timing_btn=button(row,"速度与加速度…",self.configure_timing)
        row.addStretch()
        self.status=W.QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.timer=C.QTimer(self,interval=35)
        self.timer.timeout.connect(self.observe)
        self.axis.currentIndexChanged.connect(self.plot_update)
        self.slider.valueChanged.connect(self.plot_update)
        self.bind()
        self.timer.start()

    def retain(self):
        if not self.retained:
            self.retained = True
            self.host.tip_drag.strip.bind(self)

    def fold(self):
        self.retain()
        self.hide()
        self._reveal_view()
        self.host.raise_()
        self.host.activateWindow()

    def _reveal_view(self):
        if not self.host.viewport.isVisible():
            layout = self.host.workspace
            layout.pages.setCurrentIndex(layout.pages.findData("view"))

    def bind(self):
        from .waypoint_drafts import WaypointDrafts
        if hasattr(self,"drafts"):
            self.drafts.clear()
            self.drafts.timer.deleteLater()
        self.session=self.host.session
        self.project=self.host.project
        self.drafts=WaypointDrafts(self)
        self.drafts.refresh()
        self.model=self.session.waypoint_model()
        self.names=list(self.model["drives"])
        self.limits={}
        self.origin=""
        self.start_pose=pose_from(self.session.joints(),"target")
        self.axis.blockSignals(True)
        self.axis.clear()
        self.axis.addItems(self.names)
        self.axis.blockSignals(False)
        self.table.setColumnCount(len(self.names)+1)
        self.table.setHorizontalHeaderLabels(["到达时间 (s)"]+
            [f"{n} ({'°' if self.kind(n)=='hinge' else 'mm'})" for n in self.names])
        self.load_rows([])
        self.path=self.digest=None
        self.dirty=False
        self.actual=[]
        self.update_plan()
        self.status.setText("记录当前关节反馈，双击表格修改。时间从执行开始计，第一段起自当前驱动目标。")

    def kind(self, name):
        return self.model["drives"][name][0]

    def load_rows(self, rows):
        self.loading=True
        try:
            self.table.setRowCount(0)
            for when,pose in rows:
                self.append_row(when,pose)
        finally:
            self.loading=False

    def append_row(self, when, pose):
        i=self.table.rowCount()
        self.table.insertRow(i)
        for col,value in enumerate([when,*[pose[n] for n in self.names]]):
            label=format(value if not col else shown(value,self.kind(self.names[col-1])),".8g")
            item=W.QTableWidgetItem(label)
            item.setData(C.Qt.UserRole,(label,value))
            self.table.setItem(i,col,item)

    def plan(self):
        rows=[]
        for i in range(self.table.rowCount()):
            values=[]
            for col in range(self.table.columnCount()):
                item=self.table.item(i,col)
                raw=item.text().strip()
                try:
                    value=float(raw)
                except ValueError as exc:
                    raise ValueError(f"第 {i+1} 行第 {col+1} 列需要数值") from exc
                label,original=item.data(C.Qt.UserRole)
                if raw==label:
                    value=original
                elif col:
                    name=self.names[col-1]
                    kind,lo,hi=self.model["drives"][name]
                    value=radians(value) if kind=="hinge" else value/1000.
                    if isclose(value,lo,abs_tol=1e-13,rel_tol=0):
                        value=lo
                    elif isclose(value,hi,abs_tol=1e-13,rel_tol=0):
                        value=hi
                values.append(value)
            rows.append((values[0],dict(zip(self.names,values[1:]))))
        return Plan(self.model,rows,self.limits,self.origin).validate()

    def edited(self,*_):
        if not self.loading:
            self.dirty=True
            self.actual=[]
            self.update_plan()
            self.drafts.timer.start()
            if self.plot.curve:
                self.status.setText("路点修改已反映在目标曲线上")

    def update_plan(self):
        try:
            self.plot.curve=TargetCurve(self.start_pose,self.plan().timed(self.start_pose))
        except ValueError as exc:
            self.plot.curve=None
            self.status.setText(str(exc))
        self.title.setText((self.path.name if self.path else "未命名路点")+(" *" if self.dirty else ""))
        self.timing_btn.setText("速度与加速度 ✓" if self.limits else "速度与加速度…")
        self.plot_update()
        self.controls()
        self.updated.emit()

    def controls(self):
        idle=self.run is None
        valid=self.plot.curve is not None
        match=self.session is self.host.session
        self.table.setEditTriggers(W.QAbstractItemView.DoubleClicked|W.QAbstractItemView.EditKeyPressed if idle else W.QAbstractItemView.NoEditTriggers)
        for b in (self.up,self.down,self.remove_btn):
            b.setEnabled(idle and self.table.rowCount()>0)
        self.capture_btn.setEnabled(idle and match and bool(self.names))
        self.execute_btn.setEnabled(idle and match and valid)
        self.trial_btn.setEnabled(idle and match and valid)
        self.export_btn.setEnabled(idle and match and valid)
        self.refresh_btn.setEnabled(idle and match)
        self.recover_btn.setEnabled(idle and match)
        self.timing_btn.setEnabled(idle and match and bool(self.names))
        self.stop_btn.setEnabled(not idle)
        self.pause_btn.setEnabled(not idle)
        self.pause_btn.setText("继续" if not idle and self.session.status=="paused" else "暂停")

    def plot_update(self,*_):
        name=self.axis.currentText()
        self.plot.name=name
        self.plot.actual=self.actual
        self.plot.cursor=self.slider.value()/1000.
        if self.plot.curve and name:
            self.plot.kind=self.kind(name)
            t=self.plot.cursor*self.plot.curve.times[-1]
            value=shown(self.plot.curve.value(name,t),self.kind(name))
            unit="°" if self.kind(name)=="hinge" else "mm"
            self.cursor.setText(f"目标  {t:.3f} s    {value:.3f} {unit}")
        else:
            self.cursor.clear()
        self.plot.update()

    def capture(self):
        if self.run or self.host.session is not self.session:
            return
        try:
            if self.table.rowCount()>=MAX_POINTS:
                raise ValueError("已到路点数量上限")
            t=self.plan().points[-1][0] if self.table.rowCount() else 0.
            pose=pose_from(self.session.joints(),"value")
            when=t+self.spacing.value()
            self.loading=True
            try:
                self.append_row(when,pose)
            finally:
                self.loading=False
            self.table.selectRow(self.table.rowCount()-1)
            self.edited()
            detail="" if self.plot.curve else "；"+self.status.text()+"，请在表格内修正"
            self.status.setText(f"已记录仿真 {self.session.clock:.3f} s 的实际反馈"+detail)
        except (ValueError,RuntimeError) as exc:
            self.status.setText(str(exc))

    def append_targets(self, targets, *, interval=None, check_route=False):
        """把主视口核准的拖动目标追加为路点。只改草稿，单位为 rad 或 m。"""
        if self.run or self.host.session is not self.session:
            raise ValueError("请先结束轨迹，或在当前模型中打开路点表")
        if not isinstance(targets, dict) or not targets or not targets.keys() <= self.model["drives"].keys():
            raise ValueError("请传入当前模型的主动关节目标")
        pose = pose_from(self.session.joints(), "target")
        pose.update(targets)
        rows = self.plan().points if self.table.rowCount() else []
        when = (rows[-1][0] if rows else 0.) + (self.spacing.value() if interval is None else interval)
        Plan(self.model, [*rows, (when, pose)], self.limits).validate()
        snapshot = rows, self.dirty, self.table.currentRow()
        if check_route:
            from .waypoint_strip import check_append_route
            check_model(self.session,self.model)
            check_append_route(self.session,rows[-1][1] if rows else None,pose,known=self.host.tip_drag.known_contacts())
        self.loading = True
        try:
            self.append_row(when, pose)
        finally:
            self.loading = False
        number = self.table.rowCount()
        self.table.selectRow(number-1)
        self.edited()
        if self.retained and check_route:
            self.host.tip_drag.strip.remember_edit(snapshot)
        self.status.setText(f"已追加草稿第 {number} 点，计划在 {when:g} s 到达。请保存路点。")
        self.drafts.flush()
        return number

    def replace_targets(self, row, targets):
        if self.run or self.host.session is not self.session:
            raise ValueError("请先结束轨迹，或在当前模型中打开路点表")
        rows = self.plan().points
        if not 0<=row<len(rows):
            raise ValueError("请先选择要更新的路点")
        from .waypoint_strip import check_segment
        pose = {**rows[row][1],**targets}
        changed = rows.copy()
        changed[row] = (rows[row][0],pose)
        Plan(self.model,changed,self.limits).validate()
        start = rows[row-1][1] if row else pose_from(self.session.joints(),"target")
        known=self.host.tip_drag.known_contacts()
        check_segment(self.session,start,pose,f"进入路点 {row+1} 途中",known=known)
        if row+1<len(rows):
            check_segment(self.session,pose,rows[row+1][1],f"离开路点 {row+1} 途中",known=known)
        snapshot = rows, self.dirty, row
        self.load_rows(changed)
        self.table.selectRow(row)
        self.edited()
        self.host.tip_drag.strip.remember_edit(snapshot)
        self.status.setText(f"已更新第 {row+1} 个路点的姿态，原到达时间保持不变。")
        self.drafts.flush()
        return row+1

    def import_teaching(self, plan):
        """将预览中的路点载入未命名草稿。导入前允许保留现有修改。"""
        if self.run:
            raise ValueError("请先终止正在执行的轨迹")
        plan.validate()
        check_model(self.host.session, plan.model)
        if not self.may_leave():
            return False
        self.bind()
        self.origin = plan.origin
        self.limits = plan.limits.copy()
        self.load_rows(plan.points)
        self.edited()
        self.table.selectRow(0)
        self.status.setText(f"已导入 {len(plan.points)} 个示教路点。第一行是入场目标，双击可修改。"
                            "可保存路点或导出以度和毫米填写的 Python。")
        return True

    def shift(self, offset):
        row=self.table.currentRow()
        other=row+offset
        if self.run or row<0 or not 0<=other<self.table.rowCount():
            return
        self.loading=True
        try:
            for col in range(1,self.table.columnCount()):
                a=self.table.takeItem(row,col)
                b=self.table.takeItem(other,col)
                self.table.setItem(row,col,b)
                self.table.setItem(other,col,a)
        finally:
            self.loading=False
        self.table.selectRow(other)
        self.edited()
        self.status.setText("已调换所选姿态，各行到达时间保持原值")

    def remove(self):
        row=self.table.currentRow()
        if self.run is None and row>=0:
            self.table.removeRow(row)
            self.edited()

    def refresh_start(self):
        if self.host.session is self.session and not self.run:
            self.start_pose=pose_from(self.session.joints(),"target")
            self.actual=[]
            self.update_plan()
            self.status.setText("已按当前驱动目标刷新起点")

    def configure_timing(self):
        from .workbench_timing import TimingDialog
        try:
            dialog=TimingDialog(self)
            if dialog.exec()==W.QDialog.Accepted and dialog.limits!=self.limits:
                self.limits=dialog.limits
                self.edited()
        except (OSError,TypeError,ValueError) as exc:
            self.status.setText(str(exc))

    def rehearse(self, checked=False, *, in_view=False):
        if self.run or self.host.session is not self.session:
            return
        try:
            plan = self.plan()
            check_model(self.session,self.model)
            tip = self.host.tip_drag
            if msg := tip.busy():
                raise ValueError(msg)
            tip.clear()
            self.refresh_start()
            self._reveal_view()
            tip.trial.start(plan.points,plan.limits,owner="strip" if in_view else "waypoints")
            self.status.setText("已在主窗口试走，原仿真暂停，路点草稿保留。")
            if not in_view:
                self.showMinimized()
            self.host.raise_()
            self.host.activateWindow()
            return True
        except (ValueError,RuntimeError,OSError) as exc:
            self.status.setText(f"无法试走 · {exc}")
            return False

    def execute(self):
        if self.run or self.host.session is not self.session:
            return
        try:
            plan=self.plan()
            check_model(self.session,self.model)
            pad=self.host.workbenches.get("gamepad")
            if self.host.runner.active or self.session.trajectory_active or (pad and pad.jog.phase!="off"):
                raise ValueError("已有脚本、轨迹或手柄正在控制，请先结束该操作")
            if self.session.status=="error":
                raise ValueError("请先复位仿真以清除错误")
            trial = self.host.tip_drag.trial
            if trial.future:
                raise ValueError("请等待试走结束，或先取消试走")
            if reason := trial.rejection(plan.points,plan.limits):
                raise ValueError(reason+"，请调整路点或用时后重新试走")
            state=self.session.joints()
            current=pose_from(state,"target")
            if current!=self.start_pose:
                self.refresh_start()
                self.status.setText("驱动起点已变化，目标曲线已刷新。请核对后再次执行。")
                return
            trial.clear()
            end=self.session.schedule(plan.points,limits=plan.limits)
            self.run=(self.session.command_timestamp,self.session.clock,end)
            self.actual=[(0.,pose_from(state,"value"))]
            self.session.start()
            self.observe()
        except (OSError,ValueError,RuntimeError) as exc:
            self.status.setText(str(exc))

    def owns_motion(self):
        return bool(self.run and self.session is self.host.session and not self.host.runner.active
                    and self.session.command_timestamp==self.run[0] and self.session.trajectory_active)

    def observe(self):
        if self.session is not self.host.session:
            self.run=None
            self.status.setText("当前模型已重新载入。可保存原稿，点击新建后使用新模型。")
            self.controls()
            return
        if self.run is None:
            return
        token,start,end=self.run
        s=self.session
        elapsed=max(0.,s.clock-start)
        if self.host.runner.active or token!=s.command_timestamp or s.clock<start or s.status in ("stopped","error"):
            text="其他命令、停止或复位已结束本次轨迹"
            self.run=None
        else:
            if elapsed>self.actual[-1][0]:
                self.actual.append((elapsed,pose_from(s.joints(),"value")))
                if len(self.actual)>1600:
                    self.actual=self.actual[::2]+([self.actual[-1]] if len(self.actual)%2==0 else [])
            if not s.trajectory_active:
                text="路点目标已发完，实际反馈见虚线，仿真可继续收敛" if s.clock>=end-s.dt*.01 else "本次轨迹已取消"
                self.run=None
            else:
                text=f"{'已暂停' if s.status=='paused' else '正在执行'}    {elapsed:.3f} / {end-start:.3f} 仿真秒"
        self.status.setText(text)
        self.plot_update()
        self.controls()

    def pause_resume(self):
        if self.owns_motion():
            if self.session.status=="paused":
                self.session.start()
            else:
                self.session.pause()
            self.observe()

    def stop_owned(self):
        if not self.run:
            return
        if self.owns_motion():
            s=self.session
            s.pause()
            for name,j in s.joints().items():
                if j["target"] is not None:
                    s.set_target(name,min(j["maximum"],max(j["minimum"],j["value"])))
        self.run=None
        self.status.setText("已终止路点执行")
        self.controls()

    def location(self,path):
        folder=(self.project.root/"motions").resolve()
        path=Path(path).resolve()
        if not folder.is_relative_to(self.project.root.resolve()) or path.parent!=folder or not path.name.endswith(".waypoints.json"):
            raise ValueError("请选择本工程 motions 下的 *.waypoints.json")
        return path

    def open_path(self,path):
        if self.run:
            self.status.setText("请先终止正在执行的轨迹")
            return False
        try:
            path=self.location(path)
            model=self.host.session.waypoint_model()
            plan,digest=Plan.load(path,model)
            if not self.may_leave():
                return False
            self.bind()
            self.limits=plan.limits
            self.origin=plan.origin
            self.load_rows(plan.points)
            self.path,self.digest,self.dirty=path,digest,False
            self.update_plan()
            self.status.setText("已载入路点，预览起点取自当前驱动目标")
            return True
        except (OSError,ValueError) as exc:
            self.status.setText(str(exc))
            return False

    def open_dialog(self):
        folder=self.project.root/"motions"
        path,_=W.QFileDialog.getOpenFileName(self,"打开关节路点",str(folder),"关节路点 (*.waypoints.json)")
        if path:
            self.open_path(path)

    def new(self):
        if self.run:
            self.status.setText("请先终止正在执行的轨迹")
        elif self.may_leave():
            self.bind()

    def save_path(self,path):
        try:
            path=self.location(path)
            digest=self.plan().save(path,self.digest if path==self.path else None)
            self.path,self.digest,self.dirty=path,digest,False
            self.drafts.clear()
            self.update_plan()
            self.status.setText(f"已保存 motions/{path.name}")
            return True
        except (OSError,ValueError) as exc:
            self.status.setText(str(exc))
            return False

    def save(self,checked=False,*,other=False):
        if self.path and not other:
            return self.save_path(self.path)
        try:
            self.plan()
            initial=self.location(self.project.root/"motions/关节路点.waypoints.json")
            initial.parent.mkdir(parents=True,exist_ok=True)
        except (ValueError,OSError) as exc:
            self.status.setText(str(exc))
            return False
        parent=self if self.isVisible() and not self.isMinimized() else self.host
        path,_=W.QFileDialog.getSaveFileName(parent,"保存关节路点",str(initial),"关节路点 (*.waypoints.json)",
                                             options=W.QFileDialog.DontConfirmOverwrite)
        if not path:
            return False
        if not path.endswith(".waypoints.json"):
            path+=".waypoints.json"
        return self.save_path(path)

    def export(self):
        try:
            if self.run or self.host.session is not self.session:
                return
            check_model(self.session,self.model)
            self.last_export=export_script(self.project,self.plan())
            rel=self.last_export.relative_to(self.project.root).as_posix()
            self.host._populate_scripts(rel)
            self.status.setText(f"已新增 {rel}，可从 Python 编辑器打开并按 F5")
        except (ValueError,OSError,RuntimeError) as exc:
            self.status.setText(str(exc))

    def may_leave(self):
        if not self.dirty:
            return True
        b=W.QMessageBox.StandardButton
        parent=self if self.isVisible() and not self.isMinimized() else self.host
        answer=W.QMessageBox.question(parent,"关节路点尚未保存","保存对当前路点的更改？",
                                      b.Save|b.Discard|b.Cancel,b.Cancel)
        return self.save() if answer==b.Save else answer==b.Discard

    def _finish(self):
        if not self.may_leave():
            return False
        self.stop_owned()
        self.drafts.clear()
        self.timer.stop()
        self.retained=False
        self.dismissed.emit()
        return True

    def close(self):
        # A retained table can exist only in the viewport strip. On Windows an
        # unshown QWindow can acknowledge QWidget.close() without a close event.
        if self.retained and not self.isVisible():
            if not self._finish():
                return False
            self.hide()
            return True
        return super().close()

    def closeEvent(self,event):
        event.setAccepted(self._finish())

    def reject(self):
        # QDialog 默认 Esc 会直接隐藏窗口；所有离开入口都须经过保存和运动释放。
        self.close()
