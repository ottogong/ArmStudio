"""工程内 traceback 帧的源码定位。原编辑文档须保留其撤销栈和未保存内容。"""
from hashlib import sha256
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W


class ErrorLocations(W.QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.setObjectName("errorLocations")
        self.failure = None
        self.located = False
        self.marked = None
        self.mark_id = int(G.QTextFormat.Property.UserProperty) + 7
        row = W.QHBoxLayout(self)
        row.setContentsMargins(4, 1, 4, 1)
        row.setSpacing(3)
        self.frames = W.QComboBox()
        self.frames.setObjectName("exceptionFrames")
        self.frames.setAccessibleName("异常调用栈，最近的工程代码在前")
        self.frames.setMinimumContentsLength(6)
        self.frames.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        row.addWidget(self.frames, 1)
        self.frames.activated.connect(self.locate)
        self.locate_btn = self.button(row, "定位", "查看选中的报错位置（F4 切换工程栈帧）", self.locate)
        self.edit_btn = self.button(row, "编辑文件", "打开该工程文件在磁盘上的当前版本", self.edit_source)
        self.button(row, "×", "返回编辑并隐藏本次异常位置", self.dismiss)
        self.hide()
        for key, direction in (("F4", 1), ("Shift+F4", -1)):
            shortcut = G.QShortcut(G.QKeySequence(key), editor)
            shortcut.setContext(C.Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda d=direction: self.cycle(d))

    @staticmethod
    def button(row, label, tip, action):
        btn = W.QToolButton()
        btn.setText(label)
        btn.setToolTip(tip)
        btn.setAccessibleName(tip)
        btn.clicked.connect(lambda _: action())
        row.addWidget(btn)
        return btn

    def clear_mark(self):
        if self.marked is not None:
            self.marked.setExtraSelections([s for s in self.marked.extraSelections()
                                           if not s.format.property(self.mark_id)])
            self.marked = None

    def dismiss(self):
        self.clear_mark()
        self.failure, self.located = None, False
        self.hide()
        self.editor.sources.stack.setCurrentWidget(self.editor.code)
        self.editor.code.setFocus()

    def receive(self, failure):
        self.clear_mark()
        self.failure, self.located = failure, False
        self.frames.clear()
        if not failure or not failure["frames"]:
            self.hide()
            return
        root = self.editor.host.project.root
        for frame in failure["frames"]:
            ref = Path(frame["file"]).relative_to(root)
            self.frames.addItem(f"{ref.as_posix()}:{frame['line']}  ·  {frame['function']}")
        self.setVisible(True)
        self.edit_btn.setEnabled(True)
        if not self.editor.code.document().isModified():
            self.locate(0)
        else:
            self.editor.statusBar().showMessage("脚本报错。按 F4 查看执行时源码，当前修改保留。", 5000)

    def cycle(self, direction):
        if not self.failure or not self.frames.count():
            return
        index = ((self.frames.currentIndex()+direction) % self.frames.count()) if self.located else 0
        self.locate(index)

    def locate(self, index=None):
        if not self.failure or not self.frames.count():
            return
        if index is None:
            index = self.frames.currentIndex()
        self.frames.setCurrentIndex(index)
        self.located = True
        self.clear_mark()
        frame = self.failure["frames"][index]
        path = Path(frame["file"])
        snapshot = self.failure["sources"].get(str(path), {})
        editor = self.editor
        view = editor.sources.view_for(path, snapshot)
        self.edit_btn.setEnabled(path.is_file() and not editor._debugging())
        if view is None:
            editor.statusBar().showMessage("此帧无可核对的执行源码，可打开磁盘文件。", 5000)
            return
        self.highlight(view, frame["line"])
        editor._cursor()

    def highlight(self, view, line):
        block = view.document().findBlockByNumber(line-1)
        if not block.isValid():
            return
        cursor = G.QTextCursor(block)
        mark = W.QTextEdit.ExtraSelection()
        mark.cursor = cursor
        mark.format.setBackground(G.QColor("#ffdbd8"))
        mark.format.setProperty(self.mark_id, True)
        mark.format.setProperty(G.QTextFormat.Property.FullWidthSelection, True)
        view.setExtraSelections(view.extraSelections()+[mark])
        view.setTextCursor(cursor)
        view.centerCursor()
        self.marked = view

    def edit_source(self):
        if not self.failure or self.editor._debugging():
            return
        frame = self.failure["frames"][self.frames.currentIndex()]
        path = Path(frame["file"])
        snapshot = self.failure["sources"].get(str(path), {})
        editor = self.editor
        if editor.path != path:
            editor.host._guard(lambda: editor.open_path(path,module=True))()
            if editor.path != path:
                return
        self.clear_mark()
        editor.sources.stack.setCurrentWidget(editor.code)
        if (not editor.code.document().isModified() and editor.on_disk is not None
                and sha256(editor.on_disk).hexdigest() == snapshot.get("sha256")):
            self.highlight(editor.code, frame["line"])
        else:
            editor.statusBar().showMessage("当前编辑版本与报错时不同。按 F4 可继续查看执行时源码。", 5000)
        editor.code.setFocus()
