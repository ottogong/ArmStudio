"""ArmStudio 手柄点动工具。"""
from dataclasses import asdict
from math import degrees
import json
from pathlib import Path

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from .gamepad import AXES, Binding, Jog, XInput, default_bindings, driven, validate
from .gamepad_exchange import SnapshotReader
from .gamepad_forecast import last_warning
from .gamepad_trace import LiveFeedback
from .gamepad_trace_plot import JointTrace
from .gamepad_view import GamepadView
from .gamepad_world import WorldMapping
from .project import atomic_write
from .screen_pad import KeyboardPad
from .workbench_gamepad_monitor import PadMonitor


class WorldControls(W.QWidget):
    def __init__(self, joints):
        super().__init__()
        self.joints = joints
        self.axes = []
        grid = W.QGridLayout(self)
        for row, (name, default) in enumerate(zip(("世界 X", "世界 Y", "世界 Z", "夹爪开合"), ("LX", "LY", "RT-LT", "RY"))):
            choice = W.QComboBox()
            choice.addItems(AXES)
            choice.setCurrentText(default)
            self.axes.append(choice)
            grid.addWidget(W.QLabel(name), row, 0)
            grid.addWidget(choice, row, 1)
        grid.addWidget(W.QLabel("平移速率"), 0, 2)
        self.speed = W.QDoubleSpinBox()
        self.speed.setRange(1., 150.)
        self.speed.setSuffix(" mm/s")
        self.speed.setValue(35.)
        grid.addWidget(self.speed, 0, 3)
        grid.addWidget(W.QLabel("夹爪关节"), 2, 2)
        self.jaw = W.QComboBox()
        self.jaw.addItem("未绑定", "")
        for name in joints:
            self.jaw.addItem(name, name)
        self.jaw.setCurrentIndex(max(0, self.jaw.findData("jaw")))
        grid.addWidget(self.jaw, 2, 3)
        grid.addWidget(W.QLabel("夹爪速率"), 3, 2)
        self.jaw_rate = W.QDoubleSpinBox()
        self.jaw_rate.setDecimals(4)
        self.jaw_rate.setRange(.0001, 1000.)
        grid.addWidget(self.jaw_rate, 3, 3)
        self.jaw.currentIndexChanged.connect(self.update_jaw)
        self.update_jaw()
        self.feedback = W.QLabel()
        grid.addWidget(self.feedback, 4, 0, 1, 4)

    def show_pose(self, xyz):
        self.feedback.setText("TCP 世界坐标（mm）   " + "     ".join(
            f"{axis} {value*1000:.2f}" for axis, value in zip("XYZ", xyz)))

    def update_jaw(self):
        name = self.jaw.currentData()
        slide = not name or self.joints[name]["kind"] == "slide"
        self.jaw_rate.setValue(.012 if slide else .8)
        self.jaw_rate.setSuffix(" m/s" if slide else " rad/s")
        self.jaw_rate.setSingleStep(.001 if slide else .1)
        self.jaw_rate.setEnabled(bool(name))
        self.axes[3].setEnabled(bool(name))

    def mapping(self):
        axes = [a.currentText() for a in self.axes]
        return WorldMapping(tuple(axes[:3]), self.speed.value()/1000., axes[3],
                            self.jaw.currentData(), self.jaw_rate.value())

    def apply_mapping(self, mapping):
        mapping.validate(self.joints)
        for box, axis in zip(self.axes, (*mapping.xyz, mapping.jaw_axis)):
            box.setCurrentText(axis)
        self.speed.setValue(1000 * mapping.speed)
        self.jaw.setCurrentIndex(max(0, self.jaw.findData(mapping.jaw_joint)))
        self.jaw_rate.setValue(mapping.jaw_rate)


