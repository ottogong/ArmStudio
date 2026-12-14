"""一个 PythonInput，多个有独立撤销栈、光标和恢复记录的工程文档。"""
from dataclasses import dataclass
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .editor_drafts import DraftStore


@dataclass(eq=False)
class Page:
    document: G.QTextDocument
    colors: G.QSyntaxHighlighter
    store: DraftStore
    number: int
    path: Path | None = None
    on_disk: bytes | None = None
    register_on_save: bool = True
    register_on_run: bool = False
    suggested: str = "experiment.py"
    cursor: G.QTextCursor | None = None
    scroll: tuple = (0, 0)
    marks: tuple = ()


class EditorTabs(W.QTabBar):
    def __init__(self, editor):
        super().__init__()
        self.editor = editor
        self.setObjectName("editorTabs")
        self.setAccessibleName("已打开的 Python 文件")
        self.setTabsClosable(True)
        self.setUsesScrollButtons(True)
        self.setExpanding(False)
        self.setMovable(True)
        self.setDocumentMode(True)
        self.setElideMode(C.Qt.TextElideMode.ElideMiddle)
        self.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Fixed)
        self.setStyleSheet("""
            QTabBar::tab { background: #eaf0f6; color: #40556a; padding: 5px 8px;
                           border-top: 2px solid transparent; margin-right: 1px; }
            QTabBar::tab:hover { background: #deebf7; }
            QTabBar::tab:selected { background: white; color: #123a5d; border-top-color: #2678bc; }
        """)
        # QPlainTextEdit 会在换页时删除由内部控件拥有的文档。
        doc = editor.code.document()
        doc.setParent(self)
        self.serial = 1
        self.active = Page(doc, editor.coloring, editor.drafts.store, self.serial)
        self.setTabData(self.addTab("未命名.py"), self.active)
        self.currentChanged.connect(self._switch)
        self.tabCloseRequested.connect(self.close_page)
        self.tabBarDoubleClicked.connect(lambda i: editor.new() if i < 0 else None)
        for key, fn in (("Ctrl+W", lambda: self.close_page(self.currentIndex())),
                        ("Ctrl+Tab", lambda: self.cycle(1)), ("Ctrl+Shift+Tab", lambda: self.cycle(-1))):
            shortcut = G.QShortcut(G.QKeySequence(key), editor)
            shortcut.setContext(C.Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(fn)

    def pages(self):
        return [self.tabData(i) for i in range(self.count())]

    def find(self, path):
        return next((i for i, page in enumerate(self.pages()) if page.path == path), -1)

    def cycle(self, delta):
        if self.isEnabled():
            self.setCurrentIndex((self.currentIndex() + delta) % self.count())

    def refresh(self):
        e = self.editor
        self.active.path = e.path
        pages = self.pages()
        names = [p.path.name if p.path else None for p in pages]
        for i, page in enumerate(pages):
            if page.path:
                ref = page.path.relative_to(e.host.project.root).as_posix()
                title = page.path.name if names.count(page.path.name) == 1 else ref
            else:
                ref = title = f"未命名 {page.number}.py"
            self.setTabText(i, title.replace("&", "&&") + (" *" if page.document.isModified() else ""))
            self.setTabToolTip(i, ref)

    def _stash(self):
        e, page = self.editor, self.active
        e.drafts.timer.stop()
        if page.document.isModified() or e.drafts.store.lock:
            e.drafts.flush()
        e._remember_marks()
        page.path, page.on_disk = e.path, e.on_disk
        page.register_on_save, page.register_on_run = e.register_on_save, e.register_on_run
        page.suggested = e.drafts.default_name
        page.cursor = e.code.textCursor()
        page.scroll = e.code.horizontalScrollBar().value(), e.code.verticalScrollBar().value()
        page.marks = tuple(e.breakpoints())

    def _switch(self, index):
        e = self.editor
        if index < 0 or self.tabData(index) is self.active:
            return
        if e._debugging():
            with C.QSignalBlocker(self):
                self.setCurrentIndex(self.pages().index(self.active))
            return
        G.QGuiApplication.inputMethod().commit()
        self._stash()
        code = e.code
        code.api_completion.suggestions.popup().hide()
        code.api_completion.request = None
        e.errors.clear_mark()
        e.errors.located = False
        e.sources.stack.setCurrentWidget(code)
        code.setExtraSelections([])
        self.active = page = self.tabData(index)
        e.path, e.on_disk = page.path, page.on_disk
        e.register_on_save, e.register_on_run = page.register_on_save, page.register_on_run
        e.drafts.store, e.drafts.default_name = page.store, page.suggested
        e.coloring = page.colors
        with C.QSignalBlocker(code):
            code.setDocument(page.document)
            marks = page.marks
            if page.path and not page.document.isModified():
                marks = e._saved_marks.get(page.path, marks)
            code.restore_breakpoints(marks)
            if page.cursor is not None:
                code.setTextCursor(page.cursor)
            code._fit_gutter()
            code.horizontalScrollBar().setValue(page.scroll[0])
            code.verticalScrollBar().setValue(page.scroll[1])
        e._source_changed()
        code.setFocus()

    def blank(self):
        """首个或最后一个未改动的空白页可以直接复用。"""
        e = self.editor
        if e.path is None and not self.active.document.isModified():
            return
        self.serial += 1
        doc = G.QTextDocument(self)
        doc.setDefaultFont(e.code.font())
        doc.setDocumentLayout(W.QPlainTextDocumentLayout(doc))
        page = Page(doc, type(e.coloring)(doc),
                    DraftStore(e.host.project.root, getattr(e.host, "draft_directory", None)), self.serial)
        doc.modificationChanged.connect(e._title)
        i = self.addTab("")
        self.setTabData(i, page)
        self.setCurrentIndex(i)

    def save_all(self, *, current=False):
        """复用单文件的并发写入检查。取消时留在需要用户处理的文件。"""
        e = self.editor
        if e._debugging():
            return False
        original = self.active
        for i, page in enumerate(self.pages()):
            if page.document.isModified() or (current and page is original):
                self.setCurrentIndex(i)
                if not e.save():
                    return False
        self.setCurrentIndex(self.pages().index(original))
        return True

    def close_page(self, index):
        e = self.editor
        if e._debugging() or not 0 <= index < self.count():
            return
        original = self.active
        page = self.tabData(index)
        if page.document.isModified():
            self.setCurrentIndex(index)
            if not e.may_leave():
                return
            page.document.setModified(False)
        if self.count() == 1:
            e.drafts.clear()
            e.new()
            if self.count() == 1:
                return
        if self.active is page:
            dest = self.pages().index(original) if original is not page else (index - 1 if index else 1)
            self.setCurrentIndex(dest)
        self.removeTab(index)
        page.document.deleteLater()
        self.refresh()

    def clear_recovery(self):
        self.editor.drafts.timer.stop()
        for page in self.pages():
            try:
                page.store.clear()
            except OSError as exc:
                self.editor.statusBar().showMessage("草稿清理失败 · " + str(exc), 8000)
