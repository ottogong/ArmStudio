"""Project-local Python editing and runner diagnostics."""
import keyword
from pathlib import Path
import re
from io import StringIO
import tokenize

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .interface_resources import text, theme
from .interface_theme import widget_theme
from .editor_layout import EditorLayout, InspectorLayout
from .editor_storage import read_optional, write_source
from .run_sources import decode, editor_bytes


class LineNumbers(W.QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.setObjectName("pythonLineNumbers")
        self.setCursor(C.Qt.CursorShape.PointingHandCursor)
        self.setToolTip("单击行号切换断点（F9），右击行号编辑条件")

    def mousePressEvent(self,event):
        if event.button() in (C.Qt.MouseButton.LeftButton, C.Qt.MouseButton.RightButton):
            y = int(event.position().y())
            block = self.editor.cursorForPosition(C.QPoint(0,y)).block()
            bounds = self.editor.blockBoundingGeometry(block).translated(self.editor.contentOffset())
            if bounds.top() <= y < bounds.bottom():
                signal = (self.editor.conditionRequested if event.button() == C.Qt.MouseButton.RightButton
                          else self.editor.breakpointRequested)
                signal.emit(block.blockNumber()+1)
                event.accept()
                return
        super().mousePressEvent(event)

    def paintEvent(self, event):
        editor = self.editor
        painter = G.QPainter(self)
        colors = widget_theme(self)
        painter.fillRect(event.rect(), G.QColor(colors["background"]))
        painter.setFont(editor.font())
        block = editor.firstVisibleBlock()
        current = editor.textCursor().blockNumber()
        marked = editor.mark_conditions()
        while block.isValid():
            top = round(editor.blockBoundingGeometry(block).translated(editor.contentOffset()).top())
            if top > event.rect().bottom():
                break
            height = round(editor.blockBoundingRect(block).height())
            if block.isVisible() and top + height >= event.rect().top():
                painter.setPen(G.QColor(colors["accent" if block.blockNumber() == current else "muted"]))
                painter.drawText(0, top, self.width()-7, height,
                                 C.Qt.AlignmentFlag.AlignRight | C.Qt.AlignmentFlag.AlignVCenter,
                                 str(block.blockNumber()+1))
                line = block.blockNumber()+1
                mid = top + height//2
                painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
                if line in marked:
                    painter.setPen(C.Qt.PenStyle.NoPen)
                    painter.setBrush(G.QColor(colors["error"]))
                    if marked[line]:
                        painter.drawPolygon(G.QPolygon([C.QPoint(8,mid-6), C.QPoint(14,mid),
                                                       C.QPoint(8,mid+6), C.QPoint(2,mid)]))
                    else:
                        painter.drawEllipse(C.QPoint(8,mid),4,4)
                if line == editor.paused_line:
                    painter.setPen(C.Qt.PenStyle.NoPen)
                    painter.setBrush(G.QColor(colors["warning"]))
                    painter.drawPolygon(G.QPolygon([C.QPoint(15,mid-5),C.QPoint(22,mid),C.QPoint(15,mid+5)]))
            block = block.next()


class PythonInput(W.QPlainTextEdit):
    breakpointRequested = C.Signal(int)
    conditionRequested = C.Signal(int)
    indent = "    "
    headers = {"if","elif","else","while","for","def","class","try","except","finally","with","match","case"}

    def __init__(self):
        super().__init__()
        self._marks = []
        self.paused_line = None
        self.gutter = LineNumbers(self)
        self.composing = False
        self.api_completion = None
        self.blockCountChanged.connect(self._fit_gutter)
        self.updateRequest.connect(self._update_gutter)
        self.cursorPositionChanged.connect(self.gutter.update)
        self._fit_gutter()

    def breakpoint_lines(self):
        return sorted(self.mark_conditions())

    def mark_conditions(self):
        return {c.blockNumber()+1: condition for c, condition in self._marks
                if not c.isNull() and self.can_mark(c.block())}

    def breakpoint_spec(self):
        marks = self.mark_conditions()
        return marks if any(marks.values()) else sorted(marks)

    def restore_breakpoints(self,lines):
        # Qt text cursors track edits and undo operations in UTF-16 document coordinates.
        self._marks = []
        for line in sorted(set(lines)):
            block = self.document().findBlockByNumber(line-1)
            if block.isValid() and self.can_mark(block):
                self._marks.append((G.QTextCursor(block), lines[line] if isinstance(lines, dict) else ""))
        self.gutter.update()

    @staticmethod
    def can_mark(block):
        text = block.text().lstrip()
        return bool(text) and not text.startswith("#")

    def _fit_gutter(self, *_):
        digits = max(2,len(str(self.blockCount())))
        width = self.fontMetrics().horizontalAdvance("9")*digits + 31
        self.setViewportMargins(width,0,0,0)
        rect = self.contentsRect()
        self.gutter.setGeometry(rect.left(),rect.top(),width,rect.height())

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self._fit_gutter()

    def _update_gutter(self,rect,dy):
        if dy:
            self.gutter.scroll(0,dy)
        else:
            self.gutter.update(0,rect.y(),self.gutter.width(),rect.height())

    def inputMethodEvent(self,event):
        self.composing = bool(event.preeditString())
        super().inputMethodEvent(event)

    @staticmethod
    def _line_prefix(cursor):
        copy = G.QTextCursor(cursor)
        copy.movePosition(G.QTextCursor.MoveOperation.StartOfBlock,G.QTextCursor.MoveMode.KeepAnchor)
        return copy.selectedText()

    def _ends_header(self,cursor,prefix):
        if ":" not in prefix:
            return False
        copy = G.QTextCursor(cursor)
        copy.movePosition(G.QTextCursor.MoveOperation.Start,G.QTextCursor.MoveMode.KeepAnchor)
        source = copy.selectedText().replace("\u2029","\n")
        last, statement = [], []
        try:
            for tok in tokenize.generate_tokens(StringIO(source).readline):
                if tok.type == tokenize.NEWLINE:
                    last,statement = statement,[]
                elif tok.type not in {tokenize.NL,tokenize.INDENT,tokenize.DEDENT,tokenize.COMMENT,tokenize.ENDMARKER}:
                    statement.append(tok)
        except (tokenize.TokenError,SyntaxError):
            return False
        if not last or last[-1].string != ":" or last[-1].end[0] != cursor.blockNumber()+1:
            return False
        first = last[0].string
        return first in self.headers or (first=="async" and len(last)>1 and last[1].string in {"def","for","with"})

    def _newline(self,cursor):
        cursor.beginEditBlock()
        cursor.removeSelectedText()
        prefix = self._line_prefix(cursor)
        leading = re.match(r"[ \t]*",prefix).group()
        if self._ends_header(cursor,prefix):
            leading += self.indent
        cursor.insertBlock()
        cursor.insertText(leading)
        cursor.endEditBlock()
        self.setTextCursor(cursor)

    def _indent_lines(self,cursor,outdent):
        document = self.document()
        low,high = cursor.selectionStart(),cursor.selectionEnd()
        block = document.findBlock(low)
        last = document.findBlock(max(low,high-1)).blockNumber()
        edits = []
        while block.isValid() and block.blockNumber() <= last:
            prefix = re.match(r" {1,4}|\t",block.text()) if outdent else None
            if not outdent or prefix:
                edits.append((block.position(),len(prefix.group()) if prefix else 0,"" if outdent else self.indent))
            block=block.next()
        if not edits:
            return
        anchor,caret = cursor.anchor(),cursor.position()
        def mapped(position):
            delta = 0
            for offset,removed,added in edits:
                if offset >= position:
                    break
                delta += len(added)-min(removed,position-offset)
            return position+delta
        change = G.QTextCursor(document)
        change.beginEditBlock()
        for offset,removed,added in reversed(edits):
            change.setPosition(offset)
            change.setPosition(offset+removed,G.QTextCursor.MoveMode.KeepAnchor)
            change.insertText(added)
        change.endEditBlock()
        cursor.setPosition(mapped(anchor))
        cursor.setPosition(mapped(caret),G.QTextCursor.MoveMode.KeepAnchor)
        self.setTextCursor(cursor)

    def keyPressEvent(self,event):
        K = C.Qt.Key
        M = C.Qt.KeyboardModifier
        key,mods = event.key(),event.modifiers()
        cursor = self.textCursor()
        if self.composing or self.isReadOnly():
            return super().keyPressEvent(event)
        if self.api_completion and self.api_completion.before_key(event):
            return
        if key in (K.Key_Enter,K.Key_Return) and mods in (M.NoModifier,M.KeypadModifier):
            self._newline(cursor)
        elif key in (K.Key_Tab,K.Key_Backtab) and mods in (M.NoModifier,M.ShiftModifier):
            outdent = key == K.Key_Backtab or mods == M.ShiftModifier
            if cursor.hasSelection() or outdent:
                self._indent_lines(cursor,outdent)
            else:
                column = len(self._line_prefix(cursor).expandtabs(4))
                cursor.insertText(" "*(4-column%4))
                self.setTextCursor(cursor)
        else:
            super().keyPressEvent(event)
            if self.api_completion:
                self.api_completion.after_key(event)
            return
        event.accept()


class PythonColors(G.QSyntaxHighlighter):
    pattern = re.compile(r"""#[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b[a-zA-Z_]\w*\b|\b\d+(?:\.\d+)?\b""")

    colors = theme()["editor"]

    def highlightBlock(self, line):
        for token in self.pattern.finditer(line):
            word = token.group()
            if word.startswith("#"):
                color = self.colors["comment"]
            elif word[0] in "\"'":
                color = self.colors["string"]
            elif word in keyword.kwlist:
                color = self.colors["keyword"]
            elif word[0].isdigit():
                color = self.colors["number"]
            else:
                continue
            self.setFormat(token.start(), len(word), G.QColor(color))


class ScriptEditor(W.QMainWindow):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.path = None
        self.on_disk = None
        self.register_on_save = True
        self.register_on_run = False
        self._saved_marks = host.__dict__.setdefault("_editor_breakpoints", {})
        self._last_pause = None
        self._last_debugging = False
        self._seen_failure = None
        self.resize(min(990, self.screen().availableGeometry().width() - 40), 650)
        group = self.addToolBar("脚本")
        group.setMovable(False)
        from .runtime_info import show_dialog
        runtime_menu=self.menuBar().addMenu("环境")
        runtime_action=runtime_menu.addAction("查看当前 Python 运行环境…",lambda:show_dialog(self))
        runtime_action.setObjectName("editor_runtime")
        self.actions = {}
        for name, label, shortcut, callback in [
            ("new", "新建", "Ctrl+N", self.new), ("open","打开…","Ctrl+O",self.choose),
            ("save","保存","Ctrl+S",self.save), ("run","保存并运行","F5",self.run),
            ("breakpoint","断点","F9",lambda:self.toggle_breakpoint(self.sources.stack.currentWidget().textCursor().blockNumber()+1)),
            ("next","单步","F10",lambda:self._resume("next")),
            ("into","步入","F11",lambda:self._resume("into")),
            ("out","步出","Shift+F11",lambda:self._resume("out")),
            ("reference","API 参考","F1",self.reference),
            ("stop","中止","Shift+F5",lambda: host._transport("stop")),
        ]:
            act = group.addAction(label)
            act.setObjectName("editor_" + name)
            act.setShortcut(shortcut)
            act.triggered.connect(host._guard(callback))
            self.actions[name] = act
        self.actions["runtime"] = runtime_action
        split = W.QSplitter(C.Qt.Orientation.Vertical)
        self.code = PythonInput()
        from .workbench_editor_api import ApiCompletion
        self.code.api_completion = ApiCompletion(self)
        self.code.breakpointRequested.connect(self.toggle_breakpoint)
        self.code.setObjectName("pythonSource")
        self.code.setLineWrapMode(W.QPlainTextEdit.LineWrapMode.NoWrap)
        font = G.QFontDatabase.systemFont(G.QFontDatabase.SystemFont.FixedFont)
        font.setPointSize(11)
        self.code.setStyleSheet("font-family: Consolas, 'Microsoft YaHei UI'; font-size: 15px; background: #ffffff;")
        self.code.setTabStopDistance(4*G.QFontMetricsF(font).horizontalAdvance(" "))
        self.coloring = PythonColors(self.code.document())
        self.code.document().modificationChanged.connect(self._title)
        self.code.cursorPositionChanged.connect(self._cursor)
        panes = W.QSplitter(C.Qt.Orientation.Horizontal)
        from .workbench_debug_sources import DebugSources
        self.sources=DebugSources(self)
        panes.addWidget(self.sources.stack)
        self.debug_panel = W.QWidget()
        self.debug_panel.setObjectName("debugPanel")
        self.debug_panel.setMinimumWidth(190)
        self.inspection = InspectorLayout(self.debug_panel)
        self.inspection.setContentsMargins(7,4,4,4)
        self.debug_location = W.QLabel()
        self.debug_location.setObjectName("debugLocation")
        self.debug_location.setWordWrap(True)
        self.inspection.addWidget(self.debug_location)
        self.inspection.addWidget(self.sources.frames)
        self.inspection.addWidget(W.QLabel("局部变量"))
        self.debug_vars = W.QPlainTextEdit()
        self.debug_vars.setObjectName("debugVariables")
        self.debug_vars.setReadOnly(True)
        self.debug_vars.setPlaceholderText("当前函数没有可显示的变量")
        self.inspection.addWidget(self.debug_vars,1)
        self.preview = None
        self.debug_scroll = W.QScrollArea()
        self.debug_scroll.setFrameShape(W.QFrame.Shape.NoFrame)
        self.debug_scroll.setMinimumWidth(206)
        self.debug_scroll.setWidgetResizable(True)
        self.debug_scroll.setWidget(self.debug_panel)
        panes.addWidget(self.debug_scroll)
        panes.setChildrenCollapsible(False)
        panes.setSizes([480,300])
        self.debug_scroll.hide()
        split.addWidget(panes)
        self.output = W.QPlainTextEdit()
        self.output.setObjectName("editorConsole")
        self.output.setReadOnly(True)
        self.output.setMaximumBlockCount(900)
        self.output.setPlaceholderText("脚本输出和错误位置")
        from .workbench_editor_errors import ErrorLocations
        self.errors=ErrorLocations(self)
        bottom=W.QWidget()
        lower=W.QVBoxLayout(bottom)
        lower.setContentsMargins(0,0,0,0)
        lower.setSpacing(0)
        lower.addWidget(self.errors)
        lower.addWidget(self.output,1)
        from .script_input_ui import ScriptInputBar
        self.script_input=ScriptInputBar(host)
        lower.addWidget(self.script_input)
        split.addWidget(bottom)
        split.setSizes([420,150])
        from .workbench_editor_search import SourceSearch
        self.search=SourceSearch(self,group)
        body=W.QWidget()
        layout=W.QVBoxLayout(body)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(0)
        from .editor_project_sources import EditorProjectSources
        self.project_sources=EditorProjectSources(self)
        from .editor_drafts import EditorDrafts
        self.drafts=EditorDrafts(self,group)
        self.layout_tools = EditorLayout(self, group, runtime_action, split, bottom)
        from .editor_tree import SourceTree
        from .editor_tabs import EditorTabs
        self.file_tree = SourceTree(self)
        self.tabs = EditorTabs(self)
        self.tree_toggle = W.QToolButton()
        self.tree_toggle.setObjectName("toggleSourceTree")
        self.tree_toggle.setText("文件树")
        self.tree_toggle.setToolTip("显示或隐藏工程文件树（Ctrl+B）")
        self.tree_toggle.setCheckable(True)
        self.tree_toggle.setChecked(True)
        self.tree_toggle.setShortcut("Ctrl+B")
        self.tree_toggle.toggled.connect(self.file_tree.setVisible)
        self.tree_toggle.clicked.connect(self._tree_chosen)
        self._auto_tree = True
        self.layout_tools.layout().insertWidget(0, self.tree_toggle)
        save_all = G.QAction("全部保存", self)
        save_all.setObjectName("editor_save_all")
        save_all.setShortcut("Ctrl+Alt+S")
        save_all.setShortcutContext(C.Qt.ShortcutContext.WidgetWithChildrenShortcut)
        save_all.triggered.connect(host._guard(self.tabs.save_all))
        self.actions["save_all"] = save_all
        self.addAction(save_all)
        self.layout_tools.menu.insertAction(self.actions["reference"], save_all)
        layout.addWidget(self.layout_tools)
        workspace = W.QSplitter(C.Qt.Orientation.Horizontal)
        workspace.setChildrenCollapsible(False)
        workspace.addWidget(self.file_tree)
        documents = W.QWidget()
        column = W.QVBoxLayout(documents)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.tabs)
        column.addWidget(self.search)
        column.addWidget(split, 1)
        workspace.addWidget(documents)
        workspace.setStretchFactor(1, 1)
        workspace.setSizes([200, 770])
        layout.addWidget(workspace, 1)
        self.setCentralWidget(body)
        self.location = W.QLabel()
        self.statusBar().addPermanentWidget(self.location)
        if self.project_sources.warning:
            self.statusBar().showMessage(self.project_sources.warning,9000)
        self._title()
        self._cursor()
        self.actions["next"].setEnabled(False)
        self.actions["into"].setEnabled(False)
        self.actions["out"].setEnabled(False)
        self.actions["breakpoint"].setToolTip("切换光标所在行的断点（F9）")
        self.actions["next"].setToolTip("执行当前行并停在下一行（F10）")
        from .debug_tools import DebugTools
        self.debug_tools = DebugTools(self)
        from .editor_intelligence import Intelligence
        self.intelligence = Intelligence(self)
        self.sources.stack.currentChanged.connect(self._source_changed)
        self.code.textChanged.connect(self._text_changed)

    def set_theme(self, name):
        tokens = theme(name)
        self.code.setStyleSheet("font-family: {editor_font}; font-size: {editor_size}px; background: {surface}; color: {foreground};".format(**tokens))
        highlighters = [p.colors for p in self.tabs.pages()]
        if getattr(self.sources, "helper", None) is not None:
            self.sources.helper.setStyleSheet(self.code.styleSheet())
            highlighters.append(self.sources.colors)
        for colors in highlighters:
            if colors.colors != tokens["editor"]:
                colors.colors = tokens["editor"]
                colors.rehighlight()

    def ui_text(self, key, **values):
        return text(key, self.host.property("uiLanguage"), **values)

    def _source_changed(self):
        self._cursor()
        readonly=self.sources.stack.currentWidget() is not self.code
        if not self._debugging():
            self.actions["save"].setEnabled(not readonly)
            self.actions["run"].setText(self.ui_text("editor.run_entry" if readonly else "editor.run"))
            self.project_sources.refresh()
        self._title()
        if self.search.isVisible():
            self.search.sync()

    def _text_changed(self):
        if self.errors.marked is self.code:
            self.errors.clear_mark()

    def breakpoints(self):
        return self.code.breakpoint_lines()

    def reference(self):
        from .workbench_editor_api import ApiReference
        window=ApiReference(self)
        window.exec()

    def set_breakpoints(self,lines):
        self.code.restore_breakpoints(lines)
        self._remember_marks()

    def project_breakpoints(self):
        root=self.host.project.root
        marks={path:lines.copy() for path,lines in self._saved_marks.items()
               if lines and path.is_relative_to(root) and path.is_file()}
        for page in self.tabs.pages():
            if page.path and page.document.isModified():
                marks[page.path] = dict(page.marks) if isinstance(page.marks, dict) else list(page.marks)
        if self.path:
            marks[self.path]=self.code.breakpoint_spec()
        return {path:lines for path,lines in marks.items() if lines}

    def _remember_marks(self):
        if self.path is not None and not self.code.document().isModified():
            self._saved_marks[self.path] = self.code.breakpoint_spec()

    def toggle_breakpoint(self,line,condition=None):
        view=self.sources.stack.currentWidget()
        if self.errors.failure and view is self.sources.helper and not self._debugging():
            self.statusBar().showMessage("先点“编辑文件”，即可在下次运行的工程源码上设置断点。",4000)
            return
        if view is self.sources.helper and self.sources.helper_path is None:
            return
        block = view.document().findBlockByNumber(line-1)
        if not block.isValid() or not view.can_mark(block):
            self.statusBar().showMessage("请在可执行的代码行设置断点；空行和纯注释不会触发暂停。",5000)
            return
        if self._debugging() and self._pause() is None:
            self.statusBar().showMessage("调试暂停时可以调整后续断点",5000)
            return
        marks=view.mark_conditions()
        if condition is None and line in marks:
            del marks[line]
        else:
            if condition:
                from .debug_expressions import validate
                condition = validate(condition)
            marks[line]=condition or ""
        if view is self.code:
            self.set_breakpoints(marks)
        else:
            view.restore_breakpoints(marks)
            self._saved_marks[self.sources.helper_path]=view.breakpoint_spec()
        self.debug_tools.refresh_condition()
        verb="设置" if line in marks else "移除"
        self.statusBar().showMessage(f"已{verb}第 {line} 行断点",2500)

    def _debugging(self):
        return bool(getattr(self.host.runner,"debugging",False))

    def _pause(self):
        return getattr(self.host.runner,"debug_pause",None)

    def _resume(self,mode):
        if self._pause() is not None:
            self.host.resume_debug(mode,breakpoints=self.project_breakpoints())
            self.sync_debug()

    def sync_debug(self):
        debugging, pause = self._debugging(),self._pause()
        if debugging == self._last_debugging and pause is self._last_pause:
            return
        self._last_debugging, self._last_pause = debugging,pause
        self.code.setReadOnly(debugging)
        self.tabs.setEnabled(not debugging)
        self.file_tree.setEnabled(not debugging)
        self.project_sources.setEnabled(not debugging)
        self.actions["project_sources"].setEnabled(not debugging)
        for key in ("new","open","save","save_all"):
            self.actions[key].setEnabled(not debugging)
        self.actions["run"].setText(self.ui_text("editor.resume" if pause is not None else "editor.run"))
        self.actions["run"].setEnabled(not debugging or pause is not None)
        self.actions["next"].setEnabled(pause is not None)
        self.actions["into"].setEnabled(pause is not None)
        self.actions["out"].setEnabled(bool(pause and len(pause.get("stack",()))>1))
        self.drafts.action.setEnabled(not debugging)
        self.actions["breakpoint"].setEnabled(not debugging or pause is not None)
        self.debug_tools.sync(debugging, pause)
        self.debug_scroll.setVisible(pause is not None)
        self.sources.update(pause)
        if not debugging and self.errors.located:
            self.errors.locate()
        self._source_changed()

    def _title(self):
        filename = self.path.relative_to(self.host.project.root).as_posix() if self.path else "未命名.py"
        marker = " *" if self.code.document().isModified() else ""
        title=f"{filename}{marker} · {self.ui_text('group.editor')}"
        if self.sources.stack.currentWidget() is not self.code and self.sources.helper_path:
            ref=self.sources.helper_path.relative_to(self.host.project.root).as_posix()
            title=f"{ref}（{self.ui_text('ui.readonly')}） · {title}"
        self.setWindowTitle(title)
        if hasattr(self,"tabs"):
            self.tabs.refresh()
            self.file_tree.sync()
        if hasattr(self,"project_sources"):
            self.project_sources.refresh()

    def _cursor(self):
        view=self.sources.stack.currentWidget()
        cursor = view.textCursor()
        label=self.ui_text("ui.readonly")+"  " if view.isReadOnly() else ""
        self.location.setText(label+self.ui_text("ui.loc", line=cursor.blockNumber()+1, column=cursor.positionInBlock()+1)+"    ")

    def has_changes(self):
        return any(p.document.isModified() for p in self.tabs.pages())

    def may_leave(self, *, all_files=False):
        dirty = [p for p in self.tabs.pages() if p.document.isModified()] if all_files else (
            [self.tabs.active] if self.code.document().isModified() else [])
        if not dirty:
            return True
        buttons = W.QMessageBox.StandardButton
        names = [self.tabs.tabToolTip(self.tabs.pages().index(p)) for p in dirty]
        choice = W.QMessageBox.question(self, "未保存的脚本", "保存以下脚本的更改？\n" + "\n".join(names),
                                        buttons.Save | buttons.Discard | buttons.Cancel, buttons.Save)
        if W.QApplication.activeModalWidget() is None:
            self.window().activateWindow()
        if choice == buttons.Save:
            return bool(self.host._guard(self.tabs.save_all if all_files else self.save)())
        if choice == buttons.Discard:
            if not all_files:
                self.drafts.clear()
            return True
        return False

    def new(self):
        if self._debugging():
            return
        self.tabs.blank()
        self.errors.dismiss()
        self.path = self.on_disk = None
        self.register_on_save=True
        self.register_on_run=False
        self.code.setPlainText('print(arm.joints())\n')
        self.code.restore_breakpoints([])
        self.code.setExtraSelections([])
        self.code.document().setModified(False)
        self._title()

    def choose(self):
        if self._debugging():
            return
        path, _ = W.QFileDialog.getOpenFileName(self, "打开 Python 脚本",
                                                str(self.host.project.root / "scripts"), "Python (*.py)")
        if path:
            self.open_path(path)

    def open_path(self, path, *, module=False):
        if self._debugging() and self.path is not None:
            self.statusBar().showMessage("结束调试后可切换脚本",3000)
            return
        source = Path(path).resolve(strict=True)
        if source.suffix.lower()!=".py":
            raise ValueError("请选择 .py 源文件。")
        index = self.tabs.find(source)
        if index >= 0:
            self.tabs.setCurrentIndex(index)
            self.errors.clear_mark()
            self.errors.located = False
            self.sources.stack.setCurrentWidget(self.code)
            self.code.setFocus()
            if self.code.document().isModified():
                return
        raw = source.read_bytes()
        if index >= 0 and raw == self.on_disk:
            return
        self.load_source(source,raw,decode(raw),module=module)

    def load_source(self, source, raw, content, *, module=False):
        root=self.host.project.root
        if not source.is_relative_to(root) or source.relative_to(root).as_posix() in self.host.project.data["scripts"]:
            source=self.host.add_script(source)
        index = self.tabs.find(source)
        if index < 0:
            self.tabs.blank()
        else:
            self.tabs.setCurrentIndex(index)
            if self.code.document().isModified():
                return
            self._remember_marks()
        self.register_on_save=False
        self.register_on_run=not module and source.relative_to(root).as_posix() not in self.host.project.data["scripts"]
        self.path=source
        self.errors.clear_mark()
        self.errors.located=False
        self.sources.stack.setCurrentWidget(self.code)
        self.on_disk = raw
        self.code.setPlainText(content)
        self.code.restore_breakpoints(self._saved_marks.get(self.path,()))
        self.code.setExtraSelections([])
        self.code.document().setModified(False)
        self._title()

    def save(self):
        if self._debugging():
            return False
        path = self.path
        root = self.host.project.root.resolve()
        if path is None:
            chosen, _ = W.QFileDialog.getSaveFileName(self, "保存到当前项目",
                str(root / "scripts" / self.drafts.default_name), "Python (*.py)",
                options=W.QFileDialog.Option.DontConfirmOverwrite)
            if not chosen:
                return False
            path = Path(chosen).resolve()
            if path.suffix == "":
                path = path.with_suffix(".py")
        if not path.is_relative_to(root) or path.suffix.lower() != ".py":
            raise ValueError("脚本须保存到当前项目目录，扩展名为 .py")
        if self.path is None and self.tabs.find(path) >= 0:
            raise ValueError("同名文件已在另一个标签中打开，请选择其他文件名。")
        disk=read_optional(path)
        text=self.code.toPlainText()
        prior=decode(self.on_disk) if self.on_disk is not None else None
        same=prior is not None and text==prior.replace("\r\n","\n").replace("\r","\n")
        raw=self.on_disk if same else editor_bytes(text,self.on_disk)
        if disk != self.on_disk:
            # A second editor can save this very text with another newline convention or BOM.
            if disk is not None:
                try:
                    if text == decode(disk).replace("\r\n","\n").replace("\r","\n"):
                        raw = disk
                except (SyntaxError, LookupError, UnicodeError):
                    pass
            if raw != disk:
                if disk is None:
                    message = f"{path.name} 已被移走或删除。要用当前草稿在原位置重建吗？"
                elif self.path is None:
                    message = f"{path.name} 已存在。要用这份新草稿覆盖它吗？"
                else:
                    message = f"{path.name} 已被其他程序修改。要用当前草稿覆盖磁盘版本吗？"
                buttons = W.QMessageBox.StandardButton
                if W.QMessageBox.question(self,"磁盘文件已更改",message,buttons.Yes|buttons.No,buttons.No)!=buttons.Yes:
                    self.statusBar().showMessage("已取消保存，编辑内容保留在当前窗口。",7000)
                    return False
        if raw!=disk:
            write_source(path,disk,raw)
            from .editor_project_sources import invalidate_timestamp_cache
            invalidate_timestamp_cache(path,root)
        created = self.path is None or disk is None
        self.path = self.host.add_script(path) if self.register_on_save else path
        self.register_on_save=False
        self.on_disk = raw
        self.code.document().setModified(False)
        self.drafts.clear()
        self._remember_marks()
        self._title()
        if created:
            self.file_tree.refresh()
        self.statusBar().showMessage(f"已保存 {self.path.relative_to(root).as_posix()}", 3000)
        return True

    def run(self, *, entry=None, device_control=False):
        if self._pause() is not None:
            self._resume("continue")
            return
        if self.host.runner.active:
            raise RuntimeError("请先中止或等待当前脚本完成")
        target=entry if entry is not None else self.project_sources.target()
        if not self.tabs.save_all(current=target is None or self.path is not None):
            return
        if target is None and self.register_on_run:
            self.host.add_script(self.path)
            self.register_on_run=False
        target=target or self.path
        self.code.setExtraSelections([])
        self.layout_tools.output.setChecked(True)
        marks=self.project_breakpoints()
        if device_control:
            self.host.run_script(target, breakpoints=marks, device_control=True)
            self.sync_debug()
            return
        if marks:
            self.host.run_script(target,breakpoints=marks)
            self.sync_debug()
        else:
            self.host.run_script(target)

    def observe_log(self, message):
        self.output.appendPlainText(message)
        failure=getattr(self.host.runner,"last_failure",None)
        if failure and message==failure["traceback"]:
            self.layout_tools.output.setChecked(True)
            self._seen_failure=failure
            self.errors.receive(failure)
        elif self.errors.failure and failure is None:
            self.errors.dismiss()

    def _tree_chosen(self):
        self._auto_tree = False

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self, "layout_tools"):
            self.layout_tools.update_layout()
        if getattr(self, "_auto_tree", False):
            self.tree_toggle.setChecked(self.width() >= 600)
        if hasattr(self, "tabs"):
            self.tabs.setAutoHide(self.height() < 430)

    def showEvent(self,event):
        super().showEvent(event)
        self.layout_tools.update_layout()
        self.script_input.sync()
        self.intelligence.modified()
        failure=getattr(self.host.runner,"last_failure",None)
        if failure and failure is not self._seen_failure:
            self.observe_log(failure["traceback"])

    def closeEvent(self, event):
        if self._debugging():
            buttons=W.QMessageBox.StandardButton
            choice=W.QMessageBox.question(self,"关闭 Python 编辑器","结束调试并关闭编辑器？",
                                          buttons.Yes|buttons.Cancel,buttons.Cancel)
            if choice!=buttons.Yes:
                event.ignore()
                return
            self.host._transport("stop")
            self.sync_debug()
        if self.may_leave(all_files=True):
            self.intelligence.shutdown()
            self.tabs.clear_recovery()
            self._remember_marks()
            # 独立窗口关闭后立即解绑，避免主窗口运行或打包时重新保存已经丢弃的内容。
            if self.isWindow():
                self.host.workspace.board.tools.discard("editor", self)
            event.accept()
        else:
            event.ignore()
