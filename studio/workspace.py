"""主窗口的面板布局与 Qt 动作检索，不持有仿真状态。"""
import re
from unicodedata import normalize

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from shiboken6 import isValid
from .interface_resources import caption, text


MODES = {"layout": "布局", "control": "操控", "program": "编程", "observe": "观察"}
PAGES = {
    "layout": (("view", "自由布局"),),
    "control": (("view", "三维视图"), ("right", "关节与属性"), ("tree", "项目结构"), ("log", "脚本与日志")),
    "program": (("code", "源代码"), ("view", "三维视图")),
    "observe": (("view", "三维视图"),),
}
ALIASES = {
    "workspace_layout": "自由布局 分区 拆分 工作区 workspace layout areas",
    "new_experiment": "新建自己的实验 写自己的 Python 第一次写程序 手柄试车 桌面视觉 starter new experiment create personal project",
    "new": "新工程 project new", "open": "载入 工程 project open", "save": "保存项目 project save",
    "save_as": "复制工程 project copy save as", "examples": "样例 示例库 sample demo example gallery",
    "archive_export": "工程打包 备份 迁移 换机 project backup archive zip export",
    "archive_import": "打开备份 恢复工程 迁移 换机 restore archive zip import",
    "import_robot": "模型导入 robot model import MJCF URDF", "add_link": "关节 link body joint",
    "add_mesh": "mesh visual STL OBJ", "set_tip": "TCP 末端执行器 tool center point end effector",
    "xml": "MJCF 配置 source", "add_object": "scene cube block obstacle 方块 障碍物",
    "remove_object": "delete object 删除", "editor": "Python 代码脚本编程 code editor",
    "instruments": "RGB-D camera sensor encoder depth 相机 传感器 编码器 录像",
    "vision": "OpenCV 图像 棋盘 标定 calibration 视觉实验室", "arduino": "固件 串口 firmware serial 编译",
    "desk_cv": "CV Pocket 3 USB 实拍 桌面 方块 数据清洗 相机 三色 棋盘标定 冻结同步",
    "runs": "曲线 数据分析 对比 analysis plot encoder RMS compare",
    "replay": "3D 三维回放 motion replay playback 动画 导出视频",
    "gamepad": "手柄 控制器 摇杆 XInput gamepad joystick USB",
    "gamepad_dock": "手柄 停靠 摇杆 gamepad panel dock",
    "tip_drag": "小臂末端 鼠标 拖动 预览 IK 位置 逆解 tip drag",
    "reach_view": "全域 可达范围 工作空间 俯视 workspace reach",
    "transmission": "驱动 电机 V2 传动 齿轮 负载 力矩 力 齿隙 drive torque load",
    "v2_layout": "V2 臂长 孔距 底座 对比 试排 length base layout",
    "encoder_live": "编码器 对照 误差 同步 serial encoder twin",
    "planning": "路径规划 碰撞 避障 逆解 笛卡尔 IK RRT collision planning",
    "waypoints": "路点 轨迹 waypoint trajectory keyframe",
    "start": "开始仿真 play start simulation", "step": "步进 step physics", "pause": "暂停 pause simulation",
    "reset": "复位 reset simulation", "stop": "停止 stop simulation",
    "home_view": "camera home frame fit 视图 相机 复位", "send_goal": "关节点动 目标 joint target",
    "scene_placement": "scene place drag move rotate 场景 初态 移动 旋转 拖动 网格",
    "assembly": "装配模型 零件 隔离 爆炸图 分解 assemble assembly explode isolate",
    "apply_properties": "属性 编辑 apply properties", "import_script": "import python script",
    "run_script": "脚本运行 run python script", "abort_script": "结束脚本 abort stop script",
    "teach": "示教录制 record teach", "export_teach": "导出 示教脚本 路点 关键帧 export teach python keyframe",
    "workspace_control": "操纵 手动 manual control workspace layout 布局",
    "workspace_program": "写代码 programming coding workspace layout 布局",
    "workspace_observe": "观看 观察 view observe workspace layout 布局",
    "editor_breakpoint": "断点 debug breakpoint", "editor_next": "逐行 step over debug",
    "editor_run": "继续 调试 run debug continue python", "editor_save": "保存脚本 save code",
}


