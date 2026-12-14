"""Python 编辑器的常驻工程树。扫描只读，打开或创建文件时重新核对路径。"""
import os
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .editor_project_sources import relative_source


_ROLE = C.Qt.ItemDataRole.UserRole
_SKIP = {"__pycache__", "runs", "experiments", "recordings", "venv", "node_modules"}
_reserved = getattr(os.path, "isreserved", lambda name: Path(name).is_reserved())


def _linked(path):
    return path.is_symlink() or path.is_junction()


def _folder(path):
    return (not path.name.startswith(".") and path.name.casefold() not in _SKIP
            and not _linked(path) and not (path / "pyvenv.cfg").is_file())


def _checked(root, relative, *, folder=False):
    """同一规则用于新建、打开和固定入口。拒绝指向工程内其他位置的链接。"""
    ref = Path(relative)
    if not ref.parts or ref.anchor:
        raise ValueError("请选择工程内的相对路径。")
    if _linked(root) or root.resolve(strict=True) != root:
        raise ValueError("工程目录已改变，请重新打开工程。")
    path = root
    for i, name in enumerate(ref.parts):
        if (name.startswith(".") or name.endswith((" ", ".")) or _reserved(name)
                or any(c in '<>:"|?*' or ord(c) < 32 for c in name)):
            raise ValueError("名称无效，请使用普通文件名。")
        path /= name
        if i < len(ref.parts) - 1 or folder:
            if not _folder(path):
                raise ValueError("不能使用隐藏目录、运行记录、虚拟环境或链接目录。")
        elif _linked(path):
            raise ValueError("不能通过链接打开或创建源码。")
    if not path.parent.is_dir():
        raise ValueError("上级目录不存在，请先创建文件夹。")
    return path if folder else relative_source(root, ref)


class _Scan(C.QObject):
    """工作线程只收集路径。刷新期间的重复请求合并到下一次。"""
    done = C.Signal(object, object, str)

    def __init__(self, root):
        super().__init__()
        self.root = root

    def run(self):
        try:
            folders, files = self._collect()
        except OSError as exc:
            self.done.emit([], [], str(exc))
        else:
            self.done.emit(folders, files, "")

    def _collect(self):
        if _linked(self.root) or self.root.resolve(strict=True) != self.root:
            raise OSError("工程目录已改变，请重新打开工程。")
        folders, files = set(), []
        for parent, dirs, names in os.walk(self.root):
            base = Path(parent)
            dirs[:] = [d for d in dirs if _folder(base / d)]
            sources = [n for n in names if n.lower().endswith(".py") and not n.startswith(".")
                       and not _linked(base / n) and (base / n).is_file()]
            if not sources and (dirs or names) and base != self.root / "scripts":
                continue
            rel = base.relative_to(self.root)
            folders.update(p.as_posix() for p in (rel, *rel.parents) if p.parts)
            files.extend((rel / n).as_posix() for n in sources)
        return sorted(folders, key=lambda s: (s != "scripts", s.casefold())), sorted(files, key=str.casefold)


