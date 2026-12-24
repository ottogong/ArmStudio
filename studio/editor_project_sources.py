"""按工程选择 F5 的运行入口，以及打开项目内的 Python 源文件。"""
from hashlib import sha256
from importlib.util import MAGIC_NUMBER, cache_from_source
import json
import os
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .project import atomic_write
from .recent_projects import settings_directory


def relative_source(root, name):
    ref=Path(name)
    if ref.drive or ref.is_absolute() or ".." in ref.parts or ref.suffix.lower()!=".py":
        raise ValueError("请选择当前工程内的 .py 文件。")
    path=(root/ref).resolve()
    if not path.is_relative_to(root):
        raise ValueError("源码路径位于当前工程之外。")
    return path


def invalidate_timestamp_cache(path,root):
    """Only a timestamp pyc matching the newly written file can hide this edit."""
    cache=Path(cache_from_source(str(path)))
    try:
        with cache.open("rb") as stream:
            header=stream.read(16)
    except OSError:
        return
    info=path.stat()
    if (len(header)!=16 or header[:8]!=MAGIC_NUMBER+b"\0"*4 or
            int.from_bytes(header[8:12],"little")!=int(info.st_mtime) % (1<<32) or
            int.from_bytes(header[12:],"little")!=info.st_size % (1<<32)):
        return
    if (cache.resolve().is_relative_to(root) and not cache.is_symlink()
            and not cache.parent.is_symlink() and not cache.parent.is_junction()):
        try:
            cache.unlink(missing_ok=True)
            return
        except PermissionError:
            pass
    # Leave an external or read-only cache alone. A different whole second is sufficient.
    os.utime(path,ns=(info.st_atime_ns,info.st_mtime_ns+1_000_000_000))


def sources(root, registered):
    paths=set(registered)
    for parent,dirs,files in os.walk(root):
        base=Path(parent)
        dirs[:]=[d for d in dirs if not d.startswith(".") and d!="__pycache__"
                 and not (base==root and d in {"runs","experiments","recordings"})
                 and not (base/d).is_symlink() and not (base/d).is_junction()]
        for name in files:
            if name.lower().endswith(".py"):
                path=base/name
                if path.resolve().is_relative_to(root):
                    paths.add(path.relative_to(root).as_posix())
    return sorted(paths,key=lambda s:(s not in registered,s.casefold()))


class SourcePicker(W.QDialog):
    def __init__(self, controls):
        super().__init__(controls.editor)
        self.controls=controls
        e=controls.editor
        self.setWindowTitle(e.ui_text("ui.file_source"))
        self.setObjectName("projectSourcePicker")
        self.resize(min(550,e.screen().availableGeometry().width()-30),360)
        outer=W.QVBoxLayout(self)
        self.query=W.QLineEdit()
        self.query.setObjectName("sourcePathSearch")
        self.query.setPlaceholderText(e.ui_text("ui.file_search"))
        outer.addWidget(self.query)
        self.list=W.QListWidget()
        self.list.setObjectName("sourcePaths")
        self.list.setHorizontalScrollMode(W.QAbstractItemView.ScrollMode.ScrollPerPixel)
        outer.addWidget(self.list,1)
        row=W.QHBoxLayout()
        self.create=W.QPushButton(e.ui_text("ui.module"))
        self.create.setObjectName("newPythonModule")
        self.create.setAutoDefault(False)
        self.create.clicked.connect(self.new_module)
        row.addWidget(self.create)
        row.addStretch()
        self.open=W.QPushButton(e.ui_text("ui.open_file"))
        self.open.setDefault(True)
        self.open.clicked.connect(self.accept_current)
        row.addWidget(self.open)
        outer.addLayout(row)
        self.registered=set(e.host.project.data["scripts"])
        self.paths=sources(e.host.project.root,self.registered)
        self.selected=None
        self.list.itemActivated.connect(self.accept_current)
        self.query.textChanged.connect(self.filter)
        self.query.returnPressed.connect(self.accept_current)
        self.query.installEventFilter(self)
        self.filter("")
        self.query.setFocus()

    def eventFilter(self,obj,event):
        if obj is self.query and event.type()==C.QEvent.Type.KeyPress:
            if event.key() in (C.Qt.Key.Key_Up,C.Qt.Key.Key_Down):
                self.list.setCurrentRow(max(0,min(self.list.count()-1,self.list.currentRow()+
                                             (1 if event.key()==C.Qt.Key.Key_Down else -1))))
                return True
        return super().eventFilter(obj,event)

    def filter(self,text):
        self.list.clear()
        for rel in self.paths:
            if text.casefold().replace("\\","/") not in rel.casefold():
                continue
            label=rel+("    ·    已登记" if rel in self.registered else "")
            item=W.QListWidgetItem(label,self.list)
            item.setData(C.Qt.ItemDataRole.UserRole,rel)
            item.setToolTip(rel)
        self.open.setEnabled(self.list.count()>0)
        if self.list.count():
            self.list.setCurrentRow(0)

    def accept_current(self,*_):
        item=self.list.currentItem()
        if item:
            self.selected=item.data(C.Qt.ItemDataRole.UserRole)
            self.accept()

    def new_module(self):
        path,_=W.QFileDialog.getSaveFileName(self,"新建工程内的辅助模块",
                   str(self.controls.root/"scripts/helper.py"),"Python (*.py)")
        if not path:
            return
        try:
            path=Path(path)
            if not path.suffix:
                path=path.with_suffix(".py")
            path=path.resolve()
            if not path.is_relative_to(self.controls.root) or path.suffix.lower()!=".py":
                raise ValueError("请选择工程内的新 .py 文件。")
            if path.exists():
                raise ValueError("这个文件已存在，可在源码列表中打开。")
            with path.open("xb"):
                pass
            self.controls.editor.load_source(path,b"","",module=True)
            self.controls.editor.file_tree.refresh()
            self.accept()
        except (ValueError,OSError) as exc:
            W.QMessageBox.warning(self,"无法新建辅助模块",str(exc))


