"""鼠标编辑工程场景初态。预览只存世界坐标，实际渲染与拾取共用显示帧。"""
from dataclasses import dataclass
from itertools import product
from math import degrees,radians

import mujoco as mj
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W


MOVABLE = {"block":"方块", "target":"目标", "obstacle":"障碍"}
SIGNS = np.array(list(product((-1,1),repeat=3)))


def rotation(euler):
    quat, mat = np.empty(4), np.empty(9)
    mj.mju_euler2Quat(quat,np.asarray(euler,dtype=float),"xyz")
    mj.mju_quat2Mat(mat,quat)
    return mat.reshape(3,3)


def table_point(frame,uv,scene):
    """返回最靠近相机、落在指定桌面上表面范围内的射线交点。"""
    ray = frame.ray(*uv)
    nearest, point = np.inf, None
    if ray is None:
        return None
    for obj in scene:
        if obj["kind"]!="table":
            continue
        basis = rotation(obj["euler"])
        normal = basis[:,2]
        half = np.array(obj["size"])*.5
        top = np.array(obj["pos"]) + normal*half[2]
        dot = np.dot(ray,normal)
        if dot >= -1e-8:
            continue
        dist = np.dot(top-frame.eye,normal)/dot
        if not 0 < dist < nearest:
            continue
        p = frame.eye + dist*ray
        local = basis.T @ (p-top)
        if np.all(np.abs(local[:2]) <= half[:2]+1e-8):
            nearest, point = dist,p
    return point


@dataclass(frozen=True)
class Pose:
    pos: tuple
    euler: tuple

    @classmethod
    def of(cls, obj):
        return cls(tuple(obj["pos"]),tuple(obj["euler"]))


@dataclass(frozen=True)
class Edit:
    name: str
    before: Pose
    after: Pose


def hits_preview(frame,uv,obj,pose):
    """将显示射线转入候选盒子的局部系，让尚未应用的预览仍可抓取。"""
    ray = frame.ray(*uv)
    if ray is None:
        return False
    inverse = rotation(pose.euler).T
    eye = inverse @ (frame.eye-np.array(pose.pos))
    direction = inverse @ ray
    half = .5*np.asarray(obj["size"])
    parallel = np.abs(direction)<1e-10
    if np.any(parallel & (np.abs(eye)>half)):
        return False
    near = (-half[~parallel]-eye[~parallel])/direction[~parallel]
    far = (half[~parallel]-eye[~parallel])/direction[~parallel]
    return max(0.,np.minimum(near,far).max())<=np.maximum(near,far).min()


