"""Compact access to one retained WaypointWindow. The table owns all draft data."""
from math import ceil, radians

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .arm_guidance import BLUE, INK
from .collision_planning import FrozenScene


def check_segment(session, first, target, label, *, known=None):
    """Check the route from the stored command, which can differ from live controls."""
    _check_segment(FrozenScene(session),first,target,label,known)


def _check_segment(scene,first,target,label,known=None):
    a = np.array([first[n] for n in scene.names])
    b = np.array([target[n] for n in scene.names])
    for q in (a,b):
        invalid=np.flatnonzero(~np.isfinite(q) | (q<scene.low-1e-12) | (q>scene.high+1e-12))
        if invalid.size:
            raise ValueError(f"未改动 · {label} 的 {scene.names[invalid[0]]} 超出主动关节限位")
    steps = max(1,ceil(float(np.max(abs(b-a)/(.5*scene.res)))))
    if steps>4096:
        raise ValueError("与上一路点相距太远，请先添加中间点")
    extra=set(known.fractions(scene.names,a,b)) if known else set()
    for u in sorted(extra.union(np.linspace(0.,1.,steps+1))):
        q=a+u*(b-a)
        scene.pose(q)
        if hits := scene.contacts(scene.data):
            pair = " / ".join(hits[0]["pair"])
            detail="已有受阻采样 · " if u in extra else "会碰到 "
            raise ValueError(f"未改动 · {label}{detail}{pair}")
        if name := scene.exceeded_follower():
            raise ValueError(f"未改动 · {label} 的 {name} 会越限")


def check_append_route(session,previous,pose,*,known=None):
    scene=FrozenScene(session)
    if previous is not None:
        _check_segment(scene,previous,pose,"上一路点到新点之间",known)
        return
    from .workbench_waypoints import pose_from
    joints=session.joints()
    feedback=pose_from(joints,"value")
    command=pose_from(joints,"target")
    if feedback!=command:
        _check_segment(scene,feedback,command,"现场反馈到首段起始命令之间",known)
    _check_segment(scene,command,pose,"首段起始命令到新点之间",known)