class EditorProjectSources(W.QWidget):
    def __init__(self,editor):
        super().__init__()
        self.editor=editor
        self.root=editor.host.project.root
        digest=sha256(os.path.normcase(str(self.root)).encode("utf8")).hexdigest()
        self.preference=settings_directory()/"editor-entry"/(digest+".json")
        self.fixed=None
        self.warning=""
        try:
            value=json.loads(self.preference.read_text("utf8"))
            relative_source(self.root,value)
            self.fixed=value
        except FileNotFoundError:
            pass
        except (ValueError,TypeError,OSError):
            self.warning="运行入口设置无法读取，F5 将运行当前文件。"
        row=W.QHBoxLayout(self)
        row.setContentsMargins(5,3,5,3)
        action=G.QAction("工程源码…",editor)
        action.setObjectName("editor_project_sources")
        action.setShortcut("Ctrl+P")
        action.setShortcutContext(C.Qt.ShortcutContext.WidgetWithChildrenShortcut)
        action.triggered.connect(editor.host._guard(self.choose))
        editor.addAction(action)
        editor.actions["project_sources"]=action
        self.browse=W.QToolButton()
        self.browse.setDefaultAction(action)
        self.browse.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Fixed)
        self.browse.setToolTip("打开工程内的程序或模块，或新建辅助模块（Ctrl+P）")
        row.addWidget(self.browse,1)
        self.entry=W.QToolButton()
        self.entry.setObjectName("editorRunEntry")
        self.entry.setAccessibleName("选择 F5 运行入口")
        self.entry.setPopupMode(W.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.entry.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Fixed)
        row.addWidget(self.entry,1)
        self.menu=W.QMenu(self.entry)
        self.entry.setMenu(self.menu)
        self.menu.aboutToShow.connect(self.fill)
        self.refresh()

    def choose(self):
        if self.editor._debugging():
            return
        dlg=SourcePicker(self)
        if dlg.exec() and dlg.selected:
            self.editor.open_path(relative_source(self.root,dlg.selected),module=True)
        self.editor.window().activateWindow()
        self.editor.code.setFocus()

    def target(self):
        if self.fixed is None:
            return None
        path=relative_source(self.root,self.fixed)
        if not path.is_file():
            self.refresh()
            raise FileNotFoundError(f"固定运行入口已移动或删除：{self.fixed}。请从 F5 入口重新选择。")
        return path

    def fill(self):
        self.menu.clear()
        def choice(label,callback,checked=False):
            a=self.menu.addAction(label.replace("&","&&"))
            a.setCheckable(True)
            a.setChecked(checked)
            a.triggered.connect(self.editor.host._guard(callback))
            return a
        choice("运行当前编辑文件",lambda:self.select(None),self.fixed is None)
        current=self.menu.addAction("固定当前编辑文件为入口")
        current.triggered.connect(self.editor.host._guard(self.pin_current))
        self.menu.addSeparator()
        scripts=self.editor.host.project.data["scripts"]
        for ref in dict.fromkeys([*scripts,*([self.fixed] if self.fixed else [])]):
            a=choice(ref,lambda rel=ref:self.select(rel),self.fixed==ref)
            a.setToolTip(ref)
        self.menu.setToolTipsVisible(True)

    def select(self,ref):
        if self.editor._debugging():
            return
        if ref is None:
            self.preference.unlink(missing_ok=True)
        else:
            path=relative_source(self.root,ref)
            if not path.is_file():
                raise FileNotFoundError(f"找不到指定入口 {ref}。")
            ref=path.relative_to(self.root).as_posix()
            atomic_write(self.preference,json.dumps(ref,ensure_ascii=False).encode("utf8"))
        self.fixed=ref
        self.refresh()
        self.editor.file_tree.sync()
        self.editor.code.setFocus()

    def pin_current(self):
        if self.editor.path is None and not self.editor.save():
            return
        self.select(self.editor.path.relative_to(self.root).as_posix())

    def refresh(self):
        editor=self.editor
        source=(editor.sources.helper_path if editor.sources.stack.currentWidget() is not editor.code else editor.path)
        label=editor.ui_text("ui.file_source") + (" *" if editor.code.document().isModified() else "")
        if editor.sources.stack.currentWidget() is not editor.code:
            label+="（"+editor.ui_text("ui.readonly")+"）"
        label+=" · "+source.relative_to(self.root).as_posix() if source else "…"
        self.browse.setText(self.browse.fontMetrics().elidedText(label,C.Qt.TextElideMode.ElideMiddle,
                            max(100,self.browse.width()-15)))
        key = editor.actions["project_sources"].shortcut().toString()
        self.browse.setToolTip(label + (f"（{key}）" if key else ""))
        title=self.fixed or editor.ui_text("ui.current_file")
        missing=self.fixed and not (self.root/self.fixed).is_file()
        key = editor.actions["run"].shortcut().toString()
        label=(key+" " if key else "")+editor.ui_text("ui.file_entry")+" · "+(editor.ui_text("ui.missing_file")+" · " if missing else "")+title
        self.entry.setText(self.entry.fontMetrics().elidedText(label,C.Qt.TextElideMode.ElideMiddle,
                           max(100,self.entry.width()-30)))
        self.entry.setToolTip(label)
        self.editor.actions["run"].setToolTip(editor.ui_text("ui.editor_run", title=title)+(f"（{key}）" if key else ""))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.refresh()
