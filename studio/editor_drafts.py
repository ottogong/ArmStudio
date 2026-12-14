"""在本机按工程保存未写回源文件的改动，每个编辑器会话独立持锁。"""
from datetime import datetime
from hashlib import sha256
import json
from os.path import normcase
from pathlib import Path
from uuid import uuid4

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .project import atomic_write
from .recent_projects import settings_directory


class DraftStore:
    def __init__(self,project,base=None):
        self.project=Path(project).resolve()
        local=base or settings_directory()/"drafts"
        self.bucket=Path(local)/sha256(normcase(str(self.project)).encode()).hexdigest()
        self.path=self.bucket/(uuid4().hex+".json")
        self.lock=None

    @staticmethod
    def claim(path):
        guard=C.QLockFile(str(path)+".lock")
        guard.setStaleLockTime(0)
        return guard if guard.tryLock(0) else None

    def write(self,entry,text,original,position,marks,suggested_name):
        self.bucket.mkdir(parents=True,exist_ok=True)
        if self.lock is None:
            self.lock=self.claim(self.path)
            if not self.lock:
                raise OSError("草稿暂时无法锁定")
        rel=entry.relative_to(self.project).as_posix() if entry else None
        data=dict(schema="armstudio.editor-draft/v1",path=rel,text=text,position=position,
                  original_sha256=sha256(original).hexdigest() if original is not None else None,
                  breakpoints=list(marks),suggested_name=suggested_name,
                  time=datetime.now().astimezone().isoformat(timespec="seconds"))
        atomic_write(self.path,json.dumps(data,ensure_ascii=False).encode("utf8"))

    def read(self,file):
        if file.parent!=self.bucket or file.suffix!=".json" or file.is_symlink():
            raise ValueError("草稿位置无效")
        data=json.loads(file.read_text(encoding="utf8"))
        if (not isinstance(data,dict) or data.get("schema")!="armstudio.editor-draft/v1"
                or not isinstance(data.get("text"),str) or not isinstance(data.get("time"),str)
                or type(data.get("position")) is not int or data["position"]<0
                or not isinstance(data.get("breakpoints"),list)
                or any(type(n) is not int or n<1 for n in data["breakpoints"])):
            raise ValueError("无法识别此草稿")
        ref=data.get("path")
        if ref is not None:
            path=Path(ref)
            if path.drive or path.is_absolute() or path.suffix.lower()!=".py" or not (self.project/path).resolve().is_relative_to(self.project):
                raise ValueError("草稿所指的文件不在当前工程内")
        hint=data.get("suggested_name","experiment.py")
        if not isinstance(hint,str) or Path(hint).name!=hint or Path(hint).suffix.lower()!=".py":
            raise ValueError("草稿文件名无效")
        return data

    def available(self):
        items=[]
        for file in self.bucket.glob("*.json"):
            if file==self.path:
                continue
            guard=self.claim(file)
            if guard:
                try:
                    data=self.read(file)
                    items.append((file,data["time"],data["path"]))
                except (OSError,KeyError,TypeError,ValueError):
                    continue
                finally:
                    guard.unlock()
        return sorted(items,key=lambda v:v[1],reverse=True)

    def clear(self):
        if self.lock:
            try:
                self.path.unlink(missing_ok=True)
            finally:
                self.lock.unlock()
                self.lock=None


class EditorDrafts:
    def __init__(self,editor,toolbar):
        self.editor=editor
        self.store=DraftStore(editor.host.project.root,getattr(editor.host,"draft_directory",None))
        self.timer=C.QTimer(editor)
        self.timer.setSingleShot(True)
        self.timer.setInterval(850)
        self.timer.timeout.connect(self.flush)
        editor.code.textChanged.connect(self.changed)
        self.action=toolbar.addAction("恢复草稿…")
        self.action.setObjectName("recoverPythonDraft")
        self.action.triggered.connect(self.choose)
        self.default_name="experiment.py"
        self.refresh()

    def changed(self):
        if not self.timer.isActive():
            self.timer.start()

    def clear(self):
        self.timer.stop()
        try:
            self.store.clear()
        except OSError as exc:
            self.editor.statusBar().showMessage("草稿清理失败 · "+str(exc),8000)
        self.default_name="experiment.py"

    def flush(self):
        e=self.editor
        if not e.code.document().isModified():
            self.clear()
            return True
        try:
            self.store.write(e.path,e.code.toPlainText(),e.on_disk,e.code.textCursor().position(),e.breakpoints(),self.default_name)
            return True
        except (OSError,ValueError) as exc:
            e.statusBar().showMessage("草稿尚未写入 · "+str(exc),8000)
            return False

    def refresh(self):
        count=len(self.store.available())
        self.action.setText(f"恢复草稿 ({count})…" if count else "恢复草稿…")
        self.action.setVisible(count>0)
        self.action.setEnabled(not self.editor._debugging())

    def choose(self):
        if self.editor._debugging():
            return
        dialog=DraftChooser(self)
        dialog.exec()
        self.refresh()

    def restore(self,file):
        e=self.editor
        guard=self.store.claim(file)
        if not guard:
            raise ValueError("该草稿正在另一个窗口使用")
        try:
            data=self.store.read(file)
            e.errors.dismiss()
            rel=data["path"]
            original=(self.store.project/rel).resolve() if rel else None
            disk=original.read_bytes() if original and original.is_file() else None
            same=disk is not None and sha256(disk).hexdigest()==data.get("original_sha256")
            index=e.tabs.find(original) if same else -1
            if index >= 0 and not e.tabs.tabData(index).document.isModified():
                e.tabs.setCurrentIndex(index)
            else:
                if index >= 0:
                    same=False  # 已打开的修改与恢复稿分开保存。
                e.tabs.blank()
            e.register_on_save=not rel or rel in e.host.project.data["scripts"]
            e.register_on_run=False
            if same:
                e.path=original
                e.on_disk=disk
            else:
                e.path=e.on_disk=None
                self.default_name=(original.stem+"-恢复.py" if original else data.get("suggested_name","未命名-恢复.py"))
            e.code.setPlainText(data["text"])
            e.code.setExtraSelections([])
            positions=data.get("breakpoints",())
            e.code.restore_breakpoints([n for n in positions if type(n) is int and n>=1])
            cur=e.code.textCursor()
            cur.setPosition(min(max(0,int(data.get("position",0))),e.code.document().characterCount()-1))
            e.code.setTextCursor(cur)
            e.code.document().setModified(True)
            # Preserve the old recovery record until this session has its own complete copy.
            if self.flush():
                file.unlink(missing_ok=True)
            e._title()
            e.statusBar().showMessage("已恢复草稿" if same else "已作为未命名稿恢复，可另存到工程中。",8000)
            return True
        finally:
            guard.unlock()


