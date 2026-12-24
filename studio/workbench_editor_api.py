"""Qt 补全弹窗与可运行的工程内 Python 接口示例。"""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .editor_api import HELP, METHODS, ROBOT_HELP, ROBOT_METHODS, candidates, context, example, robot_example
from .experiment_help import API as EXPERIMENT_API, snippet


def _units(text):
    return len(text.encode("utf-16-le"))//2


class ApiCompletion:
    def __init__(self, editor):
        self.editor=editor
        self.code=editor.code
        self.suggestions=W.QCompleter(self.code)
        self.model=G.QStandardItemModel(self.code)
        self.suggestions.setModel(self.model)
        self.suggestions.setWidget(self.code)
        self.suggestions.setCompletionMode(W.QCompleter.CompletionMode.PopupCompletion)
        self.suggestions.setMaxVisibleItems(7)
        self.suggestions.popup().setObjectName("pythonSuggestions")
        self.suggestions.popup().setAccessibleName("当前工程 Python 补全候选")
        self.suggestions.activated[C.QModelIndex].connect(self.accept)
        self.request=None

    def current(self,explicit=False):
        caret=self.code.textCursor()
        if self.code.isReadOnly() or caret.hasSelection() or self.code.composing:
            return None,""
        left=G.QTextCursor(caret)
        left.movePosition(G.QTextCursor.MoveOperation.Start,G.QTextCursor.MoveMode.KeepAnchor)
        before=left.selectedText().replace("\u2029","\n")
        right=G.QTextCursor(caret)
        right.movePosition(G.QTextCursor.MoveOperation.EndOfBlock,G.QTextCursor.MoveMode.KeepAnchor)
        after=right.selectedText()
        return context(before,after,explicit),after

    def show(self,explicit=False):
        ctx,_=self.current(explicit)
        rows=candidates(ctx,self.editor.host.session) if ctx else []
        popup=self.suggestions.popup()
        if not rows:
            popup.hide()
            self.request=None
            if explicit and hasattr(self.editor,"intelligence"):
                self.editor.intelligence.complete()
            elif explicit:
                self.editor.statusBar().showMessage("输入 arm.、robot.、case. 或 experiment. 查看接口。",4500)
            return
        self.request=ctx
        self.model.clear()
        for name,title,detail in rows:
            text=title+("    "+detail if ctx.kind not in ("method","robot_method") else "")
            item=G.QStandardItem(text)
            item.setData(name,C.Qt.ItemDataRole.UserRole)
            item.setToolTip(detail)
            self.model.appendRow(item)
        self.show_popup()

    def show_popup(self):
        popup=self.suggestions.popup()
        self.suggestions.setCompletionPrefix("")
        popup.setCurrentIndex(self.suggestions.completionModel().index(0,0))
        rect=self.code.cursorRect()
        rect.setWidth(min(max(180,popup.sizeHintForColumn(0)+32),max(200,self.code.width()-20)))
        self.suggestions.complete(rect)

    def accept(self,index):
        if not self.request and hasattr(self.editor,"intelligence"):
            return self.editor.intelligence.accept(index)
        name=index.data(C.Qt.ItemDataRole.UserRole)
        if not name or not self.request:
            return
        ctx,after=self.current(explicit=bool(self.request.prepend))
        if ctx!=self.request:
            return
        cur=self.code.textCursor()
        pos=cur.position()
        text,offset=ctx.replacement(name,after)
        lo=pos-_units(ctx.left)
        cur.beginEditBlock()
        cur.setPosition(lo)
        cur.setPosition(pos+_units(ctx.right),G.QTextCursor.MoveMode.KeepAnchor)
        cur.insertText(text)
        cur.setPosition(lo+_units(text[:offset]))
        cur.endEditBlock()
        self.code.setTextCursor(cur)
        self.request=None
        self.suggestions.popup().hide()
        if ctx.kind=="method":
            self.editor.statusBar().showMessage(f"arm.{name}{METHODS[name]}    "+HELP.get(name,""),8500)
        elif ctx.kind=="robot_method":
            self.editor.statusBar().showMessage(f"robot.{name}{ROBOT_METHODS[name]}    "+ROBOT_HELP[name],8500)
        elif ctx.kind in EXPERIMENT_API:
            self.editor.statusBar().showMessage(EXPERIMENT_API[ctx.kind][name][1],8500)

    def before_key(self,event):
        if event.key()==C.Qt.Key.Key_Space and event.modifiers()==C.Qt.KeyboardModifier.ControlModifier:
            self.show(True)
            event.accept()
            return True
        if self.suggestions.popup().isVisible() and event.key() in (
                C.Qt.Key.Key_Enter,C.Qt.Key.Key_Return,C.Qt.Key.Key_Tab,C.Qt.Key.Key_Backtab,C.Qt.Key.Key_Escape):
            event.ignore()
            return True
        return False

    def after_key(self,event):
        popup=self.suggestions.popup()
        if event.key() in (C.Qt.Key.Key_Left,C.Qt.Key.Key_Right,C.Qt.Key.Key_Home,C.Qt.Key.Key_End):
            popup.hide()
            return
        text=event.text()
        if popup.isVisible() or text in (".", "'", '"'):
            self.show()
        elif self.request:
            self.request=None
        if not self.request and hasattr(self.editor,"intelligence"):
            self.editor.intelligence.schedule_completion(event)


