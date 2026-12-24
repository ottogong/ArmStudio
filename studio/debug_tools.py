"""Editor actions for conditional breakpoints and watches on the selected stack frame."""
from time import monotonic

from PySide6 import QtCore as C, QtWidgets as W

from .debug_expressions import MAX_LENGTH, MAX_WATCHES, ExpressionError, explain, validate, validate_watches


class ExpressionDialog(W.QDialog):
    def __init__(self, tools, title, initial, *, multiple):
        super().__init__(tools.editor)
        self.tools = tools
        self.multiple = multiple
        self.setObjectName("debugExpressionDialog")
        self.setWindowTitle(title)
        self.resize(460, 325 if multiple else 200)
        layout = W.QVBoxLayout(self)
        prompt = (tools.tr_text("每行一条，最多 12 条。删除相应行即可取消监视。暂停后在所选调用栈帧查看值。",
                                "One per line, up to 12. Delete a line to remove a watch. Values use the selected stack frame.")
                  if multiple else
                  tools.tr_text("执行此行之前检查条件。结果为真或求值出错时暂停。留空改为普通断点。",
                                "Checked before executing this line. Stops on a true value or an error. Leave blank for a regular breakpoint."))
        label = W.QLabel(prompt)
        label.setWordWrap(True)
        layout.addWidget(label)
        hint = W.QLabel(tools.tr_text("支持名称、下标、数字运算、比较和布尔逻辑。不能调用函数或读取属性。",
                                      "Names, indexing, arithmetic, comparisons and logic only. No calls or attributes."))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.field = W.QPlainTextEdit() if multiple else W.QLineEdit()
        self.field.setObjectName("debugExpressionInput")
        self.field.setAccessibleName(title)
        if multiple:
            self.field.setPlaceholderText('i\npoints[i][0]\nstate["angle"] - target')
            self.field.setPlainText("\n".join(initial))
        else:
            self.field.setPlaceholderText('i >= 5 and state["ready"]')
            self.field.setText(initial)
        layout.addWidget(self.field)
        self.error = W.QLabel()
        self.error.setObjectName("debugExpressionError")
        self.error.setWordWrap(True)
        self.error.setTextFormat(C.Qt.TextFormat.PlainText)
        layout.addWidget(self.error)
        buttons = W.QDialogButtonBox()
        apply = buttons.addButton(tools.tr_text("应用", "Apply"), W.QDialogButtonBox.ButtonRole.AcceptRole)
        apply.setDefault(True)
        buttons.addButton(tools.tr_text("取消", "Cancel"), W.QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def accept(self):
        prefix = ""
        try:
            if self.multiple:
                sources = []
                if self.field.document().characterCount() > MAX_WATCHES * (2 * MAX_LENGTH + 1) + 1:
                    raise ExpressionError("complexity")
                text = self.field.toPlainText()
                for n, line in enumerate(text.splitlines(), 1):
                    if line.strip():
                        prefix = self.tools.tr_text(f"第 {n} 行 · ", f"Line {n} · ")
                        sources.append(validate(line))
                        if len(sources) > MAX_WATCHES:
                            raise ExpressionError("count")
                self.value = validate_watches(sources)
            else:
                source = self.field.text()
                self.value = validate(source) if source.strip() else ""
        except ExpressionError as exc:
            self.error.setText(prefix + explain(exc.code, self.tools.language()))
            self.field.setFocus()
            return
        super().accept()


class DebugTools(C.QObject):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.by_project = editor.host.__dict__.setdefault("_editor_watches", {})
        self.menu = editor.menuBar().addMenu("调试")
        editor.layout_tools.menu.insertMenu(editor.actions["reference"], self.menu)
        self.condition = self.menu.addAction("条件断点…", self.edit_at_cursor)
        self.condition.setObjectName("editor_condition")
        self.watch = self.menu.addAction("变量监视…", self.edit_watches)
        self.watch.setObjectName("editor_watches")
        editor.code.conditionRequested.connect(self.edit_condition)
        self.notice = W.QLabel()
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(C.Qt.TextFormat.PlainText)
        self.notice.setTextInteractionFlags(C.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.notice.setObjectName("debugConditionNotice")
        self.notice.hide()
        self.button = W.QToolButton()
        self.button.setObjectName("debugEditWatches")
        self.button.clicked.connect(self.edit_watches)
        self.results = W.QPlainTextEdit()
        self.results.setObjectName("debugWatchResults")
        self.results.setReadOnly(True)
        self.results.setMinimumHeight(60)
        self.results.hide()
        editor.inspection.insertWidget(2, self.notice)
        editor.inspection.insertWidget(3, self.button)
        editor.inspection.insertWidget(4, self.results, 1)
        self.timer = C.QTimer(self)
        self.timer.setInterval(35)
        self.timer.timeout.connect(self.collect)
        self.pending = None
        self.localize()
        editor.installEventFilter(self)

    def language(self):
        return self.editor.host.property("uiLanguage") or "zh"

    def tr_text(self, zh, en):
        return en if self.language() == "en" else zh

    def eventFilter(self, obj, event):
        if event.type() == C.QEvent.Type.DynamicPropertyChange and bytes(event.propertyName()) == b"uiLanguage":
            self.localize()
        return False

    def localize(self):
        self.menu.setTitle(self.tr_text("调试", "Debug"))
        self.condition.setText(self.tr_text("编辑光标行断点条件…", "Edit breakpoint condition at cursor…"))
        self.watch.setText(self.tr_text("变量监视…", "Watch expressions…"))
        self.button.setText(self.tr_text("编辑监视…", "Edit watches…"))
        self.results.setAccessibleName(self.tr_text("所选帧的监视值", "Watches in selected frame"))
        for view in (self.editor.code, self.editor.sources.helper):
            if view is not None:
                view.gutter.setToolTip(self.tr_text("单击行号切换断点，右击编辑条件。菱形表示条件断点。",
                                                    "Click to toggle a breakpoint. Right-click to edit its condition. Diamonds mark conditional breakpoints."))
        self.refresh_condition()
        self.collect()

    @property
    def expressions(self):
        return self.by_project.get(self.editor.host.project.root, ())

    def set_watches(self, sources):
        self.by_project[self.editor.host.project.root] = validate_watches(sources)
        if self.editor._pause():
            self.show_frame(self.editor.sources.frames.currentIndex())

    def edit_watches(self):
        dialog = ExpressionDialog(self, self.watch.text(), self.expressions, multiple=True)
        if dialog.exec():
            self.set_watches(dialog.value)
        dialog.deleteLater()

    def edit_at_cursor(self):
        self.edit_condition(self.editor.sources.stack.currentWidget().textCursor().blockNumber() + 1)

    def edit_condition(self, line):
        e = self.editor
        view = e.sources.stack.currentWidget()
        block = view.document().findBlockByNumber(line - 1)
        if not self.condition.isEnabled() or not block.isValid() or not view.can_mark(block):
            e.statusBar().showMessage(self.tr_text("请在调试前或暂停时选择可执行行。",
                                                  "Choose an executable line before debugging or while paused."), 4000)
            return
        if view is e.sources.helper and (not e._pause() or not e.sources.helper_path):
            e.statusBar().showMessage(self.tr_text("请先打开可编辑的工程源文件。", "Open an editable project source first."), 4000)
            return
        title = self.tr_text(f"第 {line} 行断点条件", f"Breakpoint condition on line {line}")
        pause = e._pause()
        dialog = ExpressionDialog(self, title, view.mark_conditions().get(line, ""), multiple=False)
        if dialog.exec() and view is e.sources.stack.currentWidget() and pause is e._pause():
            e.toggle_breakpoint(line, dialog.value)
        dialog.deleteLater()

    def refresh_condition(self):
        e = self.editor
        index = e.sources.frames.currentIndex()
        pause = e._pause()
        frames = (pause.get("stack") or [pause]) if pause else []
        if not 0 <= index < len(frames):
            self.notice.hide()
            return
        view = e.sources.stack.currentWidget()
        current = view.mark_conditions().get(frames[index]["line"])
        messages = []
        if index == 0 and pause.get("condition_error"):
            messages.append(self.tr_text("暂停时条件出错 · ", "Condition failed at pause · ") +
                            explain(pause["condition_error"], self.language()))
        if current:
            messages.append(self.tr_text("条件 · ", "Condition · ") + current)
        self.notice.setText("\n".join(messages))
        self.notice.setVisible(bool(messages))

    def sync(self, debugging, pause):
        self.condition.setEnabled(not debugging or pause is not None)
        self.timer.stop()
        self.pending = None
        self.notice.hide()
        self.results.clear()
        self.results.hide()

    def show_frame(self, index):
        self.timer.stop()
        self.refresh_condition()
        e = self.editor
        sources = self.expressions
        self.results.setVisible(bool(sources))
        self.results.clear()
        self.pending = None
        if index < 0 or not e._pause():
            return
        if not sources:
            if e._pause().get("watch_request"):
                e.host.runner.watch_debug(index, ())
            return
        self.results.setPlainText(self.tr_text("正在读取…", "Reading…"))
        try:
            e.host.runner.watch_debug(index, sources)
        except (EOFError, OSError, ValueError, RuntimeError):
            self.results.setPlainText(explain("changed", self.language()))
            return
        self.pending = e._pause(), index, sources, monotonic()
        self.timer.start()

    def collect(self):
        if not self.pending:
            return
        pause, index, sources, started = self.pending
        if pause is not self.editor._pause() or (index, sources) != pause.get("watch_request"):
            self.timer.stop()
            self.pending = None
            return
        rows = pause.get("watch_results")
        if rows is not None:
            values = []
            for source, row in zip(sources, rows):
                if "error" in row:
                    values.append(source + "  —  " + explain(row["error"], self.language()))
                else:
                    values.append(source + " = " + row["value"])
            self.results.setPlainText("\n".join(values))
            self.timer.stop()
        elif monotonic() - started > 3:
            self.results.setPlainText(self.tr_text("读取超时，请重新选择栈帧。", "Timed out. Select the frame again."))
            self.timer.stop()