class DraftChooser(W.QDialog):
    def __init__(self,drafts):
        super().__init__(drafts.editor)
        self.drafts=drafts
        self.setWindowTitle("恢复工程脚本草稿")
        self.resize(630,455)
        layout=W.QVBoxLayout(self)
        self.list=W.QListWidget()
        self.list.setAccessibleName("可恢复的草稿")
        layout.addWidget(self.list,1)
        self.note=W.QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.preview=W.QPlainTextEdit()
        self.preview.setFont(G.QFontDatabase.systemFont(G.QFontDatabase.SystemFont.FixedFont))
        self.preview.setReadOnly(True)
        layout.addWidget(self.preview,2)
        bar=W.QHBoxLayout()
        self.remove=W.QPushButton("丢弃所选草稿…")
        self.remove.clicked.connect(self.discard)
        bar.addWidget(self.remove)
        bar.addStretch()
        self.open=W.QPushButton("恢复到编辑器")
        self.open.clicked.connect(self.recover)
        bar.addWidget(self.open)
        cancel=W.QPushButton("取消")
        cancel.clicked.connect(self.reject)
        bar.addWidget(cancel)
        layout.addLayout(bar)
        self.list.currentRowChanged.connect(self.describe)
        self.reload()

    def reload(self):
        self.list.clear()
        for file,stamp,ref in self.drafts.store.available():
            item=W.QListWidgetItem(f"{ref or '未命名.py'}     {stamp.replace('T',' ')}",self.list)
            item.setData(C.Qt.ItemDataRole.UserRole,str(file))
        self.list.setCurrentRow(0)
        self.describe()

    def selected(self):
        item=self.list.currentItem()
        return Path(item.data(C.Qt.ItemDataRole.UserRole)) if item else None

    def describe(self,*_):
        f=self.selected()
        self.open.setEnabled(bool(f))
        self.remove.setEnabled(bool(f))
        if not f:
            self.note.setText("当前工程没有可恢复的草稿。")
            self.preview.clear()
            return
        try:
            data=self.drafts.store.read(f)
            target=self.drafts.store.project/data["path"] if data["path"] else None
            same=target and target.is_file() and sha256(target.read_bytes()).hexdigest()==data.get("original_sha256")
            self.note.setText("原文件版本匹配，恢复后按 Ctrl+S 可保存。" if same else
                              "原文件已有变化、缺失或尚未命名，恢复后将提示另存。")
            self.preview.setPlainText(data["text"])
        except (OSError,TypeError,ValueError) as exc:
            self.open.setEnabled(False)
            self.note.setText(str(exc))

    def recover(self):
        if f:=self.selected():
            try:
                if self.drafts.restore(f):
                    self.accept()
            except (OSError,ValueError) as exc:
                self.note.setText(str(exc))

    def discard(self):
        f=self.selected()
        if not f or W.QMessageBox.question(self,"丢弃这份草稿？","丢弃后将无法从草稿窗口恢复它。",
                W.QMessageBox.StandardButton.Discard|W.QMessageBox.StandardButton.Cancel,
                W.QMessageBox.StandardButton.Cancel)!=W.QMessageBox.StandardButton.Discard:
            return
        guard=self.drafts.store.claim(f)
        if guard:
            try:
                f.unlink(missing_ok=True)
            except OSError as exc:
                self.note.setText(str(exc))
                return
            finally:
                guard.unlock()
        self.reload()
