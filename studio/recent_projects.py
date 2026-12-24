"""本机的工程入口。示例使用安装目录内的相对路径，个人工程使用绝对路径。"""
import json
from pathlib import Path

from PySide6 import QtCore as C, QtWidgets as W

from .project import atomic_write
from .example_workspace import INSTALL, settings_directory, template_files, workspace_file


DEFAULT = INSTALL / "examples/bench/project.json"
LIMIT = 8


def defaults():
    return {"version": 1, "recent": [], "last": "", "restore": False}


class RecentProjects:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else None
        self.warning = ""
        self.bundled = template_files()
        self.profile = self.path.parent if self.path else settings_directory()
        self.workspaces = {workspace_file(f,self.profile):f for f in self.bundled}
        self.data = self.read() if path else defaults()

    def resolve(self, ref):
        if not isinstance(ref, str) or not ref or "\0" in ref:
            return None
        path = Path(ref)
        if path.name.lower() != "project.json":
            return None
        if path.is_absolute():
            return path
        return next((p for p in self.bundled if p.relative_to(INSTALL) == path), None)

    def read(self):
        try:
            saved = json.loads(self.path.read_text("utf-8-sig"))
            if not isinstance(saved, dict) or saved.get("version") != 1 or not isinstance(saved.get("recent"), list):
                raise ValueError("格式错误")
            rows = []
            for row in saved["recent"]:
                if not isinstance(row, dict):
                    continue
                path = self.resolve(row.get("file"))
                if path and path.is_absolute() and path not in self.bundled and all(Path(r["file"]) != path for r in rows):
                    name = row.get("name")
                    rows.append({"file": str(path), "name": name if isinstance(name, str) else path.parent.name})
                if len(rows) == LIMIT:
                    break
            return {"version": 1, "recent": rows, "restore": saved.get("restore") is True,
                    "last": saved.get("last") if self.resolve(saved.get("last")) else ""}
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            self.warning = "无法读取本机启动设置，已使用默认值。"
        return defaults()

    def update(self, edit):
        if self.path is None:
            edit(self.data)
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            guard = C.QLockFile(str(self.path) + ".lock")
            if not guard.tryLock(250):
                raise OSError("设置正被另一实例使用")
            try:
                latest = self.read()
                edit(latest)
                atomic_write(self.path, json.dumps(latest, ensure_ascii=False, indent=2).encode("utf8"))
                self.data = latest
            finally:
                guard.unlock()
        except OSError as exc:
            edit(self.data)
            self.warning = f"本次设置仅在当前窗口生效 · {exc}"

    def record(self, project):
        file = project.root / "project.json"
        def remember(data):
            template = self.workspaces.get(file,file)
            if template in self.bundled:
                data["last"] = template.relative_to(INSTALL).as_posix()
                return
            data["last"] = str(file)
            rows = [r for r in data["recent"] if Path(r["file"]) != file]
            data["recent"] = [{"file": str(file), "name": str(project.data.get("name", file.parent.name))}, *rows][:LIMIT]
        self.update(remember)

    def forget(self, file):
        def remove(data):
            data["recent"] = [r for r in data["recent"] if Path(r["file"]) != file]
            if self.resolve(data["last"]) == file:
                data["last"] = ""
        self.update(remove)


class RecentMenu(W.QMenu):
    def __init__(self, host, parent, store):
        super().__init__("最近工程(&R)", parent)
        self.setObjectName("recentProjectsMenu")
        parent.addMenu(self)
        self.host = host
        self.store = store
        self.setToolTipsVisible(True)
        self.aboutToShow.connect(self.refresh)

    def refresh(self):
        self.clear()
        recent = self.store.data["recent"]
        metrics = self.fontMetrics()
        width = min(440, max(190, self.host.screen().availableGeometry().width() - 100),
                    max(190, self.host.width() - 66))
        for index, row in enumerate(recent, 1):
            path = Path(row["file"])
            folder = path.parent.name
            title = row["name"].replace("\n", " ").strip()
            duplicated = sum(Path(r["file"]).parent.name == folder for r in recent) > 1
            detail = str(path.parent.parent) if duplicated or title in ("", folder) else title
            folder = metrics.elidedText(folder, C.Qt.TextElideMode.ElideRight, width // 2)
            detail = metrics.elidedText(detail, C.Qt.TextElideMode.ElideLeft, width // 2)
            label = f"{folder}   {detail}".replace("&","&&")
            item = self.addAction(f"&{index}  {label}")
            item.setObjectName(f"recentEntry{index}")
            item.setToolTip(str(path))
            item.triggered.connect(self.host._guard(lambda file=path: self.open(file)))
        from .interface_resources import text
        lang = self.host.property("uiLanguage")
        if not recent:
            self.addAction(text("ui.no_recent", lang)).setEnabled(False)
        self.addSeparator()
        self.resume = self.addAction(text("ui.resume_open", lang))
        self.resume.setObjectName("resumeLastProject")
        self.resume.setCheckable(True)
        self.resume.setChecked(self.store.data["restore"])
        self.resume.triggered.connect(self.restore_changed)
        if recent:
            action = self.addAction(text("ui.forget_recent", lang))
            action.triggered.connect(self.clear_recent)

    def notice(self):
        if self.store.warning:
            self.host.log(self.store.warning)
            self.host.statusBar().showMessage(self.store.warning, 12000)
            self.store.warning = ""

    def restore_changed(self, checked):
        if checked and not self.store.data["last"]:
            self.store.record(self.host.project)
        self.store.update(lambda data: data.update(restore=checked))
        self.notice()

    def clear_recent(self):
        if W.QMessageBox.question(self.host, "清空最近记录", "清空本机的工程路径记录？工程文件仍保留。") == W.QMessageBox.StandardButton.Yes:
            self.store.update(lambda data: data.update(recent=[], last=""))
            self.notice()

    def open(self, path):
        if path == self.host.project.root / "project.json" and path.is_file():
            return
        try:
            self.host.open_project(path)
            return
        except Exception as exc:
            reason = str(exc)
        box = W.QMessageBox(W.QMessageBox.Icon.Warning, "无法打开最近工程",
                             "工程可能已移动或无法载入。", parent=self.host)
        box.setInformativeText(str(path))
        box.setDetailedText(reason)
        locate = box.addButton("重新定位…", W.QMessageBox.ButtonRole.ActionRole)
        remove = box.addButton("移除此记录", W.QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(W.QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.exec()
        if box.clickedButton() is locate:
            file, _ = W.QFileDialog.getOpenFileName(self.host, "选择工程的新位置", "", "ArmStudio 工程 (project.json)")
            if file and Path(file).resolve() != path and self.host.open_project(file):
                self.store.forget(path)
        elif box.clickedButton() is remove:
            self.store.forget(path)
        self.notice()