def search_key(text):
    return " ".join(re.findall(r"[\w]+", normalize("NFKC", text).replace("_", " ").casefold()))


class CommandFinder(W.QDialog):
    def __init__(self, host, parent):
        super().__init__(parent)
        self.setObjectName("commandFinder")
        self.tr_ui = host.interface.tr
        self.commands = host.interface.commands
        self.setWindowTitle(self.tr_ui("finder.title"))
        self.setWindowModality(C.Qt.WindowModality.WindowModal)
        self.resize(min(610, max(340, parent.width()-36)), min(430, max(230, parent.height()-68)))
        layout = W.QVBoxLayout(self)
        self.query = W.QLineEdit()
        self.query.setObjectName("commandQuery")
        self.query.setPlaceholderText(self.tr_ui("finder.placeholder"))
        self.query.setClearButtonEnabled(True)
        layout.addWidget(self.query)
        self.results = W.QTreeWidget()
        self.results.setObjectName("commandResults")
        self.results.setHeaderLabels([self.tr_ui("finder." + key) for key in ("command", "group", "shortcut")])
        self.results.setRootIsDecorated(False)
        self.results.setIndentation(0)
        self.results.setUniformRowHeights(True)
        self.results.header().setStretchLastSection(False)
        self.results.header().setSectionResizeMode(0,W.QHeaderView.ResizeMode.Stretch)
        for i in (1, 2):
            self.results.header().setSectionResizeMode(i,W.QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.results,1)
        self.note = W.QLabel()
        layout.addWidget(self.note)
        self.entries = list(host.interface.commands.entries(host.interface.language))
        editor = host.workbenches.get("editor")
        self.editing = editor is not None and editor.window() is parent
        self.query.textChanged.connect(self.filter)
        for action, _, _ in self.entries:
            action.changed.connect(self._refresh)
        self.query.returnPressed.connect(self.choose)
        self.results.itemActivated.connect(lambda *_: self.choose())
        self.query.installEventFilter(self)
        self.filter("")
        self.query.setFocus()

    def _refresh(self):
        if self.isVisible():
            self.filter(self.query.text())

    def filter(self, query):
        current = self.results.currentItem()
        # Preserve keyboard selection on status changes, not while typing a more precise name.
        previous = (current.data(0,C.Qt.ItemDataRole.UserRole)
                    if current is not None and query == getattr(self,"_last_query",None) else None)
        self._last_query = query
        terms = search_key(query).split()
        matches = []
        for action, name, group in self.entries:
            if not isValid(action) or not action.isVisible() or not action.isEnabled():
                continue
            label = action.text().replace("&", "")
            hotkey = action.shortcut().toString()
            primary = search_key(label)
            key = action.property("commandId")
            words = search_key(f"{label} {group} {name} {key} {text(key)} {text(key,'en')} {ALIASES.get(name,'')} {hotkey}")
            if all(term in words for term in terms):
                score = sum(3 if term in primary else 1 for term in terms)
                if terms and primary == " ".join(terms):
                    score += 10
                    # 同名「保存」与当前可见编辑器的 Ctrl+S 一致。
                    if self.editing and action.objectName().startswith("editor_"):
                        score += 1
                elif terms and primary.startswith(" ".join(terms)):
                    score += 4
                matches.append((-score,action,group,hotkey,label))
        self.results.clear()
        selected = None
        for _,action,group,hotkey,label in sorted(matches,key=lambda item:item[0]):
            item = W.QTreeWidgetItem(self.results,[label, group, hotkey])
            item.setData(0,C.Qt.ItemDataRole.UserRole,action)
            if action is previous:
                selected = item
        if matches:
            self.results.setCurrentItem(selected or self.results.topLevelItem(0))
        self.note.setText(self.tr_ui("finder.count", count=len(matches)) if matches else self.tr_ui("finder.none"))

    def eventFilter(self, obj, event):
        if (obj is self.query and event.type()==C.QEvent.Type.KeyPress
                and event.key() in (C.Qt.Key.Key_Down,C.Qt.Key.Key_Up)):
            count = self.results.topLevelItemCount()
            if count:
                index = self.results.indexOfTopLevelItem(self.results.currentItem())
                delta = 1 if event.key()==C.Qt.Key.Key_Down else -1
                self.results.setCurrentItem(self.results.topLevelItem(max(0,min(count-1,index+delta))))
            return True
        return super().eventFilter(obj,event)

    def choose(self):
        item = self.results.currentItem()
        if item is None:
            return
        action = item.data(0,C.Qt.ItemDataRole.UserRole)
        if not isValid(action) or not action.isEnabled() or not action.isVisible():
            self.filter(self.query.text())
            return
        key = action.property("commandId")
        self.accept()
        self.commands.trigger(key)


