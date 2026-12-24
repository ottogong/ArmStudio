"""主窗口的末端拖动、预览和提交。所有写入都经过 Session。"""
from math import degrees, radians

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .arm_guidance import BLUE, COLORS, GhostModel, Overlay, predict
from .planar_motion import DragScene, PlanarArm, Preview
from .precision_target import PlaneCoordinates, PrecisionTarget


class TipDrag(C.QObject):
    def __init__(self, host, menu):
        super().__init__(host)
        self.host, self.view = host, host.viewport
        self.view.guidance = self
        self.motion = self.preview = self.arm = self.ghost = None
        self.jog = self.encoder = None
        self.dragging = False
        self.shown_camera = None
        self.capture = None
        if W.QApplication.platformName() == "windows":
            from .drag_capture import DragCapture
            self.capture = DragCapture(self.clear)
        self.auto_time = True
        self.precision = self.plane = None
        self.grid_mm = 0.
        self.action = host._action(menu, "tip_drag", "拖动末端", self.toggle)
        self.action.setCheckable(True)
        self.precision_action = host._action(menu,"precision_target","末端精确定位…",self.open_precision)
        self.fit_action = host._action(menu,"reach_view","俯视整个可达范围",self.fit_reach)
        self.button = W.QToolButton(self.view)
        self.button.setDefaultAction(self.action)
        self.button.setObjectName("dragTip")
        self.button.setToolTip("拖动末端圆环或点选运动平面。展开箭头可按毫米输入坐标、微调和设置网格。")
        self.button.setStyleSheet(
            "QToolButton { background: #293545; border: 1px solid #738197; color: white; padding: 3px 8px; }"
            "QToolButton:hover { background: #3d5066; }"
            "QToolButton:checked { background: #114c91; border-color: #b4d9ff; }")
        self.precision_menu = W.QMenu(self.button)
        self.precision_menu.addAction(self.precision_action)
        self.button.setMenu(self.precision_menu)
        self.button.setPopupMode(W.QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.button.adjustSize()
        self.fit_button = W.QToolButton(self.view)
        self.fit_button.setObjectName("fitReach")
        self.fit_button.setDefaultAction(self.fit_action)
        from .interface_resources import caption
        self.fit_button.setText(caption("全域", self.host.property("uiLanguage")))
        self.fit_button.setStyleSheet(self.button.styleSheet())
        self.fit_button.adjustSize()
        self.action.changed.connect(self.position)
        self.view.setMouseTracking(True)
        self.view.navigated.connect(self._cancel_gesture)
        self.view.installEventFilter(self)
        self.host.installEventFilter(self)
        self.cancel_key = G.QShortcut(G.QKeySequence("Esc"), self.view)
        self.cancel_key.activated.connect(self._escape)
        self.normal_help = host.view_help.text()
        layout = host.workspace.view.layout()
        i = layout.indexOf(host.view_help)
        layout.removeWidget(host.view_help)
        row = W.QHBoxLayout()
        row.setSpacing(5)
        layout.insertLayout(i, row)
        host.view_help.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Preferred)
        row.addWidget(host.view_help, 1)
        self.go = host._button("移到这里", "moveTip", self.execute)
        self.go.setToolTip("按当前场景重新试算并沿关节轨迹移动，仅在仿真内执行")
        self.save = host._button("存路点", "storeTip", self.add_waypoint)
        self.save.setToolTip("将此目标追加到关节路点表，不移动机械臂")
        self.cancel = host._button("取消", "cancelTip", self.clear)
        self.test = host._button("试走", "testTip", self.rehearse)
        self.test.setToolTip("暂停当前仿真，在副本里试走，检查实际反馈、载荷、限位和碰撞")
        self.duration = W.QDoubleSpinBox()
        self.duration.setObjectName("tipDuration")
        self.duration.setAccessibleName("末端移动时间")
        self.duration.setRange(.05,50.)
        self.duration.setDecimals(2)
        self.duration.setSingleStep(.1)
        self.duration.setStyleSheet("QDoubleSpinBox { min-height: 19px; padding: 1px 3px; }")
        self.duration.setSuffix(" s")
        self.duration.setKeyboardTracking(False)
        self.duration.setToolTip("从当前位置移动的用时。存路点时默认从上一点估计间隔，手动改动则采用输入值。")
        self.duration.valueChanged.connect(self._retime)
        row.addWidget(self.duration)
        self.buttons = (self.test, self.go, self.save, self.cancel)
        for b in self.buttons:
            b.setStyleSheet("QPushButton { padding: 2px 6px; }")
            row.addWidget(b)
        # Keep the camera projection fixed as mouse press/release changes controls.
        host.view_help.setMinimumHeight(max(max(b.minimumHeight(), b.sizeHint().height())
                                            for b in (*self.buttons,self.duration)))
        from .preview_motion import TrialPanel
        from .waypoint_strip import WaypointStrip
        self.trial = TrialPanel(self)
        layout.insertWidget(i+1,self.trial)
        self.strip = WaypointStrip(self)
        layout.insertWidget(i+2,self.strip)
        self.position()

    def position(self):
        self.button.move(self.view.tools.button.geometry().right()+6, 9)
        self.fit_button.move(self.button.geometry().right()+6,9)

    def fit_reach(self):
        self._sync_zone()
        if not self.curves or self.dragging:
            return
        self.frame_plane([],activate=True)

    def frame_plane(self,route,*,activate):
        if not self.arm:
            return
        # Look down the shoulder axis and frame the envelope in its own plane.
        n = self.arm.normal
        if n[2]<0:
            n = -n
        el = -np.arcsin(np.clip(n[2], -1., 1.))
        az = np.arctan2(-n[1],-n[0]) if abs(n[2]) < 1.-1e-8 else np.pi/2
        x = np.array([np.sin(az),-np.cos(az),0.])
        y = np.cross(n,x)
        if len(route):
            d=self.engine.data
            elbow=d.xanchor[self.engine._joints[self.arm.names[1]].index]
            points=np.vstack([self.arm.center,elbow,*route])
        else:
            points=np.vstack([self.arm.center,*self.curves])
            zone = self.dead_zone
            if zone and zone.radius:
                center = np.array((*zone.center, self.arm.center[2]))
                offsets = zone.radius * np.array([x, -x, y, -y])
                points = np.vstack([points, center + offsets])
        offsets = points-self.arm.center
        u,v = offsets@x,offsets@y
        center = self.arm.center + .5*((u.min()+u.max())*x+(v.min()+v.max())*y)
        aspect = self.view.width()/max(1,self.view.height())
        distance = max(np.ptp(u)/max(.01,aspect),np.ptp(v))/(1.56*np.tan(np.deg2rad(22.5)))
        pad = self.host.workbenches.get("gamepad")
        if pad and activate:
            pad.scene_view.follow.setChecked(False)
            pad.guides.setChecked(True)
        if activate and not self.pad_active and not self.busy():
            self.action.setChecked(True)
            self._feedback()
        self.view.tools.move([float(np.rad2deg(az)%360),float(np.rad2deg(el)),
                              max(.015,float(distance)),*map(float,center)])

    def rebind(self):
        self.grid_mm = 0.
        self.trial.rejections.clear()
        self.engine = self.host.session.engine
        self.ghost = self.encoder = self.jog = None
        self.state = None
        self.pad_active = False
        self._bind_arm()
        from .interface_resources import caption
        self.fit_button.setText(caption("全域", self.host.property("uiLanguage")))
        self.fit_button.hide()
        self.button.setVisible(self.arm is not None)
        self.clear()
        self.strip.refresh()

    def _bind_arm(self):
        self.dead_zone = self.engine.dead_zone
        self.plane = None
        self.arm = None
        self.curves = []
        try:
            self.arm = PlanarArm(self.engine)
            self.curves = self.arm.outline()
            self.plane = PlaneCoordinates(self.arm)
        except ValueError as exc:
            self.action.setToolTip(str(exc))
        else:
            self.action.setToolTip("拖动圆环，或在工作平面直接点选目标")
        self.action.setEnabled(self.arm is not None)
        self.precision_action.setEnabled(self.arm is not None)
        self.fit_action.setEnabled(self.arm is not None)
        help_text = "俯视关节可达范围，虚线只表示几何边界，未扣除障碍物"
        if self.dead_zone:
            help_text = "虚线为脚本与模型共同允许的角度边界，未扣除障碍物"
            if self.dead_zone.radius:
                help_text += "。橙红圆内禁止末端进入"
        self.fit_button.setToolTip(help_text)

    def _sync_zone(self):
        if self.dead_zone is self.engine.dead_zone:
            return False
        # 更新限制时撤掉旧轨迹，保留相机、网格和点选模式。
        active = self.action.isChecked()
        self._bind_arm()
        self.clear()
        if active and self.arm and not self.busy():
            self.action.setChecked(True)
            self._feedback()
        return True

    def busy(self):
        h = self.host
        if h.runner.active or h.session.trajectory_active:
            return "请等待脚本或轨迹结束"
        if h.session.status == "error":
            return "请先复位仿真"
        pad = h.workbenches.get("gamepad")
        if pad and pad.jog.phase != "off":
            return "请先停用手柄"
        if h.placement.active or self.view.tools.measuring:
            return "请先结束摆放或测量"
        return ""

    def toggle(self):
        if not self.action.isChecked():
            self.clear()
            return
        if msg := self.busy():
            self.clear()
            self.host.statusBar().showMessage(msg, 4000)
            return
        self.view.tools.phase.stop()
        self._feedback()

    def _escape(self):
        if self.trial.owner == "waypoints":
            self.trial.leave_trial()
        else:
            self.clear()

    def _cancel_gesture(self):
        if self.dragging:
            self.clear()

    def clear(self):
        self.dragging = False
        if self.capture:
            self.capture.end(cancelled=True)
        if self.precision:
            self.precision.hide()
        self.trial.clear()
        self.motion = self.preview = None
        self.action.setChecked(False)
        self.view.anchor = None
        self.view.unsetCursor()
        self._feedback()

    def _retime(self):
        self.auto_time = False
        if self.trial.owner=="tip":
            self.trial.clear()
        self._feedback()

    def _feedback(self):
        p = self.preview
        enabled = self.action.isChecked()
        self.strip.setVisible(self.strip.table is not None and not self.trial.active)
        self.host.view_help.setVisible(enabled or not self.trial.active)
        self.cancel_key.setEnabled(enabled or self.trial.active)
        for b in self.buttons:
            b.setVisible(enabled and not self.dragging)
        valid = bool(p and p.valid)
        self.duration.setVisible(enabled and not self.dragging and valid)
        issue = self.trial.rejection(self._plan(p.targets)) if valid else ""
        self.test.setEnabled(valid and self.trial.future is None)
        self.go.setEnabled(valid and not self.trial.blocked and not issue)
        self.save.setEnabled(valid and not self.trial.blocked and not issue)
        self.strip.sync_actions()
        if valid and not self.dragging:
            self.save.setToolTip(f"追加到路点草稿，间隔 {self._interval(p.targets):.2f} 秒。不会移动机械臂。")
        help_label = self.host.view_help
        help_label.setStyleSheet("")
        if self.trial.active:
            text = "副本试走 · 原仿真暂停"
        elif issue:
            text = issue
            help_label.setStyleSheet("color: #a3201b; font-weight: 600;")
        elif p:
            text = p.message
            label = "#176435" if p.status=="ok" else "#805000" if p.status=="near" else "#ad231c"
            help_label.setStyleSheet(f"color: {label}; font-weight: 600;")
        elif enabled:
            text = "点选目标位置  ·  Esc 取消"
        elif self.jog:
            text = "十字为目标，白虚线为受限前请求，红叉为预计接触"
        elif self.arm:
            text = "拖圆环定位末端   ·   左拖旋转   ·   右拖平移   ·   滚轮缩放"
        else:
            text = self.normal_help
        from .interface_resources import caption
        text = caption(text, self.host.property("uiLanguage"))
        if self.grid_mm and enabled and not self.trial.active:
            text += f"   ·   拖动网格 {self.grid_mm:g} mm"
        help_label.setText(text)
        help_label.setToolTip(text)
        self.view.dirty = True
        self.view.update()

    def sync(self, state, pad):
        if self.engine is not self.host.session.engine:
            # A Python script may replace the engine while retaining the same session.
            self.rebind()
        else:
            self._sync_zone()
        self.state = state
        if self.action.isChecked() and self.busy():
            self.clear()
        jog = pad.jog if pad and pad.jog.phase != "off" else None
        display = (pad is not None and pad.isVisible() and not pad.isMinimized()
                   and (not hasattr(pad, "guides") or pad.guides.isChecked()))
        new_jog = jog if display else None
        enc = self.host.workbenches.get("encoder_live")
        reading = enc.overlay() if enc else None
        allow = self.arm is not None and not self.busy()
        if (reading != self.encoder or new_jog is not self.jog or
                display != self.pad_active or allow != self.button.isEnabled()):
            self.view.dirty = True
        changed = self.jog is not new_jog
        self.pad_active, self.jog = display, new_jog
        if changed:
            self._feedback()
        self.fit_button.setVisible(bool(self.arm and (display or self.action.isChecked())
                                        and not self.host.placement.active and not self.view.tools.measuring))
        self.button.setVisible(bool(self.arm and not self.host.placement.active and not self.view.tools.measuring))
        self.position()
        self.encoder = reading
        if self.arm and self.action.isEnabled() != allow:
            self.action.setEnabled(allow)
        self.precision_action.setEnabled(allow)
        if not allow and self.precision and self.precision.isVisible():
            self.precision.hide()
        if self.preview and self.motion is not None:
            stamp = self.host.session.command_timestamp
            if stamp != self.stamp or self.generation!=self.host.session.reset_generation:
                self.clear()
                self.host.statusBar().showMessage("目标已由其他操作改变，已取消末端预览", 4000)

    def _point(self, pos):
        f = self.view.tools.frame
        if not f or f.model is not self.host.session.engine.model:
            return None
        return self.arm.intersect(f,pos.x()/max(1,self.view.width()),pos.y()/max(1,self.view.height()))

    def _hit(self, pos):
        f = self.view.tools.frame
        if not f or f.model is not self.host.session.engine.model:
            return False
        uv = f.project(self.arm.point(f.pose[self.arm.addr]))
        if uv is None:
            return False
        center = C.QPointF(uv[0]*self.view.width(), uv[1]*self.view.height())
        return C.QLineF(pos,center).length() <= 14

    def _sample(self, pos):
        point = self._point(pos)
        if point is not None and self.grid_mm:
            point = self.plane.snap(point,self.grid_mm)
        self._evaluate(point)

    def _evaluate(self,point):
        if point is None:
            self.preview = Preview(None, "invalid", "射线未与运动平面相交，请换俯视角", {}, [])
        else:
            self.preview = self.motion.preview(point,known=self.known_contacts())
            if self.preview.status=="invalid" and "运动平面" in self.preview.message:
                offset = 1000*float((point-self.arm.center)@self.arm.normal)
                self.preview.message += f"（沿法向 {offset:+.4f} mm）"
        if not self.dragging and self.preview.valid:
            self.auto_time = True
            delta = max(abs(self.preview.targets[n] - q) for n,q in zip(self.arm.names,self.motion.control))
            with C.QSignalBlocker(self.duration):
                self.duration.setValue(max(.35,1.5*delta/radians(48)))
        if self.precision and self.precision.isVisible():
            self.precision.show_point(point,self.preview.message,self.preview.valid)
        self._feedback()

    def _prepare(self):
        self._sync_zone()
        self.trial.clear()
        self.view.tools.phase.stop()
        self.motion = DragScene(self.host.session, self.arm)
        self.stamp = self.host.session.command_timestamp
        self.generation = self.host.session.reset_generation
        self.action.setChecked(True)

    def known_contacts(self):
        dock=getattr(self.host,"configuration_dock",None)
        return dock.contact_samples() if dock else None

    def open_precision(self):
        if not self.arm or self.busy() or self.dragging:
            return
        if self.precision is None:
            self.precision = PrecisionTarget(self)
        self.precision.present()

    def discard_precision(self,message):
        self.trial.clear()
        self.motion = None
        self.preview = Preview(None,"invalid",message,{},[])
        self.precision.show_point(None,message,False)
        self._feedback()

    def stage_point(self,point):
        if self.engine is not self.host.session.engine or not self.arm or self.busy() or self.dragging:
            self.clear()
            return
        try:
            self._prepare()
            self._evaluate(point)
        except (ValueError,ArithmeticError,RuntimeError) as exc:
            self.discard_precision(f"无法预览 · {exc}")

    def _press(self, pos):
        frame = self.view.tools.frame
        if frame is None or frame.model is not self.host.session.engine.model:
            return
        self._prepare()
        self.dragging = True
        self.drag_camera = self.shown_camera
        if self.capture:
            self.capture.begin(self.view)
        self.view.anchor = None
        self.view.setCursor(C.Qt.CursorShape.CrossCursor)
        self._sample(pos)

    def eventFilter(self, obj, event):
        kind = event.type()
        E = C.QEvent.Type
        if self.dragging and (kind in (E.WindowDeactivate, E.Hide, E.UngrabMouse,
                                       E.DevicePixelRatioChange, E.ScreenChangeInternal)
                              or obj is self.view and kind in (E.Resize, E.Move)):
            self.clear()
        if obj is not self.view:
            return False
        if kind == E.Resize:
            self.position()
        if not self.arm or kind not in (E.MouseButtonPress, E.MouseMove, E.MouseButtonRelease,
                                         E.MouseButtonDblClick, E.Wheel):
            return False
        if self.view.tools.measuring or self.host.placement.active:
            return False
        if kind == E.Wheel:
            return self.dragging
        pos = event.position()
        try:
            if self.dragging:
                if kind == E.MouseMove:
                    if event.buttons() & C.Qt.MouseButton.LeftButton:
                        self._sample(pos)
                    else:
                        self.clear()
                elif kind == E.MouseButtonRelease and event.button()==C.Qt.MouseButton.LeftButton:
                    if not self.view.rect().contains(pos.toPoint()) or self.busy():
                        self.clear()
                    else:
                        self.dragging = False
                        if self.capture:
                            self.capture.end(cancelled=False)
                        self.view.unsetCursor()
                        self._sample(pos)
                return True
            if self.view.anchor is not None:
                return False
            if kind == E.MouseMove and event.buttons() == C.Qt.MouseButton.NoButton:
                if self.action.isChecked():
                    self.view.setCursor(C.Qt.CursorShape.CrossCursor)
                elif self._hit(pos) and not self.busy():
                    self.view.setCursor(C.Qt.CursorShape.OpenHandCursor)
                else:
                    self.view.unsetCursor()
            if (kind in (E.MouseButtonPress,E.MouseButtonDblClick) and
                    event.button()==C.Qt.MouseButton.LeftButton and
                    (self.action.isChecked() or self._hit(pos)) and not self.busy()):
                self._press(pos)
                return True
        except (ValueError, ArithmeticError, RuntimeError) as exc:
            self.clear()
            self.host.statusBar().showMessage(f"无法预览 · {exc}", 6000)
            return True
        return False

    def _checked(self):
        if self.engine is not self.host.session.engine or self._sync_zone():
            self.host.statusBar().showMessage("模型或死区已变更，请重新拖动", 4000)
            return None
        if msg := self.busy():
            self.host.statusBar().showMessage(msg, 4500)
            return None
        if not self.preview or not self.preview.valid or self.dragging:
            return None
        if self.host.session.command_timestamp != self.stamp or self.generation!=self.host.session.reset_generation:
            self.clear()
            self.host.statusBar().showMessage("控制目标已变更，请重新拖动", 4000)
            return None
        previous = self.preview.targets
        self.motion = DragScene(self.host.session, self.arm)
        self.stamp = self.host.session.command_timestamp
        self.preview = p = self.motion.preview(self.preview.point,known=self.known_contacts())
        if self.precision and self.precision.isVisible():
            self.precision.show_point(p.point,p.message,p.valid)
        self._feedback()
        if not p.valid:
            return None
        if max(abs(v - previous[k]) for k,v in p.targets.items()) > 1e-6:
            self.host.statusBar().showMessage("可用姿态已改变，请检查预览后再次确认", 6000)
            return None
        return p.targets

    def _plan(self, targets):
        return [(self.duration.value(),targets)]

    def rehearse(self):
        try:
            if targets := self._checked():
                self.trial.start(self._plan(targets),owner="tip")
        except (ValueError,RuntimeError,OSError) as exc:
            self.host.statusBar().showMessage(f"无法试走 · {exc}", 6000)

    def execute(self):
        if not self.trial.blocked and (targets := self._checked()):
            plan = self._plan(targets)
            if self.trial.rejection(plan):
                return
            self.host.session.schedule(plan)
            self.clear()
            self.host._transport("start")
            self.host.statusBar().showMessage(f"仿真轨迹 · {plan[0][0]:.2f} 秒", 4000)

    def _interval(self, targets):
        if self.auto_time and self.strip.points:
            last = self.strip.points[-1][1]
            delta = max(abs(targets[n]-q) for n,q in zip(self.arm.names,last))
            return round(float(max(.35,1.5*delta/radians(48))),2)
        return self.duration.value()

    def replace_waypoint(self):
        self._store(replace=True)

    def add_waypoint(self):
        self._store(replace=False)

    def _store(self, *, replace):
        if not self.trial.blocked and (targets := self._checked()):
            if self.trial.rejection(self._plan(targets)):
                return
            try:
                table = self.host.show_tool("waypoints",draft=True)
                if replace:
                    table.replace_targets(self.strip.pick.currentIndex(),targets)
                else:
                    table.append_targets(targets,interval=self._interval(targets),check_route=True)
            except (ValueError,RuntimeError,OSError) as exc:
                self.host.statusBar().showMessage(f"无法修改路点 · {exc}", 6000)
                self.host.view_help.setText(str(exc))
                self.host.view_help.setToolTip(str(exc))
                self.host.view_help.setStyleSheet("color: #a3201b;")
                return
            self.host.statusBar().showMessage(table.status.text(), 5000)
            self.clear()

    def ghosts(self, scene, opt):
        camera = self.view.tools.snapshot()
        if self.dragging and self.drag_camera != camera:
            self.clear()  # Drop the old preview before any ghost is rasterized.
        self.shown_camera = camera
        p = self.preview
        self.full = False
        cfg=getattr(self.host,"configuration_dock",None)
        config_preview=bool(cfg and cfg.overlay() and not p and not self.trial.active)
        if self.encoder or (p and p.targets) or self.trial.sample is not None or config_preview:
            if self.ghost is None:
                self.ghost = GhostModel(self.host.session.engine)
            if self.encoder:
                self.full |= not self.ghost.append(scene,opt,self.encoder[0],BLUE)
            if self.trial.sample is not None:
                self.full |= not self.ghost.append(scene,opt,self.trial.sample.feedback,self.trial.color())
            elif p and p.targets:
                self.full |= not self.ghost.append(scene,opt,p.targets,COLORS[p.status])
            elif config_preview:
                self.full |= not self.ghost.append(scene,opt,dict(zip(cfg.names,cfg.frame["q"])),
                                                   COLORS["blocked"] if cfg.frame["blocked"] else BLUE)

    def draw(self, image, frame):
        if self.state is None:
            return
        painter = G.QPainter(image)
        try:
            self._paint(Overlay(painter,frame,image.size()),frame)
        finally:
            painter.end()

    def _paint(self, o, frame):
        if self.full:
            o.label("几何体数量已达上限，部分预览隐藏", COLORS["near"])
        if self.encoder:
            angles, source = self.encoder
            o.marker(self.host.session.engine.forward(angles)["pos"], BLUE, "encoder", 5)
            o.label("编码器  ·  "+source, BLUE)
        if self.view.tools.measuring or self.host.placement.active:
            return
        if self.action.isChecked() or self.pad_active:
            for curve in self.curves:
                o.curve(curve, "#aadde7f6", 1.25, dotted=True)
            zone = self.dead_zone
            if zone:
                limits = [f"{n} {degrees(lo):.1f}°～{degrees(hi):.1f}°"
                          for n, lo, hi in zip(zone.names, zone.low, zone.high)]
                o.label("角度范围  " + "    ".join(limits[:2]), BLUE)
                if len(limits) > 2:
                    o.label("腕轴范围  " + limits[2], BLUE)
                if zone.radius:
                    o.label(f"末端死区  R {zone.radius*1000:g} mm", "#ff7949")
        if self.jog:
            o.forecast(predict(self.jog,self.arm,self.state["joints"],known=self.known_contacts()))
        elif self.arm and self.action.isEnabled():
            o.marker(self.arm.point(frame.pose[self.arm.addr]), "#ffffff", "grab", 8.)
        if self.trial.sample is not None:
            self.trial.draw(o)
            return
        self.strip.draw(o)
        p = self.preview
        cfg=getattr(self.host,"configuration_dock",None)
        if cfg and not p:
            cfg.draw(o)
        if p:
            color = COLORS[p.status]
            if self.grid_mm and p.point is not None and abs((p.point-self.arm.center)@self.arm.normal)<1e-6:
                if np.linalg.norm(p.point-self.arm.center) <= 1.1*(self.arm.upper+self.arm.fore):
                    self.plane.draw_grid(o,p.point,self.grid_mm)
            o.curve(p.path, color, 2.6)
            if p.point is not None:
                o.marker(p.point, color, "target" if p.targets else "reject")
            if p.contact:
                o.marker(p.contact["pos"],color,"reject",10)
            o.label(p.message, color)
            if p.targets:
                o.label("    ".join(f"{n}  {degrees(q):.1f}°" for n,q in p.targets.items()), color)
            if p.point is not None:
                o.label("XYZ  " + "  ".join(f"{v*1000:.1f}" for v in p.point) + "  mm", color)
