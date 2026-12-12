"""小屏复用同一编辑器、菜单和调试动作，切换布局不重建文档。"""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W


class InspectorLayout(W.QVBoxLayout):
    """短窗以组件的最小可用高度为准，避免为一行变量预留整页空白。"""
    def heightForWidth(self, width):
        margins = self.contentsMargins()
        width = max(1, width - margins.left() - margins.right())
        height = self.minimumSize().height()
        for i in range(self.count()):
            item = self.itemAt(i)
            if item.isEmpty() or not item.hasHeightForWidth():
                continue
            nested = item.widget().layout()
            required = nested.minimumHeightForWidth(width) if nested else item.heightForWidth(width)
            height += max(0, required - item.minimumSize().height())
        return height


class EditorLayout(W.QWidget):
    def __init__(self, editor, toolbar, runtime_action, split, bottom):
        super().__init__()
        self.editor = editor
        self.toolbar = toolbar
        self.bottom = bottom
        self.header = None
        self.compact = None
        self.preference = "auto"
        self.setObjectName("editorLayout")
        row = W.QHBoxLayout(self)
        row.setContentsMargins(0, 0, 3, 0)
        row.setSpacing(2)
        row.addWidget(editor.project_sources, 1)

        self.output = W.QToolButton()
        self.output.setObjectName("toggleEditorOutput")
        self.output.setText("输出")
        self.output.setCheckable(True)
        self.output.setChecked(True)
        self.output.setToolTip("显示或收起脚本输出。运行、报错或请求输入时自动展开。")
        self.output.toggled.connect(self.toggle_output)
        row.addWidget(self.output)
        # 两个面板都可调高。只通过显式按钮隐藏，避免拖到边缘后找不回输入框。
        split.setChildrenCollapsible(False)
        editor.script_input.installEventFilter(self)
        scroll = editor.output.verticalScrollBar()
        self.last_maximum = scroll.maximum()
        scroll.rangeChanged.connect(self.follow_output)

        self.button = W.QToolButton()
        self.button.setObjectName("editorTools")
        self.button.setText("更多")
        self.button.setToolTip("切换编辑器布局、查看运行环境和脚本工具")
        self.button.setPopupMode(W.QToolButton.ToolButtonPopupMode.InstantPopup)
        row.addWidget(self.button)
        self.menu = W.QMenu(self.button)
        self.button.setMenu(self.menu)
        self.modes = G.QActionGroup(self.menu)
        for key, label in (("auto", "随窗口高度调整"), ("compact", "精简布局"), ("full", "完整布局")):
            action = self.menu.addAction(label)
            action.setCheckable(True)
            action.setData(key)
            self.modes.addAction(action)
            action.setChecked(key == self.preference)
        self.modes.triggered.connect(self.select)
        self.separator = self.menu.addSeparator()
        self.menu.addAction(editor.actions["reference"])
        editor.search.menu.setTitle("查找和替换")
        self.menu.addMenu(editor.search.menu)
        self.menu.addAction(editor.drafts.action)
        self.menu.addAction(runtime_action)
        editor.statusBar().messageChanged.connect(self.show_status)

    def attach(self, header, files_menu):
        self.header = header
        files_menu.setTitle("项目脚本")
        self.menu.insertMenu(self.separator, files_menu)
        self.update_layout()

    def select(self, action):
        self.preference = action.data()
        self.update_layout()

    def update_layout(self):
        # 判断的是外层窗口高度，不能用收起标题后会变大的源码区反推布局。
        short = self.editor.window().height() < (550 if self.header is not None else 415)
        compact = short if self.preference == "auto" else self.preference == "compact"
        if self.header is not None:
            self.header.setVisible(not compact)
        if self.compact == compact:
            return
        self.compact = compact
        self.editor.menuBar().setVisible(not compact)
        self.toolbar.setStyleSheet("QToolBar { padding: 1px; spacing: 1px; }"
                                   "QToolButton { padding: 2px 5px; }" if compact else "")
        self.editor.project_sources.layout().setContentsMargins(3, 0 if compact else 3, 3, 0 if compact else 3)
        self.show_status()

    def show_status(self):
        bar = self.editor.statusBar()
        bar.setVisible(not self.compact or bool(bar.currentMessage()))

    def toggle_output(self, visible):
        self.bottom.setVisible(visible)
        if visible:
            self.scroll_to_end()

    def scroll_to_end(self):
        bar = self.editor.output.verticalScrollBar()
        bar.setValue(bar.maximum())

    def follow_output(self, minimum, maximum):
        # 收起标准输入会连续两次改变可见行数。正在回看旧行时保持当前位置。
        follow = self.editor.output.verticalScrollBar().value() >= self.last_maximum
        self.last_maximum = maximum
        if follow:
            self.scroll_to_end()

    def eventFilter(self, obj, event):
        if event.type() == C.QEvent.Type.ShowToParent:
            self.output.setChecked(True)
            C.QTimer.singleShot(0, self, self.scroll_to_end)
        return super().eventFilter(obj, event)