class WaypointStrip(W.QFrame):
    def __init__(self, tip):
        super().__init__()
        self.tip,self.host = tip,tip.host
        self.table = None
        self.points = []
        self.setObjectName("waypointStrip")
        self.setStyleSheet("QFrame#waypointStrip { border-top: 1px solid #c2c7ce; }"
                           "QFrame#waypointStrip QToolButton { padding: 2px 5px; }")
        row = W.QHBoxLayout(self)
        row.setContentsMargins(0,3,0,0)
        row.setSpacing(4)
        self.pick = W.QComboBox()
        self.pick.setObjectName("waypointPick")
        self.pick.setAccessibleName("当前路点")
        self.pick.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Fixed)
        self.pick.setMinimumWidth(76)
        self.pick.setMaxVisibleItems(12)
        self.pick.activated.connect(self.select)
        row.addWidget(self.pick,1)

        def button(name, label, callback, hint):
            b = W.QToolButton()
            b.setObjectName(name)
            b.setText(label)
            b.setToolTip(hint)
            if callback:
                b.clicked.connect(callback)
            row.addWidget(b)
            return b

        self.replace = button("replaceWaypoint","替换所选",self.tip.replace_waypoint,
                              "把所选路点改为这次拖动的姿态，保留原到达时间")
        self.open = button("expandWaypoints","路点表",self.expand,"编辑关节角、用时、速度限制或导出 Python")
        self.open.setPopupMode(W.QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.library = W.QMenu(self.open)
        self.open.setMenu(self.library)
        self.library.aboutToShow.connect(self.list_plans)
        self.run = button("trialStrip","整段试走",self.rehearse,"暂停仿真，在副本里试走全部路点")
        self.save = button("saveStrip","保存",self.save_to_file,"将路点表写入工程的 motions 目录")
        self.more = button("moreWaypoints","",None,"标记、导出和关闭")
        self.more.setIcon(self.style().standardIcon(W.QStyle.StandardPixmap.SP_ToolBarHorizontalExtensionButton))
        self.more.setPopupMode(W.QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = W.QMenu(self.more)
        self.more.setMenu(menu)
        self.mark = menu.addAction("显示三维路点编号")
        self.mark.setCheckable(True)
        self.mark.setChecked(True)
        self.mark.toggled.connect(self.redraw)
        self.replace_action = menu.addAction("替换所选姿态",self.tip.replace_waypoint)
        self.undo = menu.addAction("撤销上次路点修改",self.undo_edit)
        self.undo.setEnabled(False)
        self.history = None
        self.export = menu.addAction("导出 Python", self.export_script)
        menu.addSeparator()
        menu.addAction("关闭路点表…",self.dismiss)
        self.hide()

    def bind(self, table):
        if self.table is table:
            return
        self.table = table
        table.updated.connect(self.refresh)
        table.dismissed.connect(self.unbind)
        table.table.currentCellChanged.connect(self.changed)
        self.refresh()
        self.setVisible(not self.tip.trial.active)

    def unbind(self):
        if not self.table:
            return
        table,self.table = self.table,None
        table.updated.disconnect(self.refresh)
        table.dismissed.disconnect(self.unbind)
        table.table.currentCellChanged.disconnect(self.changed)
        self.points = []
        self.forget_edit()
        self.hide()
        if self.tip.trial.owner in ("strip","waypoints"):
            self.tip.trial.clear()
        self.redraw()

    def redraw(self):
        self.tip.view.dirty = True

    def refresh(self):
        table = self.table
        if table is None:
            return
        self.forget_edit()
        self.pick.clear()
        self.points = []
        match = table.session is self.host.session
        valid = False
        if not match:
            self.pick.addItem("模型已更换 · 原路点保留")
        elif not table.table.rowCount():
            self.pick.addItem("路点表为空")
        else:
            try:
                plan = table.plan()
                arm = self.tip.arm
                count = len(plan.points)
                dirty = " *" if table.dirty else ""
                for i,(when,angles) in enumerate(plan.points,1):
                    label = f"路点 {i}/{count}{dirty}    {when:g} s"
                    if arm and all(n in angles for n in arm.names):
                        q = [angles[n] for n in arm.names]
                        xyz = arm.point(q)
                        self.points.append((xyz,np.array(q)))
                        label += "    " + "   ".join(f"{n} {np.degrees(angles[n]):.1f}°" for n in arm.names)
                    self.pick.addItem(label)
                valid = True
            except ValueError as exc:
                self.pick.addItem("请修正路点 · "+str(exc))
        self.run.setEnabled(valid)
        self.export.setEnabled(valid)
        self.save.setEnabled(bool(table.table.rowCount()))
        self.changed()
        self.redraw()

    def forget_edit(self):
        self.history = None
        self.undo.setEnabled(False)

    def remember_edit(self, snapshot):
        self.history = snapshot
        self.undo.setEnabled(True)

    def undo_edit(self):
        table = self.table
        if not self.history or table.run or table.session is not self.host.session:
            return
        rows,dirty,index = self.history
        table.load_rows(rows)
        table.dirty = dirty
        table.actual = []
        table.update_plan()
        if rows:
            table.table.selectRow(max(0,min(index,len(rows)-1)))
        table.drafts.flush()
        self.host.statusBar().showMessage("已撤销上次路点修改",3500)

    def sync_actions(self):
        p = self.tip.preview
        ready = bool(p and p.valid and not self.tip.dragging and self.points and self.run.isEnabled()
                     and self.tip.save.isEnabled())
        self.replace.setVisible(ready and self.width()>=450)
        self.replace_action.setEnabled(ready)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.sync_actions()

    def changed(self, *_):
        if not self.table or self.table.loading:
            return
        index = self.table.table.currentRow()
        if 0<=index<self.pick.count():
            self.pick.setCurrentIndex(index)
        self.pick.setToolTip(self.pick.currentText())
        self.sync_actions()
        self.redraw()

    def select(self,index):
        if self.table and self.run.isEnabled():
            self.table.table.selectRow(index)
            self.changed()

    def expand(self):
        self.host.show_tool("waypoints")

    def list_plans(self):
        self.library.clear()
        self.library.addSection("本工程已保存的路点")
        if self.table:
            folder=self.table.project.root/"motions"
            paths=sorted(folder.glob("*.waypoints.json"),key=lambda p:p.name.casefold())
            for path in paths[:40]:
                action=self.library.addAction(path.name.removesuffix(".waypoints.json"))
                action.setCheckable(True)
                action.setChecked(self.table.path==path)
                action.triggered.connect(lambda _,p=path:self.load_plan(p))
            if not paths:
                self.library.addAction("尚未保存路点").setEnabled(False)
        self.library.addSeparator()
        if self.table and self.table.drafts.refresh():
            self.library.addAction("恢复本机草稿…",self.recover_draft)
        self.library.addAction("打开文件…",self.pick_file)

    def recover_draft(self):
        self.expand()
        self.table.drafts.choose()

    def load_plan(self,path):
        if self.table and self.table.open_path(path):
            self.table.table.selectRow(0)
            self.host.statusBar().showMessage(self.table.status.text(),4000)
            return True
        if self.table:
            self.host.statusBar().showMessage(self.table.status.text(),5000)
        return False

    def pick_file(self):
        if self.table:
            file,_=W.QFileDialog.getOpenFileName(self.host,"打开关节路点",str(self.table.project.root/"motions"),
                                                 "关节路点 (*.waypoints.json)")
            if file:
                self.load_plan(file)

    def rehearse(self):
        if not self.table.rehearse(in_view=True):
            self.host.statusBar().showMessage(self.table.status.text(),6500)

    def save_to_file(self):
        previous = self.table.status.text()
        if self.table.save() or self.table.status.text()!=previous:
            self.host.statusBar().showMessage(self.table.status.text(),6000)

    def export_script(self):
        self.table.export()
        self.host.statusBar().showMessage(self.table.status.text(),6500)

    def dismiss(self):
        if self.table:
            self.table.close()

    def draw(self, o):
        if not (self.table and self.points and self.mark.isChecked() and
                self.table.session is self.host.session and not self.tip.jog):
            return
        current = self.pick.currentIndex()
        if current < 0 or current >= len(self.points):
            return
        # Limit label density and work, even for a 2000-point import.
        first = min(max(0,current-7),max(0,len(self.points)-15))
        indices = list(range(first,min(first+15,len(self.points))))
        if not self.tip.preview:
            if current > 0:
                a,b = self.points[current-1][1],self.points[current][1]
                steps = min(120,max(2,ceil(max(abs(b-a))/radians(2))))
                o.curve([self.tip.arm.point(q) for q in np.linspace(a,b,steps+1)],BLUE,1.5,True)
            o.label(self.pick.currentText(), BLUE)
        indices.remove(current)
        occupied = []
        p = o.p
        p.save()
        try:
            font = p.font()
            font.setPixelSize(12)
            font.setBold(True)
            p.setFont(font)
            for i in [current,*indices]:
                xyz = self.points[i][0]
                c = o.point(xyz)
                if c is None:
                    continue
                selected = i==current
                if not selected and any(C.QLineF(c,pt).length()<24 for pt in occupied):
                    continue
                occupied.append(c)
                label = str(i+1)
                width = max(19,7*len(label)+8)
                badge = C.QRectF(c.x()+5,c.y()-24,width,18)
                p.setPen(G.QColor("#ffffff" if selected else "#bec9d5"))
                p.setBrush(G.QColor("#15599b" if selected else INK))
                p.drawLine(c,badge.bottomLeft())
                p.drawEllipse(c,2.6,2.6)
                p.drawRoundedRect(badge,3,3)
                p.setPen(G.QColor("#ffffff"))
                p.drawText(badge,C.Qt.AlignmentFlag.AlignCenter,label)
        finally:
            p.restore()
