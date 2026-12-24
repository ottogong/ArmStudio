"""Editor adapter for asynchronous, local Python analysis. No Qt objects reach the worker."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import html
import re
from uuid import uuid4

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .commands import EDITOR_DEFAULTS
from .pytools import refactor


def units(value):
    return len(value.encode("utf-16-le")) // 2


def point(cursor):
    left = G.QTextCursor(cursor)
    left.clearSelection()
    left.movePosition(G.QTextCursor.StartOfBlock, G.QTextCursor.KeepAnchor)
    return cursor.blockNumber() + 1, len(left.selectedText())


def position(document, line, column):
    block = document.findBlockByNumber(max(0, line - 1))
    if not block.isValid():
        return max(0, document.characterCount() - 1)
    return block.position() + units(block.text()[: max(0, column)])


class Backend:
    """All operations, including shutdown, are serialized on a single executor."""

    def __init__(self):
        self.service = self.root = self.interpreter = None

    def execute(self, action, root, documents, path, args):
        from .pytools.environment import interpreter_for
        from .pytools.language import LanguageService

        interpreter = interpreter_for(root)
        if self.root != root or self.service is None or self.interpreter != interpreter:
            self.close()
            self.root = root
            self.interpreter = interpreter
            self.service = LanguageService(root, interpreter)
        self.service.sync(documents)
        result = getattr(self.service, action)(path, *args)
        return result, self.service.status

    def close(self):
        if self.service:
            self.service.close()
            self.service = None


def _dialog(parent, title):
    box = W.QDialog(parent)
    box.setWindowTitle(title)
    box.setObjectName("pythonReview")
    layout = W.QVBoxLayout(box)
    box.resize(680, 405)
    return box, layout


class Intelligence(C.QObject):
    def __init__(self, editor):
        super().__init__(editor)
        self.e = editor
        self.code = editor.code
        self.jobs = {}
        self.rows = []
        self.last_undo = ()
        self.backend = None
        self.pool = None
        self.pending_completion = None
        self.scratch_prefix = f"__armstudio_scratch_{uuid4().hex}_"
        self.status = ""
        self.menu = editor.menuBar().addMenu("")
        self.menu.setObjectName("editorCodeMenu")
        editor.layout_tools.menu.addMenu(self.menu)
        self.live = self.menu.addAction("")
        self.live.setCheckable(True)
        self.live.setChecked(True)
        self.live.toggled.connect(self.modified)
        self.actions = {}
        for name in (
            "diagnostics",
            "definition",
            "references",
            "hover",
            "rename",
            "undo_symbol",
            "format",
            "python_tools",
        ):
            if name in ("rename", "python_tools"):
                self.menu.addSeparator()
            action = self.menu.addAction("")
            action.setObjectName("editor_" + name)
            action.setShortcutContext(C.Qt.WidgetWithChildrenShortcut)
            action.setShortcut(EDITOR_DEFAULTS[name])
            action.triggered.connect(lambda _=False, k=name: self.invoke(k))
            self.actions[name] = action
            editor.addAction(action)
        self.actions["undo_symbol"].setEnabled(False)
        self.status_button = W.QToolButton(objectName="pythonProblemCount")
        self.status_button.setAutoRaise(True)
        self.status_button.clicked.connect(lambda: self.invoke("diagnostics"))
        editor.statusBar().addPermanentWidget(self.status_button)
        self.monitor = C.QTimer(self, interval=50)
        self.monitor.timeout.connect(self.collect)
        self.check_timer = C.QTimer(self, interval=600, singleShot=True)
        self.check_timer.timeout.connect(lambda: self.submit("diagnostics", auto=True))
        self.complete_timer = C.QTimer(self, interval=260, singleShot=True)
        self.complete_timer.timeout.connect(lambda: self.complete(True))
        self.code.textChanged.connect(self.modified)
        editor.tabs.currentChanged.connect(self.modified)
        self.code.installEventFilter(self)
        self.popup = None
        self.render_labels()
        # The editor can be destroyed as a dock child without a close event.
        self._shutdown = lambda *_: self.stop_pool()
        editor.destroyed.connect(self._shutdown)

    def tr(self, key, **values):
        return self.e.ui_text("editor." + key, **values)

    def render_labels(self):
        self.menu.setTitle(self.tr("menu"))
        self.live.setText(self.tr("automatic"))
        for name, action in self.actions.items():
            action.setText(self.tr(name))
        self.status_button.setText(self.tr("issues", n=len(self.rows)) if self.rows else self.tr("idle"))
        self.status_button.setToolTip(self.status or self.tr("diagnostics"))

    def stop_pool(self):
        pool, backend = self.pool, self.backend
        if not pool:
            return
        self.backend = self.pool = None
        for future, *_ in self.jobs.values():
            future.cancel()
        self.jobs.clear()
        try:
            pool.submit(backend.close)
        except RuntimeError:
            # During interpreter finalization concurrent.futures stops accepting
            # work before Qt destroys the remaining dock children.
            pool.shutdown(wait=True, cancel_futures=True)
            backend.close()
        else:
            pool.shutdown(wait=False)

    def shutdown(self):
        self.check_timer.stop()
        self.complete_timer.stop()
        self.monitor.stop()
        if self.popup:
            self.popup.close()
        self.stop_pool()

    def environment_changed(self):
        self.shutdown()
        self.modified()

    def available(self):
        return not (
            self.code.isReadOnly()
            or self.code.composing
            or self.e._debugging()
            or self.e.sources.stack.currentWidget() is not self.code
        )

    def notify(self, message):
        self.e.statusBar().showMessage(str(message)[:500], 6500)

    def path(self, page):
        if page.path:
            return page.path
        return self.e.host.project.root / "scripts" / f"{self.scratch_prefix}{page.number}.py"

    def modified(self, *_):
        self.complete_timer.stop()
        self.check_timer.stop()
        for action, job in list(self.jobs.items()):
            if job[1]:
                self.jobs.pop(action)[0].cancel()
        if self.pending_completion:
            self.code.api_completion.suggestions.popup().hide()
        self.pending_completion = None
        self.rows = []
        self.clear_marks()
        self.status_button.setText(self.tr("idle"))
        if self.live.isChecked():
            self.check_timer.start()

    def clear_marks(self):
        self.code.setExtraSelections(
            [
                s
                for s in self.code.extraSelections()
                if not s.format.property(G.QTextFormat.UserProperty + 176)
            ]
        )

    def eventFilter(self, obj, event):
        if obj is self.code and event.type() == C.QEvent.ToolTip and self.rows:
            line = self.code.cursorForPosition(event.pos()).blockNumber() + 1
            tips = [row["code"] + "  " + row["message"] for row in self.rows if row["line"] == line]
            if tips:
                W.QToolTip.showText(
                    event.globalPos(), "<pre>" + html.escape("\n".join(tips[:5])) + "</pre>", obj
                )
                return True
        return False

    def invoke(self, action):
        try:
            if action == "python_tools":
                tools = self.e.host.show_tool("python_tools", floating=True)
                if self.e.path and self.e.path.is_file():
                    tools.select_script(self.e.path)
                return
            if not self.available():
                return self.notify(self.tr("blocked"))
            if action == "undo_symbol":
                return self.confirm(self.last_undo, [], undo=True)
            if action == "rename":
                cursor = self.code.textCursor()
                cursor.select(G.QTextCursor.WordUnderCursor)
                word = cursor.selectedText()
                if not refactor.valid_name(word):
                    return self.notify(self.tr("no_symbol"))
                if self.e.path is None:
                    return self.notify(self.tr("dirty"))
                self.check_documents(())
                new, ok = W.QInputDialog.getText(
                    self.e, self.tr("rename"), self.tr("rename_prompt", name=word), text=word
                )
                if ok and new != word:
                    self.submit(action, new_name=new, old_name=word)
                return
            self.submit(action)
        except Exception as exc:
            self.notify(exc)

    def complete(self, auto=False):
        if self.available() and not self.code.textCursor().hasSelection():
            self.submit("complete", auto=auto)

    def schedule_completion(self, event):
        if not self.live.isChecked() or not self.available() or not event.text():
            return
        text = self.code._line_prefix(self.code.textCursor())
        if event.text() == "." or re.search(r"[^\W\d]\w{2,}$", text):
            self.complete_timer.start()

    def submit(self, action, *, auto=False, new_name=None, old_name=None):
        if not self.available() or (auto and (not self.live.isChecked() or not self.code.isVisible())):
            return
        if action == "diagnostics":
            self.check_timer.stop()
        page = self.e.tabs.active
        path = self.path(page)
        line, col = point(self.code.textCursor())
        if page.document.characterCount() > 2 * 1024**2:
            return self.notify(self.tr("large"))
        if action == "rename":
            self.check_documents(())
        docs = {
            self.path(p): p.document.toPlainText()
            for p in self.e.tabs.pages()
            if p.document.characterCount() <= 2 * 1024**2 and (p.path or action != "rename")
        }
        if auto and not docs[path].strip():
            return
        args = () if action in ("diagnostics", "format") else (line, col)
        if action == "rename":
            args += (new_name,)
        if not self.pool:
            self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="studio-python")
            self.backend = Backend()
        if action in self.jobs:
            self.jobs.pop(action)[0].cancel()
        if not auto:
            self.notify(self.tr("waiting"))
        root = self.e.host.project.root
        task = self.pool.submit(self.backend.execute, action, root, docs, path, args)
        self.jobs[action] = (task, auto, page, path, (line, col), docs[path], old_name, new_name, root)
        self.monitor.start()

    def collect(self):
        for action, job in list(self.jobs.items()):
            future, auto, page, path, pt, original, old_name, new_name, root = job
            if not future.done() or self.jobs.get(action) is not job:
                continue
            self.jobs.pop(action)
            if (
                root != self.e.host.project.root
                or page is not self.e.tabs.active
                or self.path(page) != path
                or not self.available()
                or page.document.toPlainText() != original
            ):
                if not auto:
                    self.notify(self.tr("stale"))
                continue
            try:
                result, self.status = future.result()
                self.status_button.setToolTip(self.status)
                if not auto:
                    self.e.statusBar().clearMessage()
                if action == "diagnostics":
                    self.display_diagnostics(result)
                    if result and not auto:
                        self.locations(action, [dict(row, path=path) for row in result])
                elif action == "complete":
                    if point(self.code.textCursor()) == pt and self.code.hasFocus():
                        self.offer(result, auto)
                elif action == "format":
                    self.replace(result)
                elif action == "rename":
                    changes, collisions = refactor.prepare(
                        self.e.host.project.root, result, old_name, new_name
                    )
                    self.confirm(changes, collisions)
                elif action == "hover":
                    if result:
                        self.documentation(result)
                    else:
                        self.notify(self.tr("none"))
                elif not result:
                    self.notify(self.tr("none"))
                elif action == "definition" and len(result) == 1:
                    self.jump(result[0])
                else:
                    self.locations(action, result)
            except Exception as exc:
                if action == "diagnostics":
                    self.status_button.setText(self.tr("error"))
                    self.status_button.setToolTip(str(exc)[:500])
                if not auto:
                    self.notify(exc)
        if not self.jobs:
            self.monitor.stop()

    def display_diagnostics(self, rows):
        self.clear_marks()
        self.rows = rows
        self.status_button.setText(self.tr("issues", n=len(rows)) if rows else self.tr("ok"))
        document = self.code.document()
        overlays = self.code.extraSelections()
        for row in rows[:200]:
            mark = W.QTextEdit.ExtraSelection()
            mark.cursor = G.QTextCursor(document)
            mark.cursor.setPosition(position(document, row["line"], row["column"]))
            mark.cursor.movePosition(G.QTextCursor.EndOfWord, G.QTextCursor.KeepAnchor)
            if not mark.cursor.hasSelection():
                mark.cursor.movePosition(G.QTextCursor.PreviousCharacter, G.QTextCursor.KeepAnchor)
            mark.format.setUnderlineColor(G.QColor("#e85a51"))
            mark.format.setUnderlineStyle(G.QTextCharFormat.WaveUnderline)
            mark.format.setProperty(G.QTextFormat.UserProperty + 176, True)
            overlays.append(mark)
        self.code.setExtraSelections(overlays)

    def show_panel(self, box, layout):
        if self.popup is not None:
            self.popup.close()
        button = W.QPushButton(self.tr("closed"))
        button.clicked.connect(box.close)
        layout.addWidget(button, 0, C.Qt.AlignRight)
        self.popup = box
        box.finished.connect(self.close_panel)
        box.setAttribute(C.Qt.WA_DeleteOnClose)
        box.show()

    def close_panel(self, *_):
        self.popup = None

    def documentation(self, result):
        box, layout = _dialog(self.e, self.tr("hover"))
        view = W.QPlainTextEdit()
        view.setFont(self.code.font())
        view.setPlainText(result)
        view.setReadOnly(True)
        layout.addWidget(view, 1)
        self.show_panel(box, layout)

    def locations(self, action, rows):
        box, layout = _dialog(self.e, self.tr(action))
        items = W.QListWidget()
        root = self.e.host.project.root
        for row in rows:
            ref = Path(row["path"]).relative_to(root).as_posix()
            if self.scratch_prefix in ref:
                ref = self.tr("scratch")
            label = f"{ref}  ·  {row['line']}:{row['column'] + 1}"
            if "message" in row:
                label += f"    {row['code']}  {row['message']}"
            item = W.QListWidgetItem(label, items)
            item.setToolTip(html.escape(label))
        items.setCurrentRow(0)

        def go(item):
            box.accept()
            self.jump(rows[items.row(item)])

        items.itemActivated.connect(go)
        items.itemClicked.connect(go)
        layout.addWidget(items, 1)
        self.show_panel(box, layout)
        items.setFocus()

    def jump(self, row):
        if not self.available():
            return self.notify(self.tr("blocked"))
        try:
            e = self.e
            path = Path(row["path"])
            for i, page in enumerate(e.tabs.pages()):
                if self.path(page) == path:
                    e.tabs.setCurrentIndex(i)
                    break
            else:
                source = path.resolve(strict=True)
                if source != path or not source.is_relative_to(e.host.project.root):
                    raise ValueError(self.tr("stale"))
                e.open_path(source, module=True)
            if self.path(e.tabs.active) != path:
                return self.notify(self.tr("stale"))
            cursor = self.code.textCursor()
            cursor.setPosition(position(cursor.document(), row["line"], row["column"]))
            self.code.setTextCursor(cursor)
            self.code.centerCursor()
            self.code.setFocus()
        except (OSError, ValueError) as exc:
            self.notify(exc)

    def offer(self, rows, auto):
        aid = self.code.api_completion
        if aid.request or not rows:
            if not rows and not auto:
                self.notify(self.tr("none"))
            return
        cursor = self.code.textCursor()
        line, col = point(cursor)
        text = cursor.block().text()
        prefix = re.search(r"\w*$", text[:col])[0]
        suffix = re.match(r"\w*", text[col:])[0]
        if auto and not prefix and not text[:col].endswith("."):
            return
        pos = cursor.position()
        doc = cursor.document()
        self.pending_completion = (doc, doc.revision(), pos, pos - units(prefix), pos + units(suffix))
        aid.model.clear()
        for row in rows[:120]:
            detail = row.get("detail", "")
            item = G.QStandardItem((row["name"] + "    " + detail)[:160])
            item.setData(row["name"], C.Qt.UserRole)
            item.setToolTip(html.escape(detail))
            aid.model.appendRow(item)
        aid.show_popup()

    def accept(self, index):
        if not self.pending_completion or not self.available():
            return
        doc, revision, pos, lo, hi = self.pending_completion
        self.pending_completion = None
        cursor = self.code.textCursor()
        name = index.data(C.Qt.UserRole)
        if (
            not name
            or doc is not cursor.document()
            or doc.revision() != revision
            or pos != cursor.position()
            or cursor.hasSelection()
        ):
            return
        cursor.setPosition(lo)
        cursor.setPosition(hi, G.QTextCursor.KeepAnchor)
        cursor.insertText(name)
        self.code.setTextCursor(cursor)
        self.code.api_completion.suggestions.popup().hide()

    def replace(self, result):
        before = self.code.toPlainText()
        after = refactor.normalized(result)
        if before != after:
            caret = self.code.textCursor()
            cursor = G.QTextCursor(caret)
            end, qt_end = len(before), units(before)
            edits = list(refactor.format_edits(before, after))
            cursor.beginEditBlock()
            try:
                for lo, hi, replacement in edits:
                    qt_hi = qt_end - units(before[hi:end])
                    qt_lo = qt_hi - units(before[lo:hi])
                    cursor.setPosition(qt_lo)
                    cursor.setPosition(qt_hi, G.QTextCursor.KeepAnchor)
                    cursor.insertText(replacement)
                    end, qt_end = lo, qt_lo
            finally:
                cursor.endEditBlock()
            self.code.setTextCursor(caret)
            self.e._remember_marks()
        self.notify(self.tr("formatted") if before != after else self.tr("ok"))

    def check_documents(self, changes):
        if not self.available() or self.e.host.runner.active:
            raise ValueError(self.tr("run_busy"))
        paths = {c.path: c.before for c in changes}
        for page in self.e.tabs.pages():
            if not page.path:
                continue
            # An unsaved buffer can remove a reference and hide it from the
            # proposed change set. Check all named tabs, including omitted files.
            disk = self.e.on_disk if page is self.e.tabs.active else page.on_disk
            if (
                page.document.isModified()
                or disk is None
                or not page.path.is_file()
                or page.path.read_bytes() != disk
                or paths.get(page.path, disk) != disk
            ):
                raise ValueError(f"{page.path.name} · " + self.tr("dirty"))

    def confirm(self, changes, collisions, undo=False):
        from .run_sources import decode

        if not changes:
            return self.notify(self.tr("no_undo"))
        self.check_documents(changes)
        e = self.e
        root = e.host.project.root
        box, layout = _dialog(e, self.tr("undo_symbol" if undo else "preview"))
        summary = self.tr("files", n=len(changes))
        if collisions:
            summary += "\n" + self.tr("collision", names=", ".join(collisions))
        label = W.QLabel(summary)
        label.setWordWrap(True)
        label.setTextFormat(C.Qt.PlainText)
        layout.addWidget(label)
        preview = W.QPlainTextEdit()
        preview.setFont(self.code.font())
        preview.setReadOnly(True)
        preview.setPlainText("\n\n".join(c.diff(root) for c in changes))
        preview.setLineWrapMode(W.QPlainTextEdit.NoWrap)
        shades = {"+": "#209e68", "-": "#e24a58", "@": "#4285d4"}
        overlays = []
        block = preview.document().begin()
        while block.isValid():
            marker = block.text()[:1]
            if marker in shades:
                highlight = W.QTextEdit.ExtraSelection()
                highlight.cursor = G.QTextCursor(block)
                shade = G.QColor(shades[marker])
                shade.setAlpha(40)
                highlight.format.setBackground(shade)
                highlight.format.setProperty(G.QTextFormat.FullWidthSelection, True)
                overlays.append(highlight)
            block = block.next()
        preview.setExtraSelections(overlays)
        layout.addWidget(preview, 1)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Ok | W.QDialogButtonBox.Cancel)
        buttons.button(W.QDialogButtonBox.Ok).setText(self.tr("apply"))
        buttons.button(W.QDialogButtonBox.Cancel).setText(e.ui_text("ui.cancel"))
        buttons.button(W.QDialogButtonBox.Cancel).setDefault(True)
        buttons.accepted.connect(box.accept)
        buttons.rejected.connect(box.reject)
        layout.addWidget(buttons)
        try:
            accepted = box.exec()
        finally:
            box.deleteLater()
        if not accepted or root != e.host.project.root:
            return
        self.check_documents(changes)
        inverse = refactor.apply(root, changes)
        self.last_undo = () if undo else inverse
        self.actions["undo_symbol"].setEnabled(bool(self.last_undo))
        # One undo group spans all changed files. Discard per-file undo histories to
        # avoid undoing only one part of a rename and leaving broken imports.
        for change in changes:
            index = e.tabs.find(change.path)
            if index < 0:
                continue
            page = e.tabs.tabData(index)
            active = page is e.tabs.active
            cursor = self.code.textCursor() if active else page.cursor
            pt = point(cursor) if cursor else (1, 0)
            if active:
                page.marks = self.code.breakpoint_spec()
                e.on_disk = change.after
            page.on_disk = change.after
            page.document.setPlainText(refactor.normalized(decode(change.after)))
            page.document.setModified(False)
            page.cursor = G.QTextCursor(page.document)
            page.cursor.setPosition(position(page.document, *pt))
            if active:
                self.code.setTextCursor(page.cursor)
                e.set_breakpoints(page.marks)
        e.tabs.refresh()
        e._title()
        self.modified()
        self.notify(self.tr("changed", n=len(changes)))
