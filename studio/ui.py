"""ArmStudio desktop workspace. Physics and script calls go through one Session."""
from copy import deepcopy
from math import degrees, radians
from pathlib import Path
from time import monotonic, strftime
import xml.etree.ElementTree as ET

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from . import __version__, robot, scene
from .control import Session
from .project import Project
from .recent_projects import RecentMenu, RecentProjects
from .scripting import ScriptRunner
from .hardware.service import HardwareService
from .ui_widgets import Fields, FormDialog, STYLE, Viewport


KINDS = {"table": "桌面", "block": "方块", "obstacle": "障碍物", "target": "目标区"}
STATUS = {"running": "运行中", "paused": "已暂停", "stopped": "已停止", "error": "错误"}
WORLD = "（世界）"


def heading(text):
    label = W.QLabel(text)
    label.setObjectName("heading")
    return label


def panel():
    frame = W.QFrame()
    frame.setObjectName("panel")
    layout = W.QVBoxLayout(frame)
    layout.setContentsMargins(11, 9, 11, 9)
    layout.setSpacing(7)
    return frame, layout


class MainWindow(W.QMainWindow):
    def __init__(self, project, *, recent=None, session=None, remember_start=False):
        super().__init__()
        # Keep Windows-native controls and the light engineering palette in sync.
        # This requests a theme only for this Qt application.
        W.QApplication.styleHints().setColorScheme(C.Qt.ColorScheme.Light)
        self.setStyleSheet(STYLE)
        available = self.screen().availableGeometry()
        self.resize(min(1300, available.width()-24), min(810, available.height()-55))
        self.setMinimumSize(min(475,available.width()-24),min(370,available.height()-55))
        self.session = None
        self.hardware = HardwareService()
        self.runner = None
        self.workbenches = {}
        self.selected = None
        self._field_initial = {}
        self._last_clock = None
        self._last_view_revision = None
        self._render_failed = False
        self._acc = 0.
        self.live_speed = 1.
        self._rate_origin = self.actual_speed = None
        self._transport_paused = False
        self._last_tick = monotonic()
        self.recent = RecentProjects() if recent is None else recent
        self._build_ui()
        self.device_banner = W.QLabel()
        self.statusBar().addPermanentWidget(self.device_banner)
        self.device_stop = self._button("软件中止", "deviceStop", lambda: self.hardware.stop())
        self.statusBar().addPermanentWidget(self.device_stop)
        self.device_timer = C.QTimer(self, interval=120)
        self.device_timer.timeout.connect(self._device_status)
        self.device_timer.start()
        self._device_status()
        self._switch(project, session if session is not None else Session(project))
        if remember_start:
            self.recent.record(project)
        self.recent_menu.notice()
        self.physics_timer = C.QTimer(self, interval=10)
        self.physics_timer.setTimerType(C.Qt.TimerType.PreciseTimer)
        self.physics_timer.timeout.connect(self._tick)
        self.physics_timer.start()
        self.display_timer = C.QTimer(self, interval=45)
        self.display_timer.timeout.connect(self._display)
        self._resume_display_timer = False
        self.display_timer.start()

    def _device_status(self):
        from .hardware_ui import summary
        status = self.hardware.status()
        self.device_banner.setText("仿真工作台  |  "+summary(status))
        self.device_banner.setToolTip(status["fault"] or status["port"])
        self.device_banner.setVisible(status["state"] != "disconnected")
        self.device_stop.setVisible(status["state"] in ("connected", "holding", "running"))

    def _guard(self, func):
        def guarded(*_):
            try:
                return func()
            except Exception as exc:
                self.log(f"错误 · {exc}")
                self.statusBar().showMessage(str(exc), 12000)
                active = W.QApplication.activeWindow()
                if isinstance(active,W.QMainWindow) and active is not self:
                    active.statusBar().showMessage(str(exc),12000)
                return None
        return guarded

    def _button(self, text, name, command):
        b = W.QPushButton(text)
        b.setObjectName(name)
        if isinstance(command,G.QAction):
            b.command = command
            b.clicked.connect(command.trigger)
            command.enabledChanged.connect(b.setEnabled)
            b.setEnabled(command.isEnabled())
        else:
            b.clicked.connect(self._guard(command))
        return b

    def _action(self, parent, name, label, fn, shortcut=None, icon=None):
        a = G.QAction(label, self)
        a.setObjectName("action_" + name)
        a.setProperty("commandGroup", parent.title().split("(&")[0] if isinstance(parent,W.QMenu) else parent.windowTitle())
        if icon is not None:
            a.setIcon(self.style().standardIcon(icon))
        if shortcut:
            a.setShortcut(shortcut)
        a.triggered.connect(self._guard(fn))
        parent.addAction(a)
        return a

    def _build_ui(self):
        project_menu = self.menuBar().addMenu("项目(&P)")
        self._action(project_menu, "new", "新建项目…", lambda: self._choose_folder(self.new_project), "Ctrl+N")
        experiment=self._action(project_menu,"new_experiment","新建实验…",self._new_experiment,"Ctrl+Shift+N")
        experiment.setShortcutContext(C.Qt.ShortcutContext.ApplicationShortcut)
        self._action(project_menu, "open", "打开项目…", self._choose_project, "Ctrl+O")
        self.recent_menu = RecentMenu(self, project_menu, self.recent)
        self._action(project_menu, "examples", "示例工程…", self._show_examples)
        self._action(project_menu, "save", "保存", self.save_project, "Ctrl+S")
        self._action(project_menu, "save_as", "另存为…", lambda: self._choose_folder(self.save_as), "Ctrl+Shift+S")
        from .workbench_project_archive import export_dialog, import_dialog
        project_menu.addSeparator()
        self._action(project_menu,"archive_export","导出工程归档…",lambda:export_dialog(self))
        self._action(project_menu,"archive_import","从工程归档打开…",lambda:import_dialog(self))
        model_menu = self.menuBar().addMenu("模型(&M)")
        self._action(model_menu,"assembly","模型观察…",lambda:self.show_tool("assembly"))
        self._action(model_menu, "transmission", "V2 传动与负载…", self._transmission)
        self._action(model_menu, "v2_layout", "V2 臂长与底座试排…", self._v2_layout)
        import_robot = self._action(model_menu, "import_robot", "导入机器人描述（MJCF / URDF）…", self._choose_robot)
        self._action(model_menu, "add_link", "添加连杆…", self._add_link)
        self._action(model_menu, "add_mesh", "添加外观网格（STL / OBJ）…", self._add_mesh)
        from .workbench_colliders import ColliderDialog
        self._action(model_menu, "colliders", "连杆碰撞体…", lambda: ColliderDialog(self).exec())
        self._action(model_menu,"cad_parts","按共同 CAD 坐标批量挂载分件…",lambda:self.show_tool("cad_parts"))
        self._action(model_menu,"step_parts","从 STEP 装配选择分件…",lambda:self.show_tool("step_parts"))
        self._action(model_menu,"cad_mass","STEP 分件质量与连杆惯量…",lambda:self.show_tool("cad_mass"))
        self._action(model_menu, "set_tip", "设置末端参考点…", self._set_tip)
        self._action(model_menu, "xml", "编辑机器人 XML…", self._edit_xml)
        scene_menu = self.menuBar().addMenu("场景(&S)")
        add_object = self._action(scene_menu, "add_object", "添加物体…", self._add_object)
        self._action(scene_menu, "remove_object", "移除选中的场景物体", self._remove_object)
        self._action(scene_menu, "clear_rects", "清除脚本画框", lambda: self.session.clear_rects())
        self._action(scene_menu, "clear_dead_zone", "清除自定义死区", lambda: self.session.clear_dead_zone())
        from .workbench_checkpoint import restore_dialog, save_dialog
        scene_menu.addSeparator()
        self._action(scene_menu,"save_checkpoint","保存动力学现场…",lambda:save_dialog(self))
        self._action(scene_menu,"restore_checkpoint","恢复动力学现场…",lambda:restore_dialog(self))
        labs = self.menuBar().addMenu("工具(&T)")
        from .tool_areas import TITLES
        for key, title in TITLES.items():
            self._action(labs, key, title+"…", lambda k=key:self.show_tool(k))
        labs.addSeparator()
        separate = labs.addMenu("在独立窗口打开")
        for key, title in TITLES.items():
            self._action(separate, "float_"+key, title, lambda k=key:self.show_tool(k, floating=True))
        labs.addSeparator()
        self._action(labs, "export_teach", "示教转路点 / Python…", self._export_teach)
        from .workbench_health import WindowHealth
        self.window_health=WindowHealth(self)
        self._action(labs,"window_health","手柄窗口响应诊断…",self.window_health.open)
        scripts_menu = self.menuBar().addMenu("脚本(&R)")
        import_script = self._action(scripts_menu,"import_script","导入 Python 脚本…",self._choose_script)
        run_script = self._action(scripts_menu,"run_script","运行选中的脚本",self._run_selected)
        abort_script = self._action(scripts_menu,"abort_script","中止脚本",lambda:self._transport("stop"))
        self.script_clock = self._action(scripts_menu, "script_clock", "按指令推进仿真", self._script_clock_changed)
        self.script_clock.setCheckable(True)
        self.script_clock.setToolTip("按 wait 和轨迹的仿真步数执行；下次运行生效。默认使用实时仿真。")
        edit_script = self.findChild(G.QAction,"action_editor")
        scripts_menu.addAction(edit_script)
        home = self._action(self,"home_view","三维视角归位",self._home)
        home.setProperty("commandGroup","三维视图")
        send_goal = self._action(self,"send_goal","发送关节目标",self._send_goal)
        send_goal.setProperty("commandGroup","关节控制")
        apply_props = self._action(self,"apply_properties","应用属性并重置仿真",self.apply_properties)
        apply_props.setProperty("commandGroup","属性")

        toolbar = self.addToolBar("仿真控制")
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(C.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        new_experiment=W.QToolButton()
        new_experiment.setObjectName("newExperiment")
        new_experiment.setDefaultAction(experiment)
        new_experiment.setStyleSheet("QToolButton { background: #dceaf9; color: #0a457e; font-weight: 600; }")
        toolbar.addWidget(new_experiment)
        toolbar.addSeparator()
        icons = W.QStyle.StandardPixmap
        self.transport_buttons=[]
        for name, label, icon in [
            ("start","开始",icons.SP_MediaPlay), ("pause","暂停",icons.SP_MediaPause),
            ("step","单步",icons.SP_MediaSkipForward), ("stop","停止",icons.SP_MediaStop),
            ("reset","重置",icons.SP_BrowserReload)
        ]:
            action=self._action(toolbar, name, label, lambda n=name: self._transport(n), icon=icon)
            if name=="start":
                self.play_action=action
                self.speed_menu=W.QMenu("现场仿真速度",self)
                self.speed_group=G.QActionGroup(self)
                for speed,description in ((.25,"四分之一速慢放"),(.5,"半速慢放"),(1.,"原速"),(2.,"两倍加速")):
                    choice=self._action(self.speed_menu,f"speed_{int(speed*100)}",f"{speed:g}×  {description}",
                                        lambda v=speed:self._set_live_speed(v))
                    choice.setCheckable(True)
                    self.speed_group.addAction(choice)
                    choice.setChecked(speed==self.live_speed)
                play=toolbar.widgetForAction(action)
                play.setObjectName("liveSpeedControl")
                play.setMenu(self.speed_menu)
                play.setPopupMode(W.QToolButton.ToolButtonPopupMode.MenuButtonPopup)
                play.setFocusPolicy(C.Qt.FocusPolicy.StrongFocus)
                action.setText("开始 1×")
                action.setToolTip("开始现场仿真。右侧箭头调整速度，也可用 Ctrl+K 查找“慢放”或“仿真速度”。")
            else:
                button=toolbar.widgetForAction(action)
                button.setAccessibleName(label)
                self.transport_buttons.append(button)
        toolbar.addSeparator()
        self.teach_action = self._action(toolbar, "teach", "录制示教", self._toggle_teach,
                                        icon=icons.SP_DialogSaveButton)
        self.transport_buttons.append(toolbar.widgetForAction(self.teach_action))
        self._fit_transport()

        workspace = W.QWidget()
        workspace.setObjectName("workspace")
        outer = W.QVBoxLayout(workspace)
        outer.setContentsMargins(6, 6, 6, 4)
        split = W.QSplitter(C.Qt.Orientation.Horizontal)
        outer.addWidget(split)
        left, left_layout = panel()
        left_layout.addWidget(heading("项目结构"))
        self.tree = W.QTreeWidget()
        self.tree.setObjectName("objectTree")
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(14)
        self.tree.currentItemChanged.connect(self._tree_selection)
        left_layout.addWidget(self.tree)
        split.addWidget(left)

        middle = W.QSplitter(C.Qt.Orientation.Vertical)
        viewpanel, viewbox = panel()
        tools = W.QHBoxLayout()
        tools.addWidget(heading("三维视图"))
        tools.addStretch()
        self.overlays = []
        for label, name, initial in [("碰撞","showCollision",False), ("轴","showAxes",True), ("轨迹","showTrail",True)]:
            chk = W.QCheckBox(label)
            chk.setObjectName(name)
            chk.setChecked(initial)
            chk.toggled.connect(lambda _: setattr(self.viewport, "dirty", True))
            self.overlays.append(chk)
            tools.addWidget(chk)
        tools.addWidget(self._button("归位", "resetCamera", home))
        viewbox.addLayout(tools)
        self.viewport = Viewport()
        viewbox.addWidget(self.viewport, 1)
        help_text = W.QLabel("左拖旋转   ·   右拖平移   ·   滚轮缩放")
        self.view_help = help_text
        help_text.setObjectName("muted")
        viewbox.addWidget(help_text)
        middle.addWidget(viewpanel)

        scriptpanel, scriptbox = panel()
        actions = W.QHBoxLayout()
        actions.addWidget(heading("脚本"))
        self.scripts = W.QComboBox()
        self.scripts.setObjectName("scriptSelect")
        self.scripts.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.scripts.setMinimumContentsLength(6)
        actions.addWidget(self.scripts, 1)
        actions.addWidget(self._button("导入…", "importScript", import_script))
        actions.addWidget(self._button("编辑…", "editScript", edit_script))
        self.run_btn = self._button("运行", "runScript", run_script)
        self.abort_btn = self._button("中止", "abortScript", abort_script)
        actions.addWidget(self.run_btn)
        actions.addWidget(self.abort_btn)
        scriptbox.addLayout(actions)
        self.console = W.QPlainTextEdit()
        self.console.setObjectName("console")
        self.console.setReadOnly(True)
        self.console.setMaximumBlockCount(1400)
        self.console.setPlaceholderText("脚本输出与错误日志")
        scriptbox.addWidget(self.console)
        from .script_input_ui import ScriptInputBar
        self.script_input=ScriptInputBar(self)
        scriptbox.addWidget(self.script_input)
        middle.addWidget(scriptpanel)
        middle.setSizes([540, 170])
        split.addWidget(middle)

        right, box = panel()
        self.plane_tools = W.QWidget()
        actions = W.QVBoxLayout(self.plane_tools)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.addWidget(heading("工作平面"))
        actions.addWidget(self._button("导入机器人…", "planeImport", import_robot))
        actions.addWidget(self._button("添加场景物体…", "planeAdd", add_object))
        box.addWidget(self.plane_tools)
        self.joint_panel = W.QWidget()
        controls = W.QVBoxLayout(self.joint_panel)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.addWidget(heading("关节控制"))
        box.addWidget(self.joint_panel)
        self.joint_select = W.QComboBox()
        self.joint_select.setObjectName("jointSelect")
        self.joint_select.currentTextChanged.connect(self._joint_selected)
        controls.addWidget(self.joint_select)
        row = W.QHBoxLayout()
        row.addWidget(W.QLabel("设定"))
        self.goal = W.QDoubleSpinBox()
        self.goal.setObjectName("jointGoal")
        self.goal.setKeyboardTracking(False)
        self.goal.setDecimals(3)
        row.addWidget(self.goal, 1)
        self.send_btn = self._button("发送目标", "sendGoal", send_goal)
        row.addWidget(self.send_btn)
        controls.addLayout(row)
        self.feedback = W.QLabel()
        self.feedback.setObjectName("jointFeedback")
        self.feedback.setWordWrap(True)
        controls.addWidget(self.feedback)
        line = W.QFrame()
        line.setFrameShape(W.QFrame.Shape.HLine)
        box.addWidget(line)
        box.addWidget(heading("属性"))
        self.prop_title = W.QLabel()
        self.prop_title.setWordWrap(True)
        box.addWidget(self.prop_title)
        scroller = W.QScrollArea()
        scroller.setWidgetResizable(True)
        scroller.setFrameShape(W.QFrame.Shape.NoFrame)
        form_content = W.QWidget()
        form = W.QFormLayout(form_content)
        form.setContentsMargins(1, 5, 1, 5)
        form.setFieldGrowthPolicy(W.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.fields = Fields(form)
        scroller.setWidget(form_content)
        box.addWidget(scroller, 1)
        self.apply_btn = self._button("应用并重置", "applyProperties", apply_props)
        box.addWidget(self.apply_btn)
        box.addSpacing(5)
        box.addWidget(heading("现场反馈"))
        self.contacts_text = W.QLabel()
        self.contacts_text.setObjectName("liveContacts")
        self.contacts_text.setWordWrap(True)
        self.contacts_text.setMinimumHeight(36)
        box.addWidget(self.contacts_text)
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 0)
        split.setSizes([190, 760, 290])
        split.setChildrenCollapsible(False)
        middle.setChildrenCollapsible(False)
        from .workspace import Workspace
        self.workspace = Workspace(self, outer, split, middle, left, viewpanel, scriptpanel, right)
        help_menu = self.menuBar().addMenu("帮助(&H)")
        self._action(help_menu,"tutorials","V2 操作短片…",lambda:self.show_tool("tutorials"))
        self._action(help_menu,"headless_commands","当前工程的无渲染命令…",lambda:self.show_tool("headless_commands"))
        from .scene_placement import ScenePlacement
        self.placement = ScenePlacement(self,scene_menu)
        from .tip_drag import TipDrag
        self.tip_drag = TipDrag(self, scene_menu)
        self.configuration_dock=None
        config_action=self._action(scene_menu,"configuration_space","双轴构型空间…",lambda:self.show_tool("cspace"))
        self.tip_drag.precision_menu.addAction(config_action)
        from .gamepad_dock import GamepadDock
        self.gamepad_dock = GamepadDock(self)
        self.setCentralWidget(workspace)
        self.pose_text = W.QLabel()
        self.pose_text.setObjectName("poseReadout")
        self.pose_text.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Preferred)
        self.statusBar().addWidget(self.pose_text, 1)
        self.clock_text = W.QLabel()
        self.clock_text.setObjectName("timeStatus")
        self.clock_text.setToolTip("实速为最近约半秒的仿真时间增量除以经过的墙钟时间。")
        self.statusBar().addPermanentWidget(self.clock_text)

    def _transmission(self):
        from .workbench_transmission import configure_transmission
        configure_transmission(self)

    def _v2_layout(self):
        from .workbench_v2_layout import compare_v2_layout
        compare_v2_layout(self)

    def log(self, text):
        self.console.appendPlainText(f"{strftime('%H:%M:%S')}  {text}")
        editor = self.workbenches.get("editor")
        if editor is not None and (editor.isVisible() or self.workspace.embedded(editor)):
            editor.observe_log(str(text))

    def _log_output(self,items):
        now=strftime("%H:%M:%S")
        lines=[("[stderr] " if stream=="stderr" else "")+text for text,stream,_ in items]
        self.console.appendPlainText("\n".join(f"{now}  {line}" for line in lines))
        editor=self.workbenches.get("editor")
        if editor is not None and (editor.isVisible() or self.workspace.embedded(editor)):
            editor.observe_log("\n".join(lines))

    def _sync_script_input(self):
        editor=self.workbenches.get("editor")
        self.script_input.sync()
        bar=self.script_input
        if editor is not None:
            editor.script_input.sync()
            widget=W.QApplication.focusWidget()
            if editor.script_input.isVisible() and (editor.isActiveWindow() or widget and editor.isAncestorOf(widget)):
                bar=editor.script_input
        if bar.request and not bar.isVisible() and not (editor and editor.script_input.isVisible()):
            if self.workspace.mode=="program" and editor:
                self.workspace.reveal_code()
                bar=editor.script_input
            else:
                self.workspace.select("control")
                self.workspace.pages.setCurrentIndex(self.workspace.pages.findData("log"))
        if bar.request and bar.isVisible() and bar.window().isActiveWindow():
            bar.field.setFocus(C.Qt.FocusReason.OtherFocusReason)

    def _tool_instance(self, key):
        window = self.workbenches.get(key)
        embedded = self.workspace.board.tools.owns(key,window)
        if key=="waypoints" and window is not None and window.retained:
            embedded = True
        if key == "gamepad" and self.gamepad_dock.contains(window):
            embedded = True
        if window is not None and not window.isVisible() and not window.isMinimized() and not embedded:
            window.deleteLater()
            window = None
        if window is None:
            if key == "editor":
                from .workbench_editor import ScriptEditor
                window = ScriptEditor(self)
            elif key == "instruments":
                from .workbench_instruments import Instruments
                window = Instruments(self)
            elif key == "arduino":
                from .firmware_ui import ArduinoWindow
                window = ArduinoWindow(self.project,self)
            elif key == "vision":
                from .vision_ui import VisionWindow
                window = VisionWindow(self.project,self)
            elif key == "desk_cv":
                from .desk_window import DeskWindow
                window = DeskWindow(self)
            elif key in ("hardware", "hardware_motion", "hardware_records", "hardware_log"):
                from .hardware_ui import DevicePanel
                window = DevicePanel(self, key)
            elif key == "hardware_profile":
                from .motion_profile_ui import MotionProfileDialog
                window = MotionProfileDialog(self.hardware, self)
            elif key == "hardware_feedback":
                from .hardware_feedback_ui import HardwareFeedbackDialog
                window = HardwareFeedbackDialog(self.hardware, self.session, self)
            elif key == "runs":
                from .workbench_runs import RunAnalysisWindow
                window = RunAnalysisWindow(self.project,self)
            elif key == "replay":
                from .workbench_replay import MotionReplayWindow
                window = MotionReplayWindow(self.project,self)
            elif key == "gamepad":
                from .workbench_gamepad import GamepadWindow
                window = GamepadWindow(self)
            elif key == "encoder_live":
                from .workbench_encoder_live import EncoderLiveWindow
                window = EncoderLiveWindow(self)
            elif key == "planning":
                from .workbench_planning import PlanningWindow
                window = PlanningWindow(self)
            elif key == "waypoints":
                from .workbench_waypoints import WaypointWindow
                window = WaypointWindow(self)
            elif key == "assembly":
                from .workbench_assembly import AssemblyWindow
                window = AssemblyWindow(self)
            elif key == "cad_parts":
                from .workbench_cad_parts import CadPartsWindow
                window = CadPartsWindow(self)
            elif key == "step_parts":
                from .workbench_step import StepAssemblyWindow
                window = StepAssemblyWindow(self)
            elif key == "cad_mass":
                from .workbench_cad_mass import CadMassWindow
                window = CadMassWindow(self)
            elif key == "tutorials":
                from .workbench_tutorials import TutorialWindow
                window = TutorialWindow(self)
            elif key == "headless_commands":
                from .workbench_headless import HeadlessWindow
                window = HeadlessWindow(self)
            elif key == "monitor":
                from .vision_ui import ImageMonitor
                window = ImageMonitor(self)
            else:
                raise ValueError(f"未知工具 {key}")
            self.workbenches[key] = window
            instance = id(window)
            def forget(*_):
                if id(self.workbenches.get(key)) == instance:
                    self.workbenches.pop(key, None)
            window.destroyed.connect(forget)
            self.workspace.board.tools.watch(key,window)
            if key == "editor":
                rel = self.scripts.currentData()
                if rel:
                    window.open_path(self.project.root / rel)
                else:
                    window.new()
        return window

    def show_tool(self, key, *, dock=False, draft=False, floating=False, drop_point=None):
        from .tool_areas import TITLES
        if key=="cspace":
            from .workbench_cspace import open_dock
            return open_dock(self)
        tools = self.workspace.board.tools
        window = self._tool_instance(key)
        if key=="waypoints" and draft:
            window.retain()
            return window
        if key in TITLES and floating:
            return tools.floating(key, window, drop_point)
        if self.workspace.mode == "layout" and key in TITLES and not dock:
            return tools.open(key, window)
        if key == "gamepad" and dock:
            self.gamepad_dock.attach(window)
            tools.release_area(key)
            return window
        if key == "gamepad" and self.gamepad_dock.contains(window) and not self.gamepad_dock.in_region(window):
            self.gamepad_dock.show()
            window.show()
            self.gamepad_dock.raise_()
            return window
        if key != "editor" and tools.owns(key, window):
            self.workspace.select("layout")
            return tools.open(key,window)
        if key == "editor":
            if self.workspace.embedded(window):
                self.workspace.reveal_code()
            rel = self.scripts.currentData()
            if rel:
                source = self.project.root / rel
                if window.path != source:
                    window.open_path(source)
        if key == "editor" and self.workspace.mode == "program":
            self.workspace.dock_editor(window)
        else:
            if window.isMinimized():
                window.setWindowState(window.windowState() & ~C.Qt.WindowState.WindowMinimized)
            window.show()
            window.raise_()
            window.activateWindow()
        return window

    def _show_processed_image(self, title, bgr):
        window = self.workbenches.get("monitor")
        if window is None or not window.isVisible():
            window = self.show_tool("monitor")
        window.show_frame(title,bgr)

    def _close_tools(self):
        tools = self.workspace.board.tools
        for key, window in list(self.workbenches.items()):
            retained = key=="waypoints" and window.retained
            owned = tools.owns(key,window) or (key=="gamepad" and self.gamepad_dock.contains(window))
            if (retained or window.isVisible() or owned) and not window.close():
                return False
            tools.discard(key,window)
        return True

    def _switch(self, project, session, keep_view=False, placement=False):
        if self.session and project.root!=self.project.root:
            self.window_health.stop("project_changed")
        previous = self.project.root if self.session is not None else None
        old_script = self.scripts.currentData() if placement else None
        assembly = self.workbenches.pop("assembly",None)
        if assembly is not None:
            assembly.close()
            assembly.deleteLater()
        pad = self.workbenches.get("gamepad")
        if pad is not None:
            if placement:
                pad.rebind_scene(session)
            else:
                self.workbenches.pop("gamepad")
                pad.release_control()
                pad.close()
                pad.deleteLater()
        if self.runner is not None:
            self.runner.stop()
            if previous != project.root or not keep_view:
                self.hardware.close()
                self.hardware = HardwareService()
            elif self.hardware.status()["enabled"]:
                self.hardware.enable(False)
        if self.session is not None:
            if placement and previous == project.root:
                # 同步实拍方块、撤销同步或移动物体会在当前桌面重建模型。
                session.engine.viewport_rects = self.session.engine.viewport_rects.copy()
                session.engine.dead_zone = self.session.engine.dead_zone
            self.session.close()
        self.session, self.project = session, project
        self._saved_project_data = deepcopy(project.data)
        self.statusBar().clearMessage()
        self.viewport.tools.bind(project.root)
        session.image_sink = self._show_processed_image
        self.runner = ScriptRunner(session, self.log, self._sync_script_input, self._log_output, hardware=self.hardware)
        feedback = self.workbenches.get("hardware_feedback")
        if feedback is not None:
            feedback.rebind(session)
        self.placement.rebind()
        self.tip_drag.rebind()
        if self.configuration_dock:
            self.configuration_dock.invalidate()
        self.description = robot.describe(project)
        self.setWindowTitle(f"{project.data.get('name', project.root.name)}  ·  ArmStudio V{__version__}")
        self._rebuild_tree()
        self.joint_select.blockSignals(True)
        self.joint_select.clear()
        joints = self.session.joints()
        self.joint_select.addItems(list(joints))
        self.joint_select.blockSignals(False)
        self._joint_selected(self.joint_select.currentText())
        self._populate_scripts(old_script)
        self.workspace.board.tools.restore()
        if self.workspace.mode == "program" and "editor" not in self.workbenches:
            self.show_tool("editor")
        instruments = self.workbenches.get("instruments")
        if instruments is not None and not placement:
            instruments.refresh_devices()
        if not keep_view:
            self._home()
        self._last_clock, self._render_failed = None, False
        self.viewport.dirty = True
        self._acc = 0.
        self._last_tick = monotonic()
        self._rate_origin = self.actual_speed = None
        self._readouts(self.session.state())
        self.log(f"已载入 {project.data.get('name', project.root.name)} · {len(joints)} 个关节")
        if project.root/"project.json" in self.recent.workspaces:
            self.log(f"个人示例目录 · {project.root}")
        if previous is not None and previous != project.root:
            self.recent.record(project)
            self.recent_menu.notice()

    def _change(self, edit, selection=None, placement=False):
        # Robot revisions are immutable files. Compile the candidate before moving the manifest pointer.
        candidate = Project(self.project.root, deepcopy(self.project.data))
        edit(candidate)
        candidate.validate()
        new_session = Session(candidate)
        try:
            if selection and selection[0] == "base" and self.session.engine.dead_zone is not None:
                from .planar_motion import PlanarArm
                new_session.engine.dead_zone = self.session.engine.dead_zone.rebind(PlanarArm(new_session.engine))
                new_session.engine.viewport_rects = self.session.engine.viewport_rects.copy()
            candidate.save()
        except Exception:
            new_session.close()
            raise
        self._switch(candidate, new_session, keep_view=True, placement=placement)
        if selection:
            self.select_node(*selection)

    def new_project(self, folder):
        if not self._close_tools():
            return
        p = Project.create(folder)
        self._switch(p, Session(p))

    def open_project(self, file):
        from .example_workspace import ensure_example_workspace
        p = Project.open(ensure_example_workspace(file,self.recent.profile))
        candidate = Session(p)
        try:
            if not self._close_tools():
                return False
            if p.root == self.project.root:
                # A script saved while closing can update this manifest.
                latest = Project.open(p.root)
                if latest.data != p.data:
                    candidate.close()
                    candidate = None
                    p, candidate = latest, Session(latest)
            self._switch(p, candidate)
            candidate = None
            return True
        finally:
            if candidate is not None and candidate is not self.session:
                candidate.close()

    def save_project(self):
        from .editor_storage import save_with_registry
        save_with_registry(self.project, self._saved_project_data)
        self._saved_project_data = deepcopy(self.project.data)
        self._populate_scripts(self.scripts.currentData())
        self.log(f"已保存 {self.project.root / 'project.json'}")

    def save_as(self, folder):
        if not self._close_tools():
            return
        p = self.project.save_as(folder)
        self._switch(p, Session(p))

    def _binding_conflicts(self, model_xml):
        links = {b.get("name") for b in model_xml.findall(".//worldbody//body")}
        types = {j.get("name"):j.get("type","hinge") for j in model_xml.findall(".//body/joint")}
        old_types = {j["name"]:j["kind"] for j in self.description["joints"]}
        conflicts = {}
        for camera in self.project.data.get("cameras", []):
            mount = camera.get("mount", "world")
            if mount != "world" and mount not in links:
                conflicts[("cameras",camera["name"])] = f"缺少连杆 {mount}"
        for sensor in self.project.data.get("sensors", []):
            joint = sensor["joint"]
            if joint not in types:
                conflicts[("sensors",sensor["name"])] = f"缺少关节 {joint}"
            elif types[joint] != old_types[joint]:
                conflicts[("sensors",sensor["name"])] = (
                    f"{joint} 类型改变（{old_types[joint]} → {types[joint]}），测量单位已改变")
        return conflicts

    def _confirm_binding_removal(self, conflicts):
        dialog = W.QDialog(self)
        dialog.setWindowTitle("更换机器人 · 仪器绑定")
        layout = W.QVBoxLayout(dialog)
        layout.addWidget(W.QLabel("新模型无法使用以下仪器绑定。选择导入将移除这些绑定。"))
        listing = W.QListWidget()
        listing.setObjectName("incompatibleBindings")
        for (field, name), reason in conflicts.items():
            label = "相机" if field == "cameras" else "传感器"
            listing.addItem(f"{label}  {name}  —  {reason}")
        layout.addWidget(listing)
        buttons = W.QDialogButtonBox()
        cancel = buttons.addButton("取消", W.QDialogButtonBox.ButtonRole.RejectRole)
        cancel.setObjectName("cancelRobotImport")
        cancel.setDefault(True)
        accept = buttons.addButton("仅移除列出的绑定并导入", W.QDialogButtonBox.ButtonRole.AcceptRole)
        accept.setObjectName("removeBindingsAndImport")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(560, min(480, 145 + len(conflicts)*24))
        cancel.setFocus()
        return dialog.exec() == W.QDialog.DialogCode.Accepted

    def import_robot(self, path, urdf_options=None):
        # 先核对引用；用户取消前不写模型版本或复制网格。
        explicit = bool(self.project.data.get("cameras") or self.project.data.get("sensors"))
        approved = {}
        source, notes = robot.load_description(path, urdf_options)
        if explicit:
            approved = self._binding_conflicts(source)
            if approved and not self._confirm_binding_removal(approved):
                return False

        def edit(project):
            robot.import_robot(project, path, prepared=source)
            if explicit:
                loaded = self._binding_conflicts(ET.fromstring(robot.read_robot(project)))
                if loaded != approved:
                    raise ValueError("模型在核对绑定后发生变化，请重新选择文件")
                for field in ("cameras","sensors"):
                    if field in project.data:
                        project.data[field] = [d for d in project.data[field]
                                               if (field,d["name"]) not in approved]

        self._change(edit)
        self._home()
        self.log(f"已导入机器人 {Path(path).name} · 末端 {self.project.data['tip']}")
        for note in notes:
            self.log(note)
        if approved:
            self.log("已移除不适用的仪器绑定：" + "、".join(name for _,name in approved))
        return True

    def _choose_folder(self, func):
        folder = W.QFileDialog.getExistingDirectory(self, "选择空的项目目录", str(self.project.root.parent))
        if folder:
            func(folder)

    def _choose_project(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "打开项目", str(self.project.root.parent), "项目 (project.json)")
        if path:
            self.open_project(path)

    def _show_examples(self):
        from .workbench_examples import show_examples
        return show_examples(self)

    def _new_experiment(self):
        from .workbench_examples import show_examples
        if W.QApplication.activeModalWidget() is None:
            return show_examples(self,personal=True)

    def _choose_robot(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "导入机器人描述", str(self.project.root), "机器人描述 (*.urdf *.xml *.mjcf)")
        if path:
            source = ET.parse(path).getroot()
            options = None
            if source.tag == "robot":
                from .workbench_urdf import choose_options
                options = choose_options(self, source)
                if options is None:
                    return
            self.import_robot(path, options)

    def _populate_scripts(self, selected=None):
        self.scripts.clear()
        for rel in self.project.data["scripts"]:
            self.scripts.addItem(Path(rel).name, rel)
        if selected:
            self.scripts.setCurrentIndex(self.scripts.findData(selected))
        self.run_btn.command.setEnabled(self.scripts.count() > 0 and not self.runner.active)

    def add_script(self, path):
        from .editor_storage import register_script
        dest = register_script(self.project, path)
        rel = dest.relative_to(self.project.root).as_posix()
        self._saved_project_data["scripts"] = list(self.project.data["scripts"])
        self._populate_scripts(rel)
        return dest

    def _choose_script(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "导入项目脚本", str(self.project.root), "Python (*.py)")
        if path:
            self.add_script(path)
            self.log(f"已登记脚本 {Path(path).name}")

    def _run_selected(self):
        rel = self.scripts.currentData()
        if rel:
            path = self.project.root / rel
            editor = self.workbenches.get("editor")
            if (editor is not None and (editor.isVisible() or self.workspace.embedded(editor)) and
                    (editor.has_changes() or ((editor.tabs.find(path) >= 0 or editor.project_sources.fixed == rel)
                                              and editor.project_breakpoints()))):
                editor.run(entry=path)
            else:
                self.run_script(path)

    def run_script(self, path, breakpoints=(), *, device_control=False):
        from .hardware_ui import confirm_run, confirm_motion
        if device_control and not confirm_run(self, path):
            return
        waypoints = self.workbenches.get("waypoints")
        if waypoints is not None:
            waypoints.stop_owned()
        self._release_gamepad()
        self.session.teach.stop("切换到脚本")
        self.runner.start(path, breakpoints=breakpoints, command_clock=self.script_clock.isChecked(),
                          device_control=device_control,
                          confirm=lambda op,params: confirm_motion(self, self.hardware, op, params))
        self._transport_paused = False
        self._acc = 0.
        self._rate_origin = self.actual_speed = None
        self._last_tick = monotonic()
        self._readouts(self.session.state())

    def resume_debug(self, mode, breakpoints=None):
        self.runner.resume_debug(mode, breakpoints)
        self._transport_paused = False
        self._acc = 0.
        self._rate_origin = self.actual_speed = None
        self._last_tick = monotonic()
        self._readouts(self.session.state())

    def _script_clock_changed(self):
        label = "指令时钟" if self.script_clock.isChecked() else "实时仿真"
        self.statusBar().showMessage(f"下次运行 Python 脚本使用{label}", 5000)

    def _set_live_speed(self,speed):
        if speed==self.live_speed:
            return
        # Credit the time before the click at its old rate and keep the fractional fixed step.
        if self.session.status=="running" and not (self.runner.active and self.runner.command_clock):
            self._tick()
        self.live_speed=speed
        self.play_action.setText(f"开始 {speed:g}×")
        self._rate_origin = self.actual_speed = None
        text=f"现场仿真速度 {speed:g}×"
        if self.runner.active and self.runner.command_clock:
            text+=" · 当前脚本使用指令时钟"
        self.statusBar().showMessage(text,4000)

    def _fit_transport(self):
        style=(C.Qt.ToolButtonStyle.ToolButtonIconOnly if self.width()<650
               else C.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        for button in self.transport_buttons:
            button.setToolButtonStyle(style)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,"transport_buttons"):
            self._fit_transport()

    def _measure_speed(self,now):
        sim=self.session.clock
        if self.session.status!="running" or self.runner.active and self.runner.command_clock:
            self._rate_origin=self.actual_speed=None
        elif self._rate_origin is None or sim<self._rate_origin[1]:
            self._rate_origin=(now,sim)
            self.actual_speed=None
        else:
            wall,then=self._rate_origin
            if now-wall>=.5:
                self.actual_speed=(sim-then)/(now-wall)
                self._rate_origin=(now,sim)

    def _transport(self, action):
        if action in ("reset", "stop"):
            self.tip_drag.clear()
        if self.runner.debug_pause is not None and action in ("start", "step", "pause"):
            self.statusBar().showMessage("脚本停在断点，请在 Python 编辑器按 F5 继续或 F10 逐行执行。", 6000)
            return
        if action in ("reset", "stop", "pause", "step"):
            self._release_gamepad()
        self._transport_paused = action in ("pause", "step")
        if action in ("reset","stop"):
            self.runner.stop()
        if action == "step":
            self.session.pause()
        getattr(self.session, action)()
        self._last_tick = monotonic()
        self._acc = 0.
        self._rate_origin = self.actual_speed = None
        self.viewport.dirty = True
        self._readouts(self.session.state())

    def _release_gamepad(self):
        pad = self.workbenches.get("gamepad")
        if pad is not None:
            pad.release_control()

    def _toggle_teach(self):
        recorder = self.session.teach
        if recorder.active:
            self.log(f"已保存示教 · {recorder.stop()}")
        elif not self.runner.active:
            self.log(f"开始示教 · {recorder.start()}")
        self._readouts(self.session.state())

    def _export_teach(self):
        from .workbench_teach import export_recording
        export_recording(self)

    def _tick(self):
        now = monotonic()
        elapsed = min(.08, now - self._last_tick)
        self._last_tick = now
        was_active = self.runner.active
        previous_pause = self.runner.debug_pause
        try:
            if not self._transport_paused:
                self.runner.poll()
            if self.session.status == "running" and self.runner.debug_pause is None:
                speed=1. if self.runner.active and self.runner.command_clock else self.live_speed
                self._acc += elapsed*speed
                due = int(self._acc / self.session.dt + 1e-10)
                count = min(200, due)
                if count:
                    self.runner.advance_clock(count)
                    self._acc = max(0.,self._acc - due*self.session.dt)
            else:
                self._acc = 0.
            self._measure_speed(now)
        except Exception as exc:
            self.runner.stop()
            self.session.pause()
            self.log(f"仿真错误 · {exc}")
        # A finished script can be run again immediately, even between viewport frames.
        # A newly reached breakpoint also changes the editor's F5/F10 commands.
        if was_active != self.runner.active or previous_pause is not self.runner.debug_pause:
            self._readouts(self.session.state())

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() != C.QEvent.Type.WindowStateChange or not hasattr(self, "display_timer"):
            return
        was_minimized = bool(event.oldState() & C.Qt.WindowState.WindowMinimized)
        if self.isMinimized() and not was_minimized:
            self._resume_display_timer = self.display_timer.isActive()
            self.display_timer.stop()
        elif was_minimized and not self.isMinimized() and self._resume_display_timer:
            self._resume_display_timer = False
            self.viewport.dirty = True
            self.display_timer.start()
            C.QTimer.singleShot(0, self, lambda: self._display() if self.display_timer.isActive() else None)

    def _display(self):
        # Owned Windows tool widgets may still report isVisible() while the native owner is iconic.
        if self.isMinimized():
            return
        state = self.session.state()
        self._readouts(state)
        pad = self.workbenches.get("gamepad")
        self.tip_drag.sync(state, pad)
        if self.configuration_dock:
            self.configuration_dock.sync(state)
        if self.workspace.mode == "layout":
            self.workspace.board.refresh(state)
        pad_view = pad.scene_view if pad is not None and not pad.isMinimized() and pad.scene_view.isVisible() else None
        revision = self.session.reset_generation, self.session.engine.rect_revision
        needs_frame = self._last_clock != state["time"] or self.viewport.dirty or revision != self._last_view_revision
        if (self.viewport.isVisible() or pad_view) and not self._render_failed and needs_frame:
            try:
                if pad_view is not None:
                    pad_view.aim(state)
                self.viewport.draw_scene(self.session.engine, *(c.isChecked() for c in self.overlays))
                if pad_view is not None:
                    pad_view.present(self.viewport.image, state)
                if self.placement.active:
                    self.placement.outline.update()
                self._last_clock = state["time"]
                self._last_view_revision = revision
            except Exception as exc:
                self._render_failed = True
                if pad_view is not None:
                    pad_view.clear(f"三维渲染失败 · {exc}")
                self.log(f"三维渲染失败 · {exc}")
                self.statusBar().showMessage(str(exc), 12000)

    def _readouts(self, state):
        self.placement.sync()
        debug_pause = self.runner.debug_pause
        status = STATUS.get(self.session.status, self.session.status)
        if debug_pause is not None:
            status = f"脚本断点 · 第 {debug_pause['line']} 行"
        if self.runner.active and self.runner.command_clock:
            status+=" · 指令时钟"
        speed="" if self.actual_speed is None else f"   实速 {self.actual_speed:.2f}×"
        self.clock_text.setText(f"{status}   {state['time']:.3f} s{speed}   ")
        editor = self.workbenches.get("editor")
        if editor is not None and editor.isVisible():
            editor.sync_debug()
        tip = state["tip"]["pos"]
        pose="末端 XYZ  "+"   ".join(f"{x*1000:.1f}" for x in tip)+f"  mm    接触点 {len(state['contacts'])}"
        if self.width()<650:
            concise="TCP "+" ".join(f"{x*1000:.0f}" for x in tip)+f" mm · 接触 {len(state['contacts'])}"
            self.pose_text.setText(concise)
            self.pose_text.setToolTip(pose)
        else:
            self.pose_text.setText("  "+pose)
            self.pose_text.setToolTip("")
        contact_pairs = dict.fromkeys(" ↔ ".join(sorted((c["a"], c["b"]))) for c in state["contacts"])
        lines = []
        if self.selected and self.selected[0] == "scene":
            actual = state["objects"].get(self.selected[1])
            if actual is not None:
                lines.append("位置   " + "   ".join(f"{v*1000:.1f}" for v in actual) + " mm")
        shown = list(contact_pairs)[:3]
        if len(contact_pairs) > 3:
            shown.append(f"另有 {len(contact_pairs)-3} 对")
        lines.append("接触   " + ("、".join(shown) if shown else "无"))
        self.contacts_text.setText("\n".join(lines))
        feedback = state["joints"].get(self.joint_select.currentText())
        if feedback:
            display = degrees if feedback["kind"] == "hinge" else lambda x: x*1000
            unit = "°" if feedback["kind"] == "hinge" else " mm"
            target = feedback["target"]
            text = "无独立驱动" if target is None else f"{display(target):.2f}{unit}"
            self.feedback.setText(f"反馈 {display(feedback['value']):.2f}{unit}    目标 {text}")
            drive = feedback.get("drive")
            self.feedback.setToolTip(f"关节输出 {drive['joint_effort']:.4g} {drive['unit']}    "
                                     f"机械功率 {drive['power_w']:.4g} W" if drive else "被动或联动关节，仅显示反馈")
        else:
            self.feedback.setText("导入机器人或添加可动连杆后可控制关节。")
        if self.workspace.mode == "observe":
            pair = next(iter(contact_pairs),"无")
            more = f" 等 {len(contact_pairs)} 对" if len(contact_pairs)>1 else ""
            label=self.workspace.live
            reading=f"{self.joint_select.currentText()}   {self.feedback.text()}     接触   {pair}{more}"
            label.setToolTip(reading)
            label.setText(label.fontMetrics().elidedText(reading,C.Qt.TextElideMode.ElideMiddle,label.width()))
        self.run_btn.command.setEnabled(not self.runner.active and self.scripts.count()>0)
        self.abort_btn.command.setEnabled(self.runner.active)
        self.teach_action.setEnabled(not self.runner.active)
        self.teach_action.setText("结束示教" if self.session.teach.active else "录制示教")

    def _home(self):
        self.viewport.home(self.project.data["scene"], self.session.engine.framing())

    def _joint_selected(self, name):
        row = self.session.joints().get(name)
        enabled = row is not None and row["target"] is not None
        self.send_btn.command.setEnabled(enabled)
        self.goal.setEnabled(enabled)
        if enabled:
            display = degrees if row["kind"] == "hinge" else lambda x: x*1000
            self.goal.setRange(display(row["minimum"]), display(row["maximum"]))
            self.goal.setSuffix(" °" if row["kind"] == "hinge" else " mm")
            self.goal.setValue(display(row["target"]))

    def _send_goal(self):
        name = self.joint_select.currentText()
        joint = self.session.joints()[name]
        value = radians(self.goal.value()) if joint["kind"] == "hinge" else self.goal.value() / 1000
        # Decimal rounding in the display spin box can otherwise reject an exact endpoint.
        value = min(joint["maximum"], max(joint["minimum"], value))
        self.session.set_target(name, value)
        self.log(f"{name} 目标 {self.goal.text()}")
        self._readouts(self.session.state())


    def _node(self, parent, text, kind=None, name=None):
        node = W.QTreeWidgetItem(parent, [text])
        if kind:
            node.setData(0, C.Qt.ItemDataRole.UserRole, (kind, name))
            self.nodes[(kind, name)] = node
        return node

    def _rebuild_tree(self):
        self.tree.blockSignals(True)
        self.tree.clear()
        self.nodes = {}
        sheet = next((o for o in self.project.data["scene"]
                      if o["kind"] == "table" and o.get("workplane_grid") is True), None)
        empty = sheet is not None and not self.description["joints"]
        self.plane_tools.setVisible(empty)
        self.joint_panel.setVisible(not empty)
        self._node(self.tree, "机器人底座", "base", "base")
        links = self._node(self.tree, "连杆")
        bodies = {}
        for body in self.description["bodies"]:
            name = body["name"]
            bodies[name] = self._node(bodies.get(body["parent"], links), name, "link", name)
        joints = self._node(self.tree, "关节")
        joints.setHidden(empty)
        for joint in self.description["joints"]:
            self._node(joints, joint["name"], "joint", joint["name"])
        objects = self._node(self.tree, "场景物体")
        for obj in self.project.data["scene"]:
            label = "工作平面" if obj is sheet else KINDS[obj["kind"]]
            self._node(objects, f"{obj['name']} · {label}", "scene", obj["name"])
        self.tree.expandAll()
        if empty:
            links.setExpanded(False)
        self.tree.blockSignals(False)
        first = self.description["joints"]
        if first:
            self.select_node("joint", first[0]["name"])
        elif empty:
            self.select_node("scene", sheet["name"])
        else:
            self.select_node("base", "base")

    def select_node(self, kind, name):
        self.tree.setCurrentItem(self.nodes[(kind, name)])

    def _tree_selection(self, current, _previous):
        self.fields.clear()
        self._field_initial = {}
        self.selected = current.data(0, C.Qt.ItemDataRole.UserRole) if current else None
        self.apply_btn.command.setEnabled(bool(self.selected))
        if not self.selected:
            self.prop_title.setText("选择连杆、关节或场景物体")
            return
        kind, name = self.selected
        f = self.fields
        if kind == "joint":
            j = next(j for j in self.description["joints"] if j["name"] == name)
            unit = "rad" if j["kind"] == "hinge" else "m"
            self.prop_title.setText(f"{name} · {j['kind']} · {j['link']}")
            f.add("pos", "轴原点 / m", j["pos"])
            f.add("axis", "局部轴 XYZ", j["axis"])
            limits = f.add("range", f"限位 / {unit}", j["range"])
            if unit == "rad":
                lo,hi = (degrees(x) for x in j["range"])
                limits.setToolTip(f"{limits.text()} rad  ·  {lo:.2f}° 至 {hi:.2f}°")
            f.add("ref", f"零位 / {unit}", j["ref"])
            self.joint_select.setCurrentText(name)
        elif kind == "link":
            body = next(b for b in self.description["bodies"] if b["name"] == name)
            self.prop_title.setText(f"{name} · 刚体连杆")
            f.add("parent", "父连杆", body["parent"] or WORLD,
                  [WORLD] + [x for x in self.description["links"] if x != name])
            f.add("pos", "局部位置 / m", body["pos"])
        elif kind == "base":
            self.prop_title.setText("机器人底座 · 世界坐标")
            for key, label in [("pos","位置 / m"), ("euler","姿态 XYZ / rad")]:
                f.add(key, label, self.project.data["base"][key])
        elif kind == "scene":
            obj = next(x for x in self.project.data["scene"] if x["name"] == name)
            self.prop_title.setText(f"{name} · {KINDS[obj['kind']]}")
            for key, label in [("pos","初始位置 / m"), ("euler","姿态 XYZ / rad"), ("size","全尺寸 / m"),
                               ("rgba","颜色 RGBA"), ("friction","摩擦系数")]:
                f.add(key, label, obj[key])
            if obj["kind"] == "block":
                f.add("mass", "质量 / kg", obj["mass"])
        self._field_initial = {key:f.value(key) for key in f.widgets}
        self.placement.tree_selected(kind,name)

    def apply_properties(self):
        if not self.selected:
            return
        kind, name = self.selected
        f = self.fields
        def apply(p):
            if kind == "joint":
                robot.set_joint(p, name, f.numbers("pos",3), f.numbers("axis",3), f.numbers("range",2), f.numbers("ref",1)[0])
            elif kind == "link":
                parent = f.value("parent")
                robot.update_link(p, name, None if parent==WORLD else parent, f.numbers("pos",3))
            elif kind == "base":
                p.data["base"].update(pos=f.numbers("pos",3), euler=f.numbers("euler",3))
            elif kind == "scene":
                obj = next(x for x in p.data["scene"] if x["name"]==name)
                for key in ("pos","euler","size","rgba"):
                    obj[key] = f.numbers(key,4 if key=="rgba" else 3)
                for key in ("friction","mass"):
                    if key in f.widgets:
                        obj[key] = f.numbers(key,1)[0]
        self._change(apply, self.selected)
        self.log(f"已应用 {name} 的参数并重置仿真")

    def _link_choice(self):
        if self.selected and self.selected[0] == "link":
            return self.selected[1]
        return self.description["links"][0]

    def _add_link(self):
        dlg = FormDialog("添加刚体连杆", self)
        f = dlg.fields
        f.add("name", "连杆名", "link")
        f.add("parent", "父连杆", self._link_choice(), [WORLD]+self.description["links"])
        f.add("kind", "关节类型", "hinge", ["fixed","hinge","slide"])
        f.add("pos", "原点 / m", (0,0,0))
        f.add("axis", "局部轴 XYZ", (0,0,1))
        f.add("range", "限位 / rad 或 m", (-.8,.8))
        f.add("ref", "零位 / rad 或 m", 0)
        if dlg.exec():
            parent, name = f.value("parent"), f.value("name")
            self._change(lambda p: robot.add_link(p, name, None if parent==WORLD else parent,
                         f.value("kind"), f.numbers("pos",3), f.numbers("axis",3),
                         f.numbers("range",2), f.numbers("ref",1)[0]), ("link",name))

    def _add_mesh(self):
        path, _ = W.QFileDialog.getOpenFileName(self,"选择分件网格",str(self.project.root),"三角网格 (*.stl *.obj)")
        if not path:
            return
        dlg = FormDialog(f"添加外观 · {Path(path).name}", self)
        f = dlg.fields
        f.add("link","所属连杆",self._link_choice(),self.description["links"])
        f.add("unit","源模型单位","mm",["mm","cm","m"])
        f.add("pos","局部位置 / m",(0,0,0))
        f.add("euler","姿态 XYZ / rad",(0,0,0))
        if dlg.exec():
            name = f.value("link")
            self._change(lambda p: robot.import_mesh(p,path,name,f.value("unit"),
                         f.numbers("pos",3),f.numbers("euler",3)), ("link",name))

    def _set_tip(self):
        dlg = FormDialog("设置末端参考点", self)
        f = dlg.fields
        f.add("link","所属连杆",self._link_choice(),self.description["links"])
        f.add("pos","局部位置 / m",(0,0,0))
        if dlg.exec():
            self._change(lambda p: robot.set_tip(p,f.value("link"),f.numbers("pos",3)),
                         ("link",f.value("link")))

    def _edit_xml(self):
        dlg = W.QDialog(self)
        dlg.setWindowTitle("编辑机器人 XML · m / rad / kg")
        dlg.resize(780, 580)
        layout = W.QVBoxLayout(dlg)
        editor = W.QPlainTextEdit(robot.read_robot(self.project))
        editor.setFont(G.QFontDatabase.systemFont(G.QFontDatabase.SystemFont.FixedFont))
        editor.setLineWrapMode(W.QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(editor)
        message = W.QLabel()
        message.setWordWrap(True)
        layout.addWidget(message)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Save | W.QDialogButtonBox.StandardButton.Cancel)
        def save():
            try:
                self._change(lambda p: robot.apply_robot(p,editor.toPlainText()))
                dlg.accept()
            except Exception as exc:
                message.setText(str(exc))
                self.log(f"机器人 XML · {exc}")
        buttons.accepted.connect(save)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)
        dlg.exec()

    def _add_object(self):
        dlg = FormDialog("添加场景物体", self)
        f = dlg.fields
        f.add("name","对象名称","block")
        f.add("kind","类型","方块",list(KINDS.values()))
        if dlg.exec():
            name = f.value("name")
            kind = next(k for k,v in KINDS.items() if v==f.value("kind"))
            self._change(lambda p: p.data["scene"].append(scene.make_object(name,kind)), ("scene",name))

    def _remove_object(self):
        if not self.selected or self.selected[0] != "scene":
            raise ValueError("请先选择一个场景物体")
        name = self.selected[1]
        answer = W.QMessageBox.question(self, "移除场景物体", f"从项目中移除 {name} 并保存？")
        if answer == W.QMessageBox.StandardButton.Yes:
            def remove(p):
                p.data["scene"] = [obj for obj in p.data["scene"] if obj["name"]!=name]
            self._change(remove)

    def closeEvent(self, event):
        if not self._close_tools():
            event.ignore()
            return
        self.physics_timer.stop()
        self.display_timer.stop()
        self.device_timer.stop()
        self.window_health.shutdown()
        if self.configuration_dock:
            self.configuration_dock.shutdown()
        self.tip_drag.trial.shutdown()
        self.runner.stop()
        self.hardware.close()
        self.session.close()
        super().closeEvent(event)