class ApiReference(W.QDialog):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor=editor
        self.setWindowTitle("工程 Python 接口")
        available=editor.screen().availableGeometry()
        self.resize(min(650, available.width()-30), min(505, available.height()-60))
        layout=W.QVBoxLayout(self)
        self.search=W.QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索方法、用途或单位，例如 关节、相机、rad")
        layout.addWidget(self.search)
        self.list=W.QListWidget()
        self.list.setUniformItemSizes(True)
        self.list.setAccessibleName("Python 接口")
        layout.addWidget(self.list,1)
        self.title=W.QLabel()
        self.title.setTextFormat(C.Qt.TextFormat.PlainText)
        self.title.setWordWrap(True)
        layout.addWidget(self.title)
        self.source=W.QPlainTextEdit()
        self.source.setReadOnly(True)
        self.source.setFont(G.QFontDatabase.systemFont(G.QFontDatabase.SystemFont.FixedFont))
        self.source.setMaximumHeight(116)
        self.source.setAccessibleName("当前工程的调用示例")
        layout.addWidget(self.source)
        row=W.QHBoxLayout()
        row.addStretch()
        self.insert=W.QPushButton("插入到当前行下方")
        self.insert.clicked.connect(self.insert_example)
        row.addWidget(self.insert)
        close=W.QPushButton("关闭")
        close.clicked.connect(self.reject)
        row.addWidget(close)
        layout.addLayout(row)
        self.list.currentItemChanged.connect(self.describe)
        self.search.textChanged.connect(self.filter)
        self.filter("")

    def filter(self,query):
        terms=query.lower().split()
        self.list.clear()
        for method,sig in METHODS.items():
            label=f"arm.{method}{sig}"
            if all(k in (label+" "+HELP.get(method,"")).lower() for k in terms):
                item=W.QListWidgetItem(label,self.list)
                item.setData(C.Qt.ItemDataRole.UserRole,method)
        for method,sig in ROBOT_METHODS.items():
            label=f"robot.{method}{sig}"
            if all(k in (label+" "+ROBOT_HELP[method]).lower() for k in terms):
                item=W.QListWidgetItem(label,self.list)
                item.setData(C.Qt.ItemDataRole.UserRole,"robot."+method)
        for group, entries in EXPERIMENT_API.items():
            for key,(sig,description) in entries.items():
                label = group+"."+key+sig
                if all(k in (label+" "+description).lower() for k in terms):
                    item = W.QListWidgetItem(label, self.list)
                    item.setData(C.Qt.ItemDataRole.UserRole, group+"."+key)
        if self.list.count():
            self.list.setCurrentRow(0)
        else:
            self.describe(None)

    def describe(self,item,*_):
        name=item.data(C.Qt.ItemDataRole.UserRole) if item else None
        if name and name.partition(".")[0] in EXPERIMENT_API:
            group, key = name.split(".",1)
            code = snippet(group,key)
            self.title.setText(EXPERIMENT_API[group][key][1]+" 批量实验使用独立的脚本快照。")
        elif name and name.startswith("robot."):
            key=name.split(".")[1]
            code=robot_example(key)
            self.title.setText(ROBOT_HELP[key]+" 普通 F5 只读，运动须从设备管理授权本次运行。")
        else:
            code=example(name,self.editor.host.session) if name else ""
            self.title.setText(HELP.get(name,"没有匹配的方法。"))
        self.source.setPlainText(code if code or not name else "当前工程没有此示例所需的设备或主动关节。")
        self.insert.setEnabled(bool(code) and not self.editor.code.isReadOnly())

    def insert_example(self):
        if self.editor.code.isReadOnly() or not self.insert.isEnabled():
            return
        field=self.editor.code
        cursor=field.textCursor()
        cursor.clearSelection()
        row=cursor.block().text()
        indent=row[:len(row)-len(row.lstrip())]
        text=("\n"+indent).join(self.source.toPlainText().splitlines())
        cursor.beginEditBlock()
        cursor.movePosition(G.QTextCursor.MoveOperation.EndOfBlock)
        if row.strip():
            cursor.insertBlock()
            cursor.insertText(indent)
        cursor.insertText(text)
        cursor.endEditBlock()
        field.setTextCursor(cursor)
        self.accept()
        field.setFocus()