class Workspace(C.QObject):
    def __init__(self, host, outer, split, middle, tree, view, log, right):
        super().__init__(host)
        self.host, self.split, self.middle = host, split, middle
        self.tree, self.view, self.log, self.right = tree, view, log, right
        self.live = W.QLabel()
        self.live.setObjectName("observationReadout")
        # A first reading or a long contact name must not resize the camera during a drag.
        self.live.setTextFormat(C.Qt.TextFormat.PlainText)
        self.live.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Fixed)
        self.live.setFixedHeight(self.live.fontMetrics().height()+5)
        self.view.layout().addWidget(self.live)
        self.mode = "control"
        self.compact = host.width()<900
        self.widths = {"control":[0,175,650,248], "program":[580,0,430,0]}
        self.heights = [540,170]
        self.last_page = {mode:items[0][0] for mode,items in PAGES.items()}
        self.finder = None
        self.bar = W.QWidget()
        self.bar.setSizePolicy(W.QSizePolicy.Policy.Expanding,W.QSizePolicy.Policy.Fixed)
        row = W.QHBoxLayout(self.bar)
        row.setContentsMargins(3,0,2,0)
        row.setSpacing(2)
        modes = host.menuBar().addMenu("工作区(&W)")
        group = G.QActionGroup(host)
        self.mode_actions = {}
        for key,label in MODES.items():
            action = host._action(modes,"workspace_"+key,label,lambda k=key:self.select(k))
            action.setCheckable(True)
            action.setChecked(key==self.mode)
            group.addAction(action)
            self.mode_actions[key] = action
            button = W.QToolButton()
            button.setObjectName("layout_"+key)
            button.setDefaultAction(action)
            button.setStyleSheet("QToolButton { padding: 5px 10px; }")
            row.addWidget(button)
        self.pages = W.QComboBox()
        self.pages.setObjectName("workspacePage")
        self.pages.setAccessibleName("当前工作区面板")
        self.pages.currentIndexChanged.connect(lambda _:self._page_changed())
        row.addWidget(self.pages)
        from .regions import RegionBoard
        self.board = RegionBoard(self)
        outer.addWidget(self.board, 1)
        self.layouts = W.QToolButton()
        self.layouts.setText("布局方案")
        self.layouts.setObjectName("areaLayouts")
        self.layouts.setPopupMode(W.QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = W.QMenu(self.layouts)
        menu.aboutToShow.connect(lambda: self.board.layouts_menu(menu))
        self.layouts.setMenu(menu)
        row.addWidget(self.layouts)
        self.save_layout = host._action(modes, "save_layout", "保存当前布局…", self.board.save_as)
        self.zoom_area = host._action(modes, "zoom_area", "最大化或还原当前区域", self.board.zoom_current, "Ctrl+Alt+Space")
        self.save_button = W.QToolButton()
        self.save_button.setDefaultAction(self.save_layout)
        self.save_button.setText("保存布局…")
        row.addWidget(self.save_button)
        self.pad_action = host._action(modes, "gamepad_dock", "手柄面板", lambda:host.show_tool("gamepad", dock=True))
        self.pad_action.setToolTip("在三维视图或代码旁操作手柄，可调宽度或切回独立窗口")
        self.pad_button = W.QToolButton()
        self.pad_button.setDefaultAction(self.pad_action)
        self.pad_button.setObjectName("gamepadPanel")
        row.addWidget(self.pad_button)
        row.addStretch()
        modes.addSeparator()
        command = host._action(modes,"commands","搜索命令…",self.find,"Ctrl+K")
        command.setShortcutContext(C.Qt.ShortcutContext.ApplicationShortcut)
        self.search = search = W.QToolButton()
        search.setObjectName("searchCommands")
        search.setDefaultAction(command)
        search.setText("搜索命令   Ctrl+K")
        row.addWidget(search)
        outer.insertWidget(0,self.bar)
        outer.setStretchFactor(split,1)
        self.code = W.QWidget()
        self.code.setObjectName("workspaceSource")
        self.codebox = W.QVBoxLayout(self.code)
        self.codebox.setContentsMargins(0,0,0,0)
        self.codebox.setSpacing(0)
        self.code_header = W.QWidget()
        header = W.QHBoxLayout(self.code_header)
        header.setContentsMargins(0,0,0,0)
        self.filename = W.QLabel("Python 编辑器")
        self.filename.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Preferred)
        header.addWidget(self.filename,1)
        files = W.QToolButton()
        files.setObjectName("workspaceScripts")
        files.setText("项目脚本")
        files.setPopupMode(W.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.files_menu = W.QMenu(files)
        self.files_menu.aboutToShow.connect(self._list_scripts)
        files.setMenu(self.files_menu)
        header.addWidget(files)
        self.codebox.addWidget(self.code_header)
        split.insertWidget(0,self.code)
        # Keep the view elastic after inserting the source pane before the tree.
        for i,stretch in enumerate((1,0,1,0)):
            split.setStretchFactor(i,stretch)
        self.project_shortcuts = {act:act.shortcut() for act in host.findChildren(G.QAction)
                                  if act.objectName() in {"action_new","action_open","action_save"}}
        self._set_pages()
        self._arrange()
        self.central = outer.parentWidget()
        self.central.installEventFilter(self)

    def embedded(self, window):
        return window is not None and window.parentWidget() is self.code

    def dock_editor(self, editor):
        if not self.embedded(editor):
            editor.setParent(self.code,C.Qt.WindowType.Widget)
            editor.statusBar().setSizeGripEnabled(False)
            self.codebox.addWidget(editor,1)
            editor.windowTitleChanged.connect(self.filename.setText)
            editor.layout_tools.attach(self.code_header,self.files_menu)
        self.filename.setText(editor.windowTitle())
        editor.show()
        editor.sync_debug()
        if self.code.isVisible():
            self.host.activateWindow()
            editor.sources.stack.currentWidget().setFocus()

    def reveal_code(self):
        if self.mode == "layout":
            self.host.show_tool("editor")
            return
        if self.mode != "program":
            self.select("program")
        self.pages.setCurrentIndex(self.pages.findData("code"))

    def _list_scripts(self):
        self.files_menu.clear()
        editor = self.host.workbenches.get("editor")
        if editor is None:
            return
        for i in range(self.host.scripts.count()):
            rel = self.host.scripts.itemData(i)
            path = self.host.project.root / rel
            action = self.files_menu.addAction(rel)
            action.triggered.connect(self.host._guard(lambda p=path:editor.open_path(p)))
            action.setEnabled(not self.host.runner.debugging)
        if self.files_menu.isEmpty():
            self.files_menu.addAction("当前项目没有脚本").setEnabled(False)

    def _remember_size(self):
        if self.compact or not self.host.isVisible():
            return
        if self.mode in self.widths:
            self.widths[self.mode] = self.split.sizes()
        if self.mode == "control":
            self.heights = self.middle.sizes()

    def select(self, mode):
        if mode == self.mode:
            if mode == "program":
                self.reveal_code()
            return
        self._remember_size()
        if self.mode == "layout":
            self.board.leave()
        self.mode = mode
        if mode == "layout":
            self.board.enter()
        self.mode_actions[mode].setChecked(True)
        self._set_pages()
        self._arrange()
        if mode=="program":
            editor = self.host.workbenches.get("editor")
            if editor is None or (not editor.isVisible() and not self.embedded(editor)):
                self.host.show_tool("editor")
            else:
                self.dock_editor(editor)

    def _set_pages(self):
        self.pages.blockSignals(True)
        self.pages.clear()
        for key,label in PAGES[self.mode]:
            self.pages.addItem(caption(label, self.host.property("uiLanguage")), key)
        self.pages.setCurrentIndex(self.pages.findData(self.last_page[self.mode]))
        self.pages.blockSignals(False)

    def _page_changed(self):
        if self.pages.currentIndex()>=0:
            self.last_page[self.mode] = self.pages.currentData()
            self._arrange()
            if self.pages.currentData() == "code":
                editor = self.host.workbenches.get("editor")
                if self.embedded(editor) and editor.isVisible():
                    editor.sources.stack.currentWidget().setFocus()

    def _arrange(self):
        page = self.last_page[self.mode]
        single = self.compact
        program = self.mode=="program"
        control = self.mode=="control"
        self.pages.setVisible(single and len(PAGES[self.mode])>1)
        layout = self.mode == "layout"
        self.layouts.setVisible(layout)
        self.save_button.setVisible(layout and not single)
        self.zoom_area.setEnabled(layout)
        self.save_layout.setEnabled(layout)
        if layout:
            if self.code.parentWidget() is self.split:
                self.code.hide()
            self.board.tools.shortcuts()
            return
        self.code.setVisible(program and (not single or page=="code"))
        for act,shortcut in self.project_shortcuts.items():
            act.setShortcut(G.QKeySequence() if not self.code.isHidden() else shortcut)
        self.tree.setVisible(control and (not single or page=="tree"))
        self.right.setVisible(control and (not single or page=="right"))
        view = not single or page=="view"
        log = control and (not single or page=="log")
        self.view.setVisible(view)
        self.log.setVisible(log)
        self.live.setVisible(self.mode=="observe")
        self.middle.setVisible(view or log)
        if not single and self.mode in self.widths:
            self.split.setSizes(self.widths[self.mode])
            if control:
                self.middle.setSizes(self.heights)

    def update_search(self, small=None):
        if small is None:
            small = self.central.width() < 680
        language = self.host.property("uiLanguage")
        hotkey = self.search.defaultAction().shortcut().toString()
        label = text("finder.search" if small else "finder.title", language)
        self.search.setText(label if small or not hotkey else f"{label}   {hotkey}")
        self.save_button.setText(caption("保存布局…", language))

    def eventFilter(self, obj, event):
        if obj is self.central and event.type()==C.QEvent.Type.Resize:
            compact = event.size().width()<900
            small = event.size().width()<680
            self.update_search(small)
            self.pad_button.setVisible(not small)
            if compact != self.compact:
                self._remember_size()
                self.compact = compact
                self._arrange()
                if self.mode == "layout":
                    self.board.adapt(compact)
        return super().eventFilter(obj,event)

    def find(self):
        if W.QApplication.activeModalWidget() is not None:
            return
        parent = W.QApplication.activeWindow() or self.host
        focus = W.QApplication.focusWidget()
        dialog = CommandFinder(self.host,parent)
        self.finder = dialog
        dialog.setAttribute(C.Qt.WidgetAttribute.WA_DeleteOnClose)
        def return_focus(_):
            self.finder = None
            if parent.isVisible():
                parent.activateWindow()
                if focus is not None and focus.isVisible():
                    focus.setFocus()
        dialog.finished.connect(return_focus)
        dialog.show()
        dialog.query.setFocus()