class SourceTree(W.QWidget):
    refreshed = C.Signal()

    def __init__(self, editor):
        super().__init__()
        self.editor = editor
        self.root = editor.host.project.root
        self.setObjectName("editorSourceTree")
        self._scan = None
        self._pending = False
        self._folders = {}
        self._files = {}
        self._active = self._fixed = self._reveal = None
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(2)
        row = W.QHBoxLayout()
        row.setContentsMargins(6, 1, 2, 0)
        row.setSpacing(1)
        label = W.QLabel("工程文件")
        font = label.font()
        font.setBold(True)
        label.setFont(font)
        label.setToolTip(str(self.root))
        row.addWidget(label, 1)
        icon = W.QStyle.StandardPixmap
        self._file_icon = self.style().standardIcon(icon.SP_FileIcon)
        self._folder_icon = self.style().standardIcon(icon.SP_DirIcon)
        new_file = self._file_icon.pixmap(16, 16)
        with G.QPainter(new_file) as painter:
            painter.setPen(G.QPen(G.QColor("#10774e"), 2))
            painter.drawLine(8, 12, 14, 12)
            painter.drawLine(11, 9, 11, 15)
        for key, title, image, callback in (
            ("newSourceFile", "新建 Python 模块", G.QIcon(new_file), self.new_file),
            ("newSourceFolder", "新建文件夹", self.style().standardIcon(icon.SP_FileDialogNewFolder), self.new_folder),
            ("refreshSources", "刷新工程文件", self.style().standardIcon(icon.SP_BrowserReload), self.refresh),
        ):
            button = W.QToolButton()
            button.setObjectName(key)
            button.setAccessibleName(title)
            button.setToolTip(title)
            button.setAutoRaise(True)
            button.setIcon(image)
            button.setIconSize(C.QSize(16, 16))
            button.clicked.connect(callback)
            row.addWidget(button)
        outer.addLayout(row)
        self.tree = tree = W.QTreeWidget()
        tree.setObjectName("sourceFiles")
        tree.setAccessibleName("工程 Python 文件")
        tree.setHeaderLabels(["文件", "入口"])
        tree.setHeaderHidden(True)
        tree.header().setStretchLastSection(False)
        tree.header().setMinimumSectionSize(18)
        tree.header().setSectionResizeMode(0, W.QHeaderView.ResizeMode.Stretch)
        tree.header().setSectionResizeMode(1, W.QHeaderView.ResizeMode.Fixed)
        tree.setColumnWidth(1, tree.fontMetrics().horizontalAdvance("F5") + 10)
        tree.setColumnHidden(1, True)
        tree.setIndentation(13)
        tree.setIconSize(C.QSize(16, 16))
        tree.setUniformRowHeights(True)
        tree.setTextElideMode(C.Qt.TextElideMode.ElideMiddle)
        tree.setStyleSheet("QTreeWidget::item { padding: 3px 0; }")
        tree.setContextMenuPolicy(C.Qt.ContextMenuPolicy.CustomContextMenu)
        tree.customContextMenuRequested.connect(self._menu)
        tree.itemActivated.connect(lambda item, _: self._activate(item.data(0, _ROLE)))
        outer.addWidget(tree, 1)
        self.refresh()

    def refresh(self):
        if self._scan is not None:
            self._pending = True
            return
        self._scan = _Scan(self.root)
        self._scan.done.connect(self._populate, C.Qt.ConnectionType.QueuedConnection)
        C.QThreadPool.globalInstance().start(self._scan.run)

    @C.Slot(object, object, str)
    def _populate(self, folders, files, error):
        self._scan = None
        if self._pending:
            self._pending = False
            self.refresh()
            return
        if error:
            self.editor.statusBar().showMessage(error, 8000)
            self.refreshed.emit()
            return
        tree = self.tree
        expanded = {r for r, item in self._folders.items() if item.isExpanded()}
        collapsed = self._folders.keys() - expanded if self._active in self._files else set()
        if "scripts" not in self._folders:
            expanded.add("scripts")
        tree.setUpdatesEnabled(False)
        tree.clear()
        self._folders.clear()
        self._files.clear()
        self._active = self._fixed = None
        for paths, items, icon in ((folders, self._folders, self._folder_icon),
                                   (files, self._files, self._file_icon)):
            for rel in paths:
                parent, _, name = rel.rpartition("/")
                item = W.QTreeWidgetItem(self._folders.get(parent, tree), [name])
                item.setData(0, _ROLE, rel)
                item.setToolTip(0, rel if items is self._folders else rel + "\n双击或按 Enter 打开，右键设置 F5 入口")
                item.setIcon(0, icon)
                items[rel] = item
                if rel in expanded:
                    item.setExpanded(True)
        self.sync()
        if self._reveal in self._folders:
            self._select(self._folders[self._reveal])
        else:
            # 滚到当前文件会自动展开父目录。手动刷新应保留用户折叠的目录。
            for rel in collapsed & self._folders.keys():
                self._folders[rel].setExpanded(False)
        self._reveal = None
        tree.setUpdatesEnabled(True)
        self.refreshed.emit()

    def _select(self, item):
        self.tree.setCurrentItem(item)
        if item is not None:
            self.tree.scrollToItem(item)

    def sync(self):
        """切换页签或 F5 入口时，仅修改上次和本次对应的树项。"""
        editor = self.editor
        fixed = editor.project_sources.fixed
        path = editor.path if editor.sources.stack.currentWidget() is editor.code else editor.sources.helper_path
        current = path.relative_to(self.root).as_posix() if path and path.is_relative_to(self.root) else None
        if self._fixed != fixed:
            if self._fixed in self._files:
                self._files[self._fixed].setText(1, "")
                self._files[self._fixed].setToolTip(1, "")
            if fixed in self._files:
                item = self._files[fixed]
                item.setText(1, "F5")
                item.setToolTip(1, "固定运行入口 · " + fixed)
                item.setForeground(1, G.QBrush(G.QColor("#10774e")))
            self.tree.setColumnHidden(1, fixed not in self._files)
            self._fixed = fixed
        if self._active != current:
            for key in (self._active, current):
                if key in self._files:
                    item = self._files[key]
                    font = item.font(0)
                    font.setBold(key == current)
                    item.setFont(0, font)
            self._active = current
            self._select(self._files.get(current))

    def _activate(self, rel):
        if rel in self._files and self.editor.host.project.root == self.root and not self.editor._debugging():
            self.editor.host._guard(lambda: self.editor.open_path(_checked(self.root, rel), module=True))()

    def _pin(self, rel):
        if self.editor.host.project.root != self.root:
            return
        if rel is not None:
            _checked(self.root, rel)
        self.editor.project_sources.select(rel)
        self.sync()

    def _menu(self, point):
        item = self.tree.itemAt(point)
        rel = item.data(0, _ROLE) if item else None
        self.tree.setCurrentItem(item)
        menu = W.QMenu(self.tree)
        menu.setAttribute(C.Qt.WidgetAttribute.WA_DeleteOnClose)
        if rel in self._files:
            menu.addAction("打开", lambda: self._activate(rel))
            fixed = self.editor.project_sources.fixed == rel
            menu.addAction("取消固定入口" if fixed else "固定为 F5 入口",
                           self.editor.host._guard(lambda: self._pin(None if fixed else rel)))
            menu.addSeparator()
        menu.addAction("新建 Python 模块…", self.new_file)
        menu.addAction("新建文件夹…", self.new_folder)
        menu.addAction("刷新", self.refresh)
        menu.popup(self.tree.viewport().mapToGlobal(point))

    def new_file(self):
        self._prompt(False)

    def new_folder(self):
        self._prompt(True)

    def _prompt(self, folder):
        item = self.tree.currentItem()
        rel = item.data(0, _ROLE) if item else ""
        base = rel if rel in self._folders else rel.rpartition("/")[0]
        dialog = W.QInputDialog(self)
        dialog.setAttribute(C.Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle("新建文件夹" if folder else "新建 Python 模块")
        hint = "文件夹名" if folder else "文件名（自动补全 .py）"
        dialog.setLabelText(f"位置　{base or '工程根目录'}\n{hint}")
        dialog.setOkButtonText("创建")
        dialog.setCancelButtonText("取消")

        def submit(text):
            if not text.strip() or any(c in text for c in "/\\:"):
                raise ValueError("请输入单个文件或文件夹名称。")
            self.create(Path(base) / text, folder=folder)

        dialog.textValueSelected.connect(lambda text: self.editor.host._guard(lambda: submit(text))())
        dialog.open()

    def create(self, relative, *, folder=False):
        if self.editor._debugging() or self.editor.host.project.root != self.root:
            return
        ref = Path(relative)
        if not ref.name or ref.name.endswith((" ", ".")):
            raise ValueError("请输入有效名称，末尾不能有空格或句点。")
        if not folder and not ref.suffix:
            ref = ref.with_suffix(".py")
        path = _checked(self.root, ref, folder=folder)
        try:
            if folder:
                path.mkdir()
                self._reveal = ref.as_posix()
            else:
                with path.open("xb"):
                    pass
        except FileExistsError:
            raise ValueError("同名文件或目录已存在，请换一个名称。") from None
        self.refresh()
        if not folder:
            self.editor.open_path(path, module=True)