class Outline(W.QWidget):
    def __init__(self, tool, view):
        super().__init__(view)
        self.tool = tool
        self.setAttribute(C.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(C.Qt.WidgetAttribute.WA_NoSystemBackground)
        self.hide()

    def paintEvent(self,event):
        tool, frame = self.tool,self.tool.view.tools.frame
        obj = tool.object()
        if not obj or not tool.pose or frame is None:
            return
        xyz = np.array(tool.pose.pos)
        basis = rotation(tool.pose.euler)
        size = np.array(obj["size"])
        corners = xyz + (SIGNS * size * .5) @ basis.T
        def pix(vec):
            uv = frame.project(vec)
            return None if uv is None else C.QPointF(uv[0]*self.width(),uv[1]*self.height())
        points = [pix(p) for p in corners]
        painter = G.QPainter(self)
        painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        edges = [(i,i^mask) for i in range(8) for mask in (1,2,4) if not i&mask]
        for color,width in (("#293742",4),("#ffe882",2)):
            painter.setPen(G.QPen(G.QColor(color),width))
            for a,b in edges:
                if points[a] is not None and points[b] is not None:
                    painter.drawLine(points[a],points[b])
        center, end = pix(xyz),pix(xyz+basis[:,0]*size[0]*.65)
        if center is not None:
            painter.setBrush(G.QColor("#ffe882"))
            painter.drawEllipse(center,3.5,3.5)
            if end is not None:
                painter.drawLine(center,end)
                painter.drawText(end+C.QPointF(4,-3),"+X")


class ScenePlacement(C.QObject):
    def __init__(self,host,menu):
        super().__init__(host)
        self.host, self.view = host,host.viewport
        self.active = self.applying = False
        self.name = self.pose = self.press = None
        self.orbiting = False
        self.last_note = None
        self.normal_min_height = self.view.minimumHeight()
        self.undo_stack, self.redo_stack = [],[]
        self.action = host._action(menu,"scene_placement","摆放场景初态…",self.toggle)
        self.action.setCheckable(True)
        self.action.setIconText("摆放")
        self.undo = host._action(menu,"placement_undo","撤销上次摆放并复位",lambda:self.history(False))
        self.redo = host._action(menu,"placement_redo","重做上次摆放并复位",lambda:self.history(True))
        self.undo.setIconText("撤销")
        self.redo.setIconText("重做")
        self.undo.setEnabled(False)
        self.redo.setEnabled(False)
        viewbox = host.workspace.view.layout()
        self.camera_help = host.workspace.view.findChild(W.QLabel,"muted")
        self.normal_help = self.camera_help.text()
        open_btn = W.QToolButton()
        open_btn.setDefaultAction(self.action)
        open_btn.setText("摆放")
        open_btn.setObjectName("placeScene")
        open_btn.setStyleSheet("QToolButton:checked { background: #d9e9fc; color: #073f7d; }")
        viewbox.itemAt(0).layout().insertWidget(1,open_btn)
        self.bar = W.QFrame()
        self.bar.setObjectName("placementPanel")
        self.bar.setStyleSheet("QToolButton { border: 1px solid #c5d0d5; padding: 3px 7px; }"
                               "QToolButton:disabled { color: #9ba8ae; border-color: #e3e8e9; }"
                               "QToolButton:checked { background: #d9e9fc; }"
                               "QToolButton#placementApply:enabled { background: #145da5; color: white; }")
        box = W.QVBoxLayout(self.bar)
        box.setContentsMargins(2,1,2,1)
        box.setSpacing(3)
        row = W.QHBoxLayout()
        row.addWidget(W.QLabel("编辑初态"))
        self.selector = W.QComboBox()
        self.selector.setObjectName("placementObject")
        self.selector.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.selector.setMinimumContentsLength(5)
        self.selector.setMaximumWidth(245)
        self.selector.currentIndexChanged.connect(self._choose)
        row.addWidget(self.selector,1)
        row.addWidget(W.QLabel("网格"))
        self.grid = W.QComboBox()
        self.grid.setObjectName("placementGrid")
        for mm in (0,1,5,10,25):
            self.grid.addItem("关" if not mm else f"{mm} mm",mm)
        row.addWidget(self.grid)
        self.angle = W.QComboBox()
        self.angle.setObjectName("placementAngle")
        self.angle.setToolTip("每次绕物体局部 Z 轴的旋转量")
        for deg in (1,5,15,45,90):
            self.angle.addItem(f"{deg}°",deg)
        self.angle.setCurrentIndex(2)
        row.addWidget(self.angle)
        for sign,title in ((-1,"−"),(1,"+")):
            button = self.button(title,"turnMinus" if sign<0 else "turnPlus",lambda s=sign:self.turn(s))
            button.setToolTip(f"绕局部 Z 轴{'正向' if sign>0 else '反向'}旋转一步")
            row.addWidget(button)
        row.addStretch()
        box.addLayout(row)
        row = W.QHBoxLayout()
        self.destination = self.button("点选落点","placementDestination",lambda:None)
        self.destination.setCheckable(True)
        self.destination.setToolTip("下一次点击直接确定中心位置，可穿过遮挡物选择桌面")
        row.addWidget(self.destination)
        self.commit_btn = self.button("应用并复位","placementApply",self.commit)
        row.addWidget(self.commit_btn)
        self.cancel_btn = self.button("取消预览","placementCancel",self.cancel)
        row.addWidget(self.cancel_btn)
        for action,label in ((self.undo,"撤销"),(self.redo,"重做")):
            btn = W.QToolButton()
            btn.setDefaultAction(action)
            btn.setText(label)
            row.addWidget(btn)
        row.addStretch()
        box.addLayout(row)
        self.info = W.QLabel()
        self.info.setWordWrap(True)
        self.info.setObjectName("placementReadout")
        box.addWidget(self.info)
        viewbox.insertWidget(2,self.bar)
        self.bar.hide()
        self.outline = Outline(self,self.view)
        self.view.installEventFilter(self)
        self.host.installEventFilter(self)

    def button(self,label,name,callback):
        button = W.QToolButton()
        button.setText(label)
        button.setObjectName(name)
        button.clicked.connect(self.host._guard(callback))
        return button

    def object(self):
        return next((o for o in self.host.project.data["scene"] if o["name"]==self.name),None)

    def blocked(self):
        h = self.host
        if h.runner.active or h.session.teach.active or h.session.trajectory_active:
            return "请先结束脚本、示教或运动轨迹。"
        if h.session.status not in ("paused","stopped"):
            return "请先暂停或停止仿真。"
        instruments = h.workbenches.get("instruments")
        if instruments is not None and instruments.recording is not None:
            return "请先结束虚拟仪器录像。"
        return ""

    def form_dirty(self):
        f = self.host.fields
        return {key:f.value(key) for key in f.widgets} != self.host._field_initial

    def permitted(self):
        note = self.blocked()
        if not note and self.form_dirty():
            note = "属性面板还有未应用的内容。请先应用，或重新选择该属性以放弃修改。"
        if note:
            self.report(note)
        return not note

    def report(self, message):
        self.last_note = message
        self.info.setText(message)
        self.host.statusBar().showMessage(message,4500)

    def toggle(self):
        if self.active:
            self.leave()
            return
        if not self.permitted():
            self.action.setChecked(False)
            return
        objects = [o for o in self.host.project.data["scene"] if o["kind"] in MOVABLE]
        if not objects:
            self.report("当前工程没有可摆放的方块、目标或障碍。")
            self.action.setChecked(False)
            return
        wk = self.host.workspace
        if not self.view.isVisible():
            wk.pages.setCurrentIndex(wk.pages.findData("view"))
        self.view.tools.measure(False)
        self.selector.blockSignals(True)
        self.selector.clear()
        for o in objects:
            self.selector.addItem(f"{o['name']} · {MOVABLE[o['kind']]}",o["name"])
        self.selector.blockSignals(False)
        self.active = True
        self.action.setChecked(True)
        self.bar.show()
        self.camera_help.setText("Alt + 左拖旋转   ·   右拖平移   ·   滚轮缩放")
        self.room()
        self.outline.setGeometry(self.view.rect())
        self.outline.show()
        self.outline.lower()
        self.view.setCursor(C.Qt.CursorShape.CrossCursor)
        selected = self.host.selected
        if selected and selected[0]=="scene" and self.selector.findData(selected[1])>=0:
            self.select(selected[1])
        else:
            self.select(objects[0]["name"])

    def leave(self):
        self.active = False
        self.orbiting = False
        self.name = self.pose = self.press = None
        self.action.setChecked(False)
        self.destination.setChecked(False)
        self.bar.hide()
        self.view.setMinimumHeight(self.normal_min_height)
        self.camera_help.setText(self.normal_help)
        self.camera_help.show()
        self.host.workspace.live.setVisible(self.host.workspace.mode=="observe")
        self.outline.hide()
        self.view.setCursor(C.Qt.CursorShape.CrossCursor if self.view.tools.measuring else C.Qt.CursorShape.ArrowCursor)
        self.sync()

    def rebind(self):
        if not self.applying:
            self.undo_stack.clear()
            self.redo_stack.clear()
            self.leave()

    def room(self):
        tight = self.host.height()<535
        self.view.setMinimumHeight(65 if tight else self.normal_min_height)
        self.camera_help.setVisible(not tight)
        self.host.workspace.live.setVisible(self.host.workspace.mode=="observe" and not tight)

    def sync(self):
        if self.active and self.view.tools.measuring:
            self.leave()
            return
        reason = self.blocked()
        if self.active and reason:
            self.leave()
            self.report("已退出摆放。"+reason)
        idle = not reason
        self.action.setEnabled(idle)
        self.action.setToolTip(reason or "鼠标摆放场景初态，确认后保存并复位")
        obj = self.object() if self.name else None
        changed = obj is not None and self.pose != Pose.of(obj)
        self.commit_btn.setEnabled(bool(changed and idle))
        self.cancel_btn.setEnabled(bool(changed))
        self.undo.setEnabled(bool(self.undo_stack and idle and not changed))
        self.redo.setEnabled(bool(self.redo_stack and idle and not changed))

    def select(self,name):
        if not self.permitted():
            return
        current = self.object()
        if current and self.name!=name and self.pose!=Pose.of(current):
            self.report(f"{self.name} 的摆放预览还有修改。请先应用或取消预览。")
            return
        self.name = name
        self.selector.blockSignals(True)
        self.selector.setCurrentIndex(self.selector.findData(name))
        self.selector.blockSignals(False)
        self.pose = Pose.of(self.object())
        if self.host.selected != ("scene",name) and self.host.selected != ["scene",name]:
            self.host.select_node("scene",name)
        self.destination.setChecked(False)
        self.view.setCursor(C.Qt.CursorShape.CrossCursor)
        self.update()

    def _choose(self,_):
        if self.active:
            old = self.name
            self.select(self.selector.currentData())
            if self.name == old:
                self.selector.blockSignals(True)
                self.selector.setCurrentIndex(self.selector.findData(old))
                self.selector.blockSignals(False)

    def tree_selected(self,kind,name):
        if self.active and not self.applying and kind=="scene" and self.selector.findData(name)>=0 and name!=self.name:
            self.select(name)
            if self.name!=name:
                self.host.select_node("scene",self.name)

    def update(self):
        if self.last_note and self.host.statusBar().currentMessage()==self.last_note:
            self.host.statusBar().clearMessage()
            self.last_note = None
        p = self.pose
        hint = "    ·    拖动物体，或点击桌面移动中心" if self.host.height()>=535 else ""
        self.info.setText(f"{self.name}    XYZ  {p.pos[0]*1000:.1f}, {p.pos[1]*1000:.1f}, {p.pos[2]*1000:.1f} mm"
                          f"    局部 Z  {degrees(p.euler[2]):.1f}°{hint}")
        self.outline.update()
        self.sync()

    def cancel(self):
        self.select(self.name)

    def turn(self,sign):
        if self.active and self.permitted():
            e = self.pose.euler
            self.pose = Pose(self.pose.pos,(*e[:2],e[2]+radians(sign*self.angle.currentData())))
            self.update()

    def preview(self,xy):
        grid = self.grid.currentData()*.001
        xy = np.asarray(xy)
        if grid:
            xy = np.round(xy/grid)*grid
        self.pose = Pose((*map(float,xy),self.pose.pos[2]),self.pose.euler)
        self.update()

    def change(self, name, expected, wanted):
        if not self.permitted():
            return False
        def edit(project):
            obj = next((o for o in project.data["scene"] if o["name"]==name),None)
            if obj is None or Pose.of(obj)!=expected:
                raise ValueError("对象初态已经改变。请重新打开摆放工具。")
            obj.update(pos=list(wanted.pos),euler=list(wanted.euler))
        self.applying = True
        try:
            self.host._change(edit,("scene",name),placement=True)
        finally:
            self.applying = False
        if self.active:
            self.select(name)
        return True

    def commit(self):
        obj = self.object()
        if not self.active or not obj:
            return
        before, after = Pose.of(obj), self.pose
        if before!=after and self.change(self.name,before,after):
            self.undo_stack.append(Edit(self.name,before,after))
            del self.undo_stack[:-100]
            self.redo_stack.clear()
            self.sync()

    def history(self,forward):
        origin,dest = (self.redo_stack,self.undo_stack) if forward else (self.undo_stack,self.redo_stack)
        if not origin:
            return
        cmd = origin[-1]
        before, after = (cmd.before,cmd.after) if forward else (cmd.after,cmd.before)
        if self.change(cmd.name,before,after):
            dest.append(origin.pop())
            self.sync()

    def eventFilter(self,obj,event):
        kind, E = event.type(),C.QEvent.Type
        if obj is self.host:
            if self.active and kind==E.Resize:
                self.room()
                C.QTimer.singleShot(0,lambda:self.room() if self.active else None)
                if self.pose:
                    self.update()
            return False
        if kind==E.Resize:
            self.outline.setGeometry(self.view.rect())
        if not self.active:
            return False
        if kind==E.MouseButtonPress and event.modifiers()&C.Qt.KeyboardModifier.AltModifier:
            self.orbiting = event.button()==C.Qt.MouseButton.LeftButton
        if self.orbiting:
            if kind==E.MouseButtonRelease:
                self.orbiting = False
            return False
        frame = self.view.tools.frame
        if kind==E.KeyPress and event.key()==C.Qt.Key.Key_Escape:
            self.cancel()
            return True
        if frame is None or kind not in (E.MouseButtonPress,E.MouseMove,E.MouseButtonRelease,E.MouseButtonDblClick):
            return False
        if kind==E.MouseButtonDblClick and event.button()==C.Qt.MouseButton.LeftButton:
            return True
        if kind==E.MouseMove and not self.press:
            return False
        if kind!=E.MouseMove and event.button()!=C.Qt.MouseButton.LeftButton:
            return False
        if not self.permitted():
            self.press = None
            return True
        pos = event.position()
        uv = (pos.x()/self.view.width(),pos.y()/self.view.height())
        table = table_point(frame,uv,self.host.project.data["scene"])
        if kind==E.MouseButtonPress:
            self.view.tools.phase.stop()
            hit = frame.hit(*uv)
            name = hit.geom_name if hit is not None and hit.body_name=="__scene_"+hit.geom_name else None
            current = self.object()
            if current and self.pose!=Pose.of(current) and hits_preview(frame,uv,current,self.pose):
                name = self.name
            marked = not self.destination.isChecked() and self.selector.findData(name)>=0 and name is not None
            if marked and self.name!=name:
                self.select(name)
                if self.name!=name:
                    return True
            self.press = (C.QPointF(pos),self.pose,table,marked,name)
            return True
        if self.press is None:
            return True
        start, initial, anchor, marked, name = self.press
        moved = (pos-start).manhattanLength()>=W.QApplication.startDragDistance()
        if table is not None and moved and marked and anchor is not None:
            self.preview(np.array(initial.pos[:2])+(table-anchor)[:2])
        if kind==E.MouseButtonRelease:
            self.press = None
            if table is None:
                self.pose = initial
                self.update()
                self.report("此处没有可见的桌面上表面。请在桌面范围内选择落点。")
            elif not moved and not marked:
                tables = {o["name"] for o in self.host.project.data["scene"] if o["kind"]=="table"}
                if self.destination.isChecked() or name in tables:
                    self.preview(table[:2])
                    self.destination.setChecked(False)
                else:
                    self.report("该像素被其他模型遮挡；可使用“点选落点”投影到下方桌面。")
        return True