class GamepadWindow(W.QDialog):
    def __init__(self, host):
        super().__init__(host, Qt.Window)
        self.setWindowTitle("手柄控制 · ArmStudio")
        area=host.screen().availableGeometry()
        self.resize(min(700,max(300,area.width()-30)),min(560,max(300,area.height()-55)))
        self.host = host
        self.embedded = False
        self.jog = Jog(host.session)
        self.xinput = XInput()
        self.rows = {}
        self.joints = driven(host.session.joints())
        self.cfg = host.project.root / "input/gamepad.json"
        self.frequency = C.QTimer(self)
        self.frequency.setInterval(20)
        self.frequency.timeout.connect(self.poll)
        root = W.QVBoxLayout(self)
        sources = W.QHBoxLayout()
        root.addLayout(sources)
        self.source = W.QComboBox()
        self.source.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.source.setMinimumContentsLength(5)
        self.refresh = W.QPushButton("刷新设备")
        self.input_label = W.QLabel("输入来源")
        sources.addWidget(self.input_label)
        sources.addWidget(self.source, 1)
        sources.addWidget(self.refresh)
        self.view_button = W.QPushButton("操控画面")
        self.view_button.setCheckable(True)
        self.view_button.setToolTip("在摇杆旁查看当前仿真的三维画面，再点一次返回输入映射")
        sources.addWidget(self.view_button)
        self.dock_button = W.QPushButton("停靠")
        self.dock_button.setToolTip("在主窗口和独立窗口之间切换，切换后需重新启用手柄")
        self.dock_button.clicked.connect(self.switch_dock)
        sources.addWidget(self.dock_button)
        self.devices = W.QLabel()
        self.devices.setWordWrap(True)
        root.addWidget(self.devices)
        self.file_controls = W.QWidget()
        file_layout = W.QGridLayout(self.file_controls)
        file_layout.setContentsMargins(0, 0, 0, 0)
        self.file_path = W.QLineEdit()
        self.file_path.setReadOnly(True)
        self.project_input = host.project.root / "input/gamepad-state.json"
        self.usb_assistant = None
        self.pair_records = None
        self.reader = None
        self.reply = None
        self.set_input_file(self.project_input)
        browse = W.QPushButton("选择快照…")
        browse.clicked.connect(self.browse_input)
        use_project = W.QPushButton("使用工程路径")
        use_project.clicked.connect(lambda: self.set_input_file(self.project_input))
        usb = W.QPushButton("USB 设备助手…")
        usb.setObjectName("openUsbJoystick")
        usb.clicked.connect(self.open_usb_assistant)
        self.file_buttons = (browse, use_project, usb)
        file_layout.addWidget(self.file_path,0,0)
        for col,widget in enumerate(self.file_buttons,1):
            file_layout.addWidget(widget,0,col)
        root.addWidget(self.file_controls)
        self.reply_toggle = W.QCheckBox("向外部程序回送仿真状态")
        self.reply_toggle.toggled.connect(self.toggle_reply)
        root.addWidget(self.reply_toggle)
        self.keyboard = KeyboardPad()
        self.keyboard.released.connect(self.local_release)
        root.addWidget(self.keyboard)
        self.live = W.QLabel()
        self.live.setWordWrap(True)
        self.live.setTextInteractionFlags(Qt.TextSelectableByMouse)
        root.addWidget(self.live)
        options = W.QHBoxLayout()
        self.guides = W.QCheckBox("三维辅助线")
        self.guides.setToolTip("十字为当前目标，蓝箭头表示保持死区修正后的输入 0.4 仿真秒。受限时白虚线为请求方向，黄线为受限后路径。"
                               "红叉为固定物体姿态后首次采到的接触。仅离散试算，不预测驱动滞后、物体运动或自动停车。")
        self.guides.setChecked(True)
        self.guides.toggled.connect(lambda: setattr(host.viewport,"dirty",True))
        options.addWidget(self.guides)
        self.forecast_hint = W.QLabel()
        self.forecast_hint.setObjectName("gamepadForecast")
        self.forecast_hint.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Preferred)
        self.forecast_hint.setTextFormat(Qt.PlainText)
        self.forecast_hint.setStyleSheet("color:#9f3123;font-weight:600")
        options.addWidget(self.forecast_hint,1)
        self.guides.toggled.connect(self._show_forecast)
        self.mapping_button = W.QPushButton("输入设置")
        self.mapping_button.setCheckable(True)
        self.mapping_button.hide()
        options.addWidget(self.mapping_button)
        root.addLayout(options)
        self.details_scroll=W.QScrollArea()
        self.details_scroll.setObjectName("gamepadSettings")
        self.details_scroll.setFrameShape(W.QFrame.Shape.NoFrame)
        self.details_scroll.setWidgetResizable(True)
        details_widget=W.QWidget()
        self.details_scroll.setWidget(details_widget)
        details=W.QVBoxLayout(details_widget)
        details.setContentsMargins(0,0,3,0)
        self.center_pages = W.QStackedWidget()
        self.center_pages.addWidget(self.details_scroll)
        self.scene_view = GamepadView(host)
        self.center_pages.addWidget(self.scene_view)
        root.addWidget(self.center_pages,1)
        self.mapping_button.toggled.connect(self.center_pages.setVisible)
        from .gamepad_dock import JointMeters
        self.meters = JointMeters()
        self.meters.hide()
        root.addWidget(self.meters)
        self.gap = JointTrace()
        self.gap.hide()
        root.addWidget(self.gap,1)
        host.installEventFilter(self.gap)
        host.display_timer.timeout.connect(self._sample_trace)
        self.mapping_button.toggled.connect(self.update_dock)
        self.view_button.toggled.connect(self.show_scene_view)
        self.monitor_toggle = W.QCheckBox("只读输入监视、逐轴校准与录像")
        details.addWidget(self.monitor_toggle)
        self.monitor = PadMonitor(host.project)
        self.monitor.tape.select_output.connect(self.select_replay)
        self.monitor.hide()
        details.addWidget(self.monitor)
        self.observer_reader = None
        self.observer_timer = C.QTimer(self, interval=35)
        self.observer_timer.timeout.connect(self.observe_input)
        host.installEventFilter(self)
        self.monitor_toggle.toggled.connect(self.toggle_monitor)
        self.mode = W.QTabWidget()
        joint_page = W.QWidget()
        grid = W.QGridLayout(joint_page)
        self.world_controls = WorldControls(self.joints)
        self.mode.addTab(joint_page, "关节点动")
        self.mode.addTab(self.world_controls, "末端点动 · 世界坐标")
        self.mode.currentChanged.connect(lambda _: self.world_controls.show_pose(self.jog.session.pose()["pos"]))
        details.addWidget(self.mode)
        review = W.QPushButton("回看双沙盒手柄记录…")
        review.setToolTip("打开二维 / 一代 B125 联调，或回看两端同源反馈")
        review.clicked.connect(self.open_pair_records)
        details.addWidget(review)
        for c, title in enumerate(("输入轴", "驱动关节", "最大速率", "单位", "反向")):
            grid.addWidget(W.QLabel(title), 0, c)
        for r, axis in enumerate(AXES, 1):
            joint = W.QComboBox()
            joint.addItem("未绑定", None)
            for name in self.joints:
                joint.addItem(name, name)
            rate = W.QDoubleSpinBox()
            rate.setDecimals(4)
            rate.setRange(.0001, 1000.)
            unit, invert = W.QLabel(), W.QCheckBox()
            self.rows[axis] = (joint, rate, unit, invert)
            joint.currentIndexChanged.connect(lambda _, a=axis: self._joint_changed(a))
            self._joint_changed(axis)
            for c, widget in enumerate((W.QLabel(axis), joint, rate, unit, invert)):
                grid.addWidget(widget, r, c)
        opts = W.QHBoxLayout()
        details.addLayout(opts)
        details.addStretch()
        opts.addWidget(W.QLabel("轴死区"))
        self.deadzone = W.QDoubleSpinBox()
        self.deadzone.setRange(0, .95)
        self.deadzone.setSingleStep(.01)
        self.deadzone.setValue(.15)
        self.deadzone.valueChanged.connect(self.zone_changed)
        opts.addWidget(self.deadzone)
        opts.addStretch()
        self.save_button = W.QPushButton("保存项目映射")
        opts.addWidget(self.save_button)
        self.command_bar = W.QWidget()
        actions = W.QVBoxLayout(self.command_bar)
        actions.setContentsMargins(0,0,0,0)
        actions.setSpacing(3)
        buttons = W.QHBoxLayout()
        actions.addLayout(buttons)
        root.addWidget(self.command_bar)
        self.start_button = W.QPushButton("启用控制并运行仿真")
        self.start_button.setObjectName("armPad")
        self.stop_button = W.QPushButton("释放控制")
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        self.status = W.QLabel("已停用")
        self.status.setWordWrap(True)
        actions.addWidget(self.status)
        self._apply(default_bindings(self.joints))
        self._load()
        self.refresh_sources()
        self.source.currentIndexChanged.connect(self.source_changed)
        self.refresh.clicked.connect(self.refresh_sources)
        self.start_button.clicked.connect(self.arm)
        self.stop_button.clicked.connect(lambda: self.release_control())
        self.save_button.clicked.connect(self.save_config)
        self.feedback_timer=C.QTimer(self,interval=100)
        self.feedback_timer.timeout.connect(self.local_feedback)
        self.feedback_timer.timeout.connect(self.publish_reply)
        self.host.window_health.watch_session()
        self._controls()

    def switch_dock(self):
        if self.embedded:
            self.host.gamepad_dock.detach()
        else:
            self.host.gamepad_dock.attach(self)

    def embedded_mode(self, enabled):
        self.embedded = enabled
        self.dock_button.setText("独立" if enabled else "停靠")
        self.start_button.setText("启用并运行" if enabled else "启用控制并运行仿真")
        self.input_label.setVisible(not enabled)
        self.refresh.setText("刷新" if enabled else "刷新设备")
        self.view_button.setChecked(False)
        self.view_button.setVisible(not enabled)
        self.mapping_button.setVisible(enabled)
        self.mapping_button.setChecked(False)
        self.center_pages.setVisible(not enabled)
        self.center_pages.setMinimumHeight(200 if enabled else 0)
        self.center_pages.setSizePolicy(W.QSizePolicy.Policy.Ignored if enabled else W.QSizePolicy.Policy.Expanding,
                                        W.QSizePolicy.Policy.Expanding)
        layout = self.layout()
        layout.setContentsMargins(*((5,5,5,5) if enabled else (10,10,10,10)))
        layout.setSpacing(4 if enabled else 6)
        layout.removeWidget(self.command_bar)
        if enabled:
            layout.insertWidget(layout.indexOf(self.keyboard)+1,self.command_bar)
        else:
            layout.addWidget(self.command_bar)
        grid = self.file_controls.layout()
        for w in (self.file_path,*self.file_buttons):
            grid.removeWidget(w)
        grid.addWidget(self.file_path,0,0,1,3 if enabled else 1)
        captions = ("选快照","工程路径","USB 助手") if enabled else ("选择快照…","使用工程路径","USB 设备助手…")
        for col,(w,text) in enumerate(zip(self.file_buttons,captions)):
            w.setText(text)
            grid.addWidget(w,int(enabled),col+int(not enabled))
        self.input_hint()
        self.update_dock()
        layout.activate()

    def update_dock(self):
        show = self.embedded and not self.mapping_button.isChecked()
        self.meters.setVisible(show)
        self.gap.setVisible(show)
        self.live.setVisible(not show or self.source.currentData()!="sim")
        if self.embedded:
            self.host.gamepad_dock.scroll.verticalScrollBar().setValue(0)
        self.local_feedback()

    def zone_changed(self,value):
        self.keyboard.deadzone=value
        self.keyboard.update()

    def show_scene_view(self, enabled):
        self.view_button.setText("输入设置" if enabled else "操控画面")
        self.center_pages.setCurrentWidget(self.scene_view if enabled else self.details_scroll)
        if enabled:
            self.host.viewport.dirty = True
            if self.host._render_failed:
                self.scene_view.clear("三维渲染失败，详见主窗口日志")
        else:
            self.scene_view.follow.setChecked(False)

    def local_feedback(self):
        if not self.isVisible() or self.isMinimized() or self.host.isMinimized():
            return
        self._show_forecast()
        show = self.embedded and not self.mapping_button.isChecked()
        if not show and self.source.currentData()!="sim":
            return
        joints=self.jog.session.joints()
        words=[]
        names=dict.fromkeys(row[0].currentData() for row in self.rows.values())
        if show:
            self.meters.refresh(joints, self.jog.session.engine.tip_chain if self.mode.currentIndex() else names)
            return
        for name in names:
            j=joints.get(name)
            if not j or j["target"] is None:
                continue
            if j["kind"]=="hinge":
                value,target,unit=degrees(j["value"]),degrees(j["target"]),"°"
            else:
                value,target,unit=1000*j["value"],1000*j["target"]," mm"
            words.append(f"{name}  {value:.1f} / {target:.1f}{unit}")
        text="反馈 / 目标    "+"     ".join(words) if words else "当前没有已映射的关节"
        if text!=self.live.text():
            self.live.setText(text)

    def _sample_trace(self):
        # The main window has already acquired one consistent feedback frame this tick.
        if not self.embedded or not self.gap.enough or not self.gap.enabled.isChecked() or not self.gap.isVisible():
            return
        if self.host.isMinimized() or not self.host.isVisible():
            self.gap.clear()
            return
        session = self.host.session
        frame = self.host.tip_drag
        if session is self.jog.session and frame.engine is session.engine and frame.state:
            self.gap.observe(session,frame.state)
        else:
            self.gap.clear()

    def local_release(self):
        if self.source.currentData()=="sim":
            if self.jog.phase!="off":
                self.poll()
            elif self.monitor_toggle.isChecked():
                self.observe_input()

    def toggle_reply(self, enabled):
        if self.reply:
            self.reply.close()
            self.reply = None
        if enabled:
            try:
                self.reply = LiveFeedback(self.file_path.text(),"ArmStudio","MuJoCo position actuator")
                self.reply_toggle.setToolTip(str(self.reply.path))
                self.status.setText(f"仿真反馈写入 {self.reply.path}")
                self.publish_reply()
            except (OSError, ValueError) as exc:
                self.reply_toggle.setChecked(False)
                self.status.setText(f"无法打开仿真状态回送：{exc}")

    def publish_reply(self):
        if not self.reply:
            return
        state = self.host.session.state()
        driven = {n:j for n,j in state["joints"].items() if j.get("target") is not None}
        source = self.reader.previous if self.reader is not None else None
        self.reply.sample(source,self.jog.phase,state["time"],{n:[j["target"],j["value"]] for n,j in driven.items()},
                          {n:"rad" if j["kind"]=="hinge" else "m" for n,j in driven.items()},self.jog.reason)
        if self.reply.error:
            self.status.setText(f"回送写入失败：{self.reply.error}")

    def _joint_changed(self, axis):
        choice, rate, unit, inverse = self.rows[axis]
        name = choice.currentData()
        rate.setEnabled(name is not None and self.jog.phase == "off")
        inverse.setEnabled(rate.isEnabled())
        if name is None:
            unit.clear()
        else:
            slide = self.joints[name]["kind"] == "slide"
            unit.setText("m/s" if slide else "rad/s")
            rate.setValue(.012 if slide else .8)
            rate.setSingleStep(.001 if slide else .1)

    def _apply(self, bindings):
        for choice, *_ in self.rows.values():
            choice.setCurrentIndex(0)
        for b in bindings:
            choice, rate, _, inverse = self.rows[b.axis]
            choice.setCurrentIndex(choice.findData(b.joint))
            rate.setValue(b.rate)
            inverse.setChecked(b.inverse)

    def _bindings(self, allow_empty=False):
        bindings = [Binding(axis, choice.currentData(), rate.value(), inverse.isChecked())
                    for axis, (choice, rate, _, inverse) in self.rows.items() if choice.currentData()]
        if bindings or not allow_empty:
            validate(bindings, self.joints, self.deadzone.value())
        return bindings

    def _config_path(self):
        if not self.cfg.resolve().is_relative_to(self.host.project.root.resolve()):
            raise ValueError("手柄设置必须在当前工程内")
        return self.cfg

    def _load(self):
        try:
            path = self._config_path()
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                bindings = [Binding(**b) for b in data["bindings"]]
                if bindings or data.get("mode") != "world":
                    validate(bindings, self.joints, data["deadzone"])
                self._apply(bindings)
                self.deadzone.setValue(data["deadzone"])
                if "world" in data:
                    self.world_controls.apply_mapping(WorldMapping(**data["world"]))
                self.mode.setCurrentIndex(int(data.get("mode") == "world"))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.status.setText(f"项目映射无效，已显示默认映射。{exc}")

    def save_config(self):
        try:
            world_mode = self.mode.currentIndex() == 1
            values = {"bindings": [asdict(b) for b in self._bindings(allow_empty=world_mode)],
                      "deadzone": self.deadzone.value()}
            mapping = self.world_controls.mapping()
            mapping.validate(self.joints)
            values.update(world=asdict(mapping), mode="world" if self.mode.currentIndex() else "joint")
            atomic_write(self._config_path(), json.dumps(values, ensure_ascii=False, indent=2).encode("utf-8"))
            self.status.setText("映射已保存至项目 input/gamepad.json")
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))

    def refresh_sources(self):
        old = self.source.currentData()
        indexes = self.xinput.devices()
        self.source.blockSignals(True)
        self.source.clear()
        self.source.addItem("屏幕摇杆 / 本地键盘", "sim")
        self.source.addItem("外部程序 · 本机 JSON 快照", "snapshot")
        for i in indexes:
            self.source.addItem(f"XInput 手柄 {i + 1}", i)
        self.source.setCurrentIndex(max(0, self.source.findData(old)))
        self.source.blockSignals(False)
        self.physical_count=len(indexes)
        self.source_changed()

    def input_hint(self):
        is_sim = self.source.currentData() == "sim"
        self.source.setToolTip(self.source.currentText())
        if is_sim:
            instruction = "启用后按住中心圆点拖动，松开即回中。键盘按住空格，配合 WASD、方向键或 Q/E。"
        elif self.source.currentData() == "snapshot":
            instruction = "选择发布器写入的快照，或从 USB 设备助手启用已映射的摇杆。"
        else:
            instruction = f"检测到 {self.physical_count} 个 XInput 手柄。实体手柄按住 LB 使能。"
        self.devices.setToolTip(instruction)
        if self.embedded:
            instruction = ("拖圆点操控，或按空格 + WASD" if is_sim else
                           "选择输入快照或打开 USB 助手" if self.source.currentData()=="snapshot" else
                           "将摇杆回中，按住 LB 操控")
        self.devices.setText(instruction)

    def source_changed(self):
        if self.jog.phase != "off":
            self.release_control()
        self.input_hint()
        is_sim = self.source.currentData() == "sim"
        self.keyboard.setVisible(is_sim)
        self.file_controls.setVisible(self.source.currentData() == "snapshot")
        if self.source.currentData() != "snapshot":
            self.reply_toggle.setChecked(False)
        self.reply_toggle.setVisible(self.source.currentData()=="snapshot")
        self.keyboard.clear_state(False)
        self.observer_reader = None
        self.monitor.switch(self.source.currentData())
        self.live.setText("等待启用")
        if self.embedded:
            self.update_dock()

    def set_input_file(self, path):
        if hasattr(self,"reply_toggle"):
            self.reply_toggle.setChecked(False)
        if self.jog.phase != "off":
            self.release_control()
        self.file_path.setText(str(path))
        self.file_path.home(False)
        self.reader = None
        self.observer_reader = None
        if hasattr(self, "monitor"):
            self.monitor.switch(self.source.currentData())

    def toggle_monitor(self, enabled):
        self.monitor.setVisible(enabled)
        if enabled:
            self._monitor_visibility()
            if self.observer_timer.isActive():
                self.observe_input()
        else:
            self.observer_timer.stop()
            self.monitor.tape.close_worker()
            self.monitor.abort()
            if self.jog.phase == "off" and type(self.source.currentData()) is int:
                self.monitor.switch(self.source.currentData())

    def select_replay(self, path):
        self.source.setCurrentIndex(self.source.findData("snapshot"))
        self.set_input_file(path)

    def _monitor_needed(self):
        visible = self.isVisible() and not self.isMinimized() and not self.host.isMinimized()
        collecting = self.monitor.tape.recorder is not None or self.monitor.capture is not None
        return self.monitor_toggle.isChecked() and (visible or collecting)

    def _monitor_visibility(self):
        needed = self._monitor_needed()
        if needed and not self.observer_timer.isActive():
            self.observer_timer.start()
        elif not needed:
            self.observer_timer.stop()

    def observe_input(self):
        # A hidden recording may just have completed (disconnect, invalid sample or frame limit).
        if not self._monitor_needed():
            self.observer_timer.stop()
            return
        if self.jog.phase != "off":
            return
        device = self.source.currentData()
        if device == "snapshot":
            try:
                if self.observer_reader is None:
                    self.observer_reader = SnapshotReader(self.file_path.text())
                raw = self.observer_reader.read()
            except ValueError as exc:
                self.monitor.unavailable(device, str(exc))
                if self.observer_reader:
                    self.observer_reader.begin()
                return
        elif device == "sim":
            raw = self.keyboard.state()
        else:
            raw = self.xinput.read(device)
        if raw is None:
            self.monitor.unavailable(device, "设备已断开")
        else:
            self.monitor.observe(device, self.file_path.text(), raw)

    def browse_input(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "选择外部程序发布的手柄快照",
                                               self.file_path.text(), "JSON (*.json)")
        if path:
            self.set_input_file(Path(path))

    def open_usb_assistant(self):
        from .workbench_joystick import JoystickAssistant
        if self.usb_assistant is None:
            self.usb_assistant = JoystickAssistant(self)
        self.usb_assistant.open_assistant()

    def open_pair_records(self):
        from .workbench_paired_gamepad import DEMO, PairedGamepadWindow
        if self.pair_records is None:
            self.pair_records = PairedGamepadWindow(self.host.project,self)
            folder=self.host.project.root/"runs/pad-compare"
            files=folder.glob("pad-*/paired.csv")
            latest=max(files,key=lambda p:p.stat().st_mtime_ns,default=None)
            if latest or DEMO.is_file():
                self.pair_records.load(latest or DEMO)
        self.pair_records.show()
        self.pair_records.raise_()
        self.pair_records.activateWindow()
        return self.pair_records

    def _show_forecast(self):
        text = last_warning(self.jog) if self.guides.isChecked() else ""
        if self.forecast_hint.toolTip()!=text:
            self.forecast_hint.setToolTip(text)
        metrics = self.forecast_hint.fontMetrics()
        width = self.forecast_hint.width()
        if metrics.horizontalAdvance(text)>width:
            text = text.partition("  ·  ")[0]
        display = metrics.elidedText(text,Qt.ElideRight,width)
        if self.forecast_hint.text()!=display:
            self.forecast_hint.setText(display)

    def _controls(self):
        idle = self.jog.phase == "off"
        if idle:
            self._show_forecast()
        for widget in (self.start_button, self.refresh, self.source, self.save_button, self.deadzone):
            widget.setEnabled(idle)
        if self.host.window_health.session_lock=="locked":
            self.start_button.setEnabled(False)
        self.stop_button.setEnabled(not idle)
        self.mode.tabBar().setEnabled(idle)
        self.world_controls.setEnabled(idle)
        self.file_controls.setEnabled(idle)
        self.monitor.busy = not idle
        self.monitor.controls()
        for choice, rate, _, inverse in self.rows.values():
            choice.setEnabled(idle)
            rate.setEnabled(idle and choice.currentData() is not None)
            inverse.setEnabled(idle and choice.currentData() is not None)

    def arm(self):
        if self.host.window_health.session_lock=="locked":
            self.status.setText("Windows 会话已锁定，手柄控制已停用。")
            return
        if self.embedded:
            self.host.gamepad_dock.scroll.verticalScrollBar().setValue(0)
        if self.monitor.capture is not None:
            self.status.setText("正在只读采样，请先应用或取消校准")
            return
        if self.host.session is not self.jog.session:
            self.status.setText("工程已切换，请重新打开手柄控制")
            return
        try:
            if self.source.currentData() == "snapshot":
                if self.reader is None:
                    self.reader = SnapshotReader(self.file_path.text())
                self.reader.begin()
                self.reader.read()
            world = self.world_controls.mapping() if self.mode.currentIndex() else None
            self.jog.arm([] if world else self._bindings(), self.deadzone.value(), self.host.runner.active, world)
        except (ValueError, RuntimeError) as exc:
            self.status.setText(str(exc))
            return
        if self.source.currentData() == "sim":
            self.keyboard.setFocus(Qt.OtherFocusReason)
        self._controls()
        self.poll()
        if self.jog.phase != "off":
            self.frequency.start()

    def poll(self):
        if self.jog.phase == "off":
            self.frequency.stop()
            return
        if self.host.session is not self.jog.session:
            self.jog.release("工程已切换", hold=False)
        else:
            device = self.source.currentData()
            if device == "snapshot":
                try:
                    state = self.reader.read()
                except ValueError as exc:
                    self.jog.release(f"{exc}。恢复发布后请手动启用并回中。",
                                     hold=not self.host.runner.active)
                    state = None
            elif device == "sim":
                state = self.keyboard.state()
            else:
                state = self.xinput.read(device)
            if state is None:
                self.monitor.unavailable(device, "无有效输入")
                adjusted = None
            else:
                adjusted = self.monitor.observe(device, self.file_path.text(), state)
            self.jog.poll(adjusted, self.host.runner.active)
            if self.jog.world is not None:
                self.world_controls.show_pose(self.jog.session.pose()["pos"])
            if state is not None and device!="sim":
                values = "    ".join(f"{axis} {state.axes.get(axis, 0):+.2f}" for axis in AXES)
                identity = f"   序号 {state.seq}" if device == "snapshot" else ""
                self.live.setText(f"{values}    使能 {'按下' if state.enable else '松开'}{identity}")
            elif state is None:
                self.live.setText("当前无有效输入")
        self.status.setText(self.jog.reason)
        self.publish_reply()
        if self.jog.phase == "off":
            self.frequency.stop()
            self._controls()

    def rebind_scene(self,session):
        """仅摆放场景物体后重绑同一机械臂，保留输入映射和未保存的界面参数。"""
        self.release_control()
        self.gap.clear()
        self.jog = Jog(session)

    def release_control(self):
        self.frequency.stop()
        safe_to_hold = self.host.session is self.jog.session and not self.host.runner.active
        self.jog.release(hold=safe_to_hold)
        self.keyboard.clear_state(False)
        if type(self.source.currentData()) is int and not self.monitor_toggle.isChecked():
            self.monitor.switch(self.source.currentData())
        self.status.setText(self.jog.reason)
        self._controls()
        self.publish_reply()

    def event(self, event):
        if event.type() == C.QEvent.WindowDeactivate and hasattr(self, "jog") and self.jog.phase != "off":
            self.release_control()
        elif event.type()==C.QEvent.WindowDeactivate and hasattr(self,"keyboard"):
            self.keyboard.clear_state()
        result = super().event(event)
        if event.type() == C.QEvent.Type.WindowStateChange and hasattr(self,"observer_timer"):
            C.QTimer.singleShot(0,self,self._monitor_visibility)
        return result

    def eventFilter(self, obj, event):
        if obj is self.host and event.type() == C.QEvent.Type.WindowStateChange:
            C.QTimer.singleShot(0,self,self._monitor_visibility)
        return super().eventFilter(obj,event)

    def showEvent(self,event):
        self.feedback_timer.start()
        self._monitor_visibility()
        if self.view_button.isChecked():
            self.host.viewport.dirty = True
        super().showEvent(event)

    def hideEvent(self,event):
        if self.jog.phase != "off":
            self.release_control()
        else:
            self.keyboard.clear_state(False)
        self._monitor_visibility()
        super().hideEvent(event)

    def closeEvent(self, event):
        if self.pair_records is not None and not self.pair_records.close():
            event.ignore()
            return
        self.feedback_timer.stop()
        self.scene_view.follow.setChecked(False)
        if self.usb_assistant is not None:
            self.usb_assistant.close()
        self.observer_timer.stop()
        self.monitor.tape.close_worker()
        self.monitor.abort()
        self.release_control()
        self.reply_toggle.setChecked(False)
        if self.embedded:
            self.host.gamepad_dock.take()
            self.embedded = False
        event.accept()

    def reject(self):
        self.close()
