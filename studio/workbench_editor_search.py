"""在当前可见的 Qt 源码文档中查找、替换和跳行。"""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W


class SourceSearch(W.QWidget):
    def __init__(self, editor, toolbar):
        super().__init__(editor)
        self.editor = editor
        self.setObjectName("editorSearch")
        self.query = W.QLineEdit()
        self.query.setObjectName("searchText")
        self.query.setPlaceholderText("查找文本")
        self.query.setAccessibleName("查找文本")
        self.replacement = W.QLineEdit()
        self.replacement.setObjectName("replaceText")
        self.replacement.setPlaceholderText("替换为")
        self.replacement.setAccessibleName("替换为")
        rows = W.QVBoxLayout(self)
        rows.setContentsMargins(4, 2, 4, 2)
        rows.setSpacing(2)
        row = W.QHBoxLayout()
        row.setSpacing(3)
        rows.addLayout(row)
        row.addWidget(self.query, 1)
        for label, tip, fn in (("↑", "上一个（Shift+F3）", lambda: self.find(True)),
                               ("↓", "下一个（F3）", self.find),
                               ("×", "关闭查找（Esc）", self.dismiss)):
            btn = W.QToolButton()
            btn.setText(label)
            btn.setToolTip(tip)
            btn.setAccessibleName(tip)
            btn.clicked.connect(lambda checked=False, action=fn: action())
            row.addWidget(btn)
        self.replace_row = W.QWidget()
        rr = W.QHBoxLayout(self.replace_row)
        rr.setContentsMargins(0, 0, 0, 0)
        rr.setSpacing(3)
        rr.addWidget(self.replacement, 1)
        self.one = W.QPushButton("替换")
        self.every = W.QPushButton("全部替换")
        self.every.setObjectName("replaceAll")
        self.every.setToolTip("在替换框内按 Ctrl+Enter")
        self.one.clicked.connect(self.replace)
        self.every.clicked.connect(self.replace_all)
        rr.addWidget(self.one)
        rr.addWidget(self.every)
        rows.addWidget(self.replace_row)
        W.QWidget.setTabOrder(self.query, self.replacement)
        self.query.textChanged.connect(self.locate)
        self.query.installEventFilter(self)
        self.replacement.installEventFilter(self)
        self.replacement.returnPressed.connect(self.replace)
        self.want_replace = False
        self.setVisible(False)
        self.menu = W.QMenu(editor)
        for key, title, shortcut, fn in (
                ("find", "查找…", "Ctrl+F", lambda: self.open(False)),
                ("replace", "替换…", "Ctrl+H", lambda: self.open(True)),
                ("findNext", "下一个匹配", "F3", self.find),
                ("findPrev", "上一个匹配", "Shift+F3", lambda: self.find(True)),
                ("goto", "跳到行…", "Ctrl+G", self.goto)):
            act = G.QAction(title, editor)
            act.setObjectName("editor_" + key)
            act.setShortcut(shortcut)
            act.setShortcutContext(C.Qt.ShortcutContext.WidgetWithChildrenShortcut)
            act.triggered.connect(lambda checked=False, action=fn: action())
            editor.addAction(act)
            self.menu.addAction(act)
        self.menu_button = W.QToolButton()
        self.menu_button.setText("查找")
        self.menu_button.setPopupMode(W.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu_button.setMenu(self.menu)
        toolbar.addWidget(self.menu_button)
        close = G.QShortcut(G.QKeySequence("Esc"), self)
        close.setContext(C.Qt.ShortcutContext.WidgetWithChildrenShortcut)
        close.activated.connect(self.dismiss)

    def view(self):
        return self.editor.sources.stack.currentWidget()

    def sync(self):
        editable = not self.view().isReadOnly()
        self.replace_row.setVisible(self.want_replace and editable)
        self.notice("当前源码只读，可查找" if self.want_replace and not editable else "")

    def notice(self, text):
        if text:
            self.editor.statusBar().showMessage(text, 3500)
        else:
            self.editor.statusBar().clearMessage()

    def open(self, replace):
        view = self.view()
        selection = view.textCursor().selectedText()
        if selection and "\u2029" not in selection:
            with C.QSignalBlocker(self.query):
                self.query.setText(selection)
        self.want_replace = replace
        self.show()
        self.sync()
        self.query.setFocus()
        self.query.selectAll()

    def dismiss(self):
        self.hide()
        self.view().setFocus()

    def eventFilter(self, obj, event):
        if (event.type() == C.QEvent.Type.KeyPress
                and event.key() in (C.Qt.Key.Key_Return, C.Qt.Key.Key_Enter)):
            if obj is self.query:
                self.find(bool(event.modifiers() & C.Qt.KeyboardModifier.ShiftModifier))
                return True
            if obj is self.replacement and event.modifiers() & C.Qt.KeyboardModifier.ControlModifier:
                self.replace_all()
                return True
        return super().eventFilter(obj, event)

    def locate(self):
        return self.find(include_selection=True)

    def find(self, backward=False, include_selection=False):
        text = self.query.text()
        if not text:
            if self.isHidden():
                self.open(False)
            return False
        view = self.view()
        doc = view.document()
        cursor = view.textCursor()
        start = cursor.selectionStart() if backward or include_selection else cursor.selectionEnd()
        flags = G.QTextDocument.FindFlag.FindCaseSensitively
        if backward:
            flags |= G.QTextDocument.FindFlag.FindBackward
        hit = doc.find(text, start, flags)
        wrapped = hit.isNull()
        if wrapped:
            hit = doc.find(text, doc.characterCount()-1 if backward else 0, flags)
        if hit.isNull():
            self.notice("未找到匹配文本")
            return False
        view.setTextCursor(hit)
        view.ensureCursorVisible()
        self.notice("已从另一端继续查找" if wrapped else "")
        return True

    def replace(self):
        view = self.view()
        text = self.query.text()
        if view.isReadOnly() or not text:
            return
        if view.textCursor().selectedText() != text and not self.find(include_selection=True):
            return
        if text != self.replacement.text():
            cursor = view.textCursor()
            cursor.insertText(self.replacement.text())
            view.setTextCursor(cursor)
        self.find()

    def replace_all(self):
        view = self.view()
        text, replacement = self.query.text(), self.replacement.text()
        if view.isReadOnly() or not text:
            return
        if text == replacement:
            self.notice("查找与替换文本相同")
            return
        doc = view.document()
        flags = G.QTextDocument.FindFlag.FindCaseSensitively
        hit = doc.find(text, 0, flags)
        count = 0
        edit = G.QTextCursor(doc)
        edit.beginEditBlock()
        while not hit.isNull():
            hit.insertText(replacement)
            count += 1
            hit = doc.find(text, hit.position(), flags)
        edit.endEditBlock()
        self.notice(f"已替换 {count} 处" if count else "未找到匹配文本")

    def goto(self):
        view = self.view()
        line, ok = W.QInputDialog.getInt(self.editor, "跳到行", f"行号（1–{view.blockCount()}）",
                                         view.textCursor().blockNumber()+1, 1, view.blockCount())
        if ok:
            view.setTextCursor(G.QTextCursor(view.document().findBlockByNumber(line-1)))
            view.centerCursor()
            view.window().activateWindow()
            view.setFocus()
