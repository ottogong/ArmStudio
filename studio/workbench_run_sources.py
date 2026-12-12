"""运行分析中的只读源码、当前工程差异以及原始字节导出。"""
from difflib import unified_diff
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .project import atomic_write, local_file
from .run_sources import decode, read


def new_from_run(window):
    from .run_project import stage_run
    from .workbench_project_archive import Progress
    log=window.path
    if not log:
        return
    folder=W.QFileDialog.getExistingDirectory(window,"从运行记录建立工程 · 选择空文件夹",
                      C.QStandardPaths.writableLocation(C.QStandardPaths.StandardLocation.DocumentsLocation))
    if not folder:
        return
    progress=Progress(window,"恢复归档模型、运行起点、Python 和工程输入",
                      lambda stop,notify:stage_run(log,folder,cancelled=stop,
                                                  progress=lambda name,n:notify(name,n,1000)))
    try:
        stage,session=progress.run()
    except InterruptedError:
        return
    except (OSError,ValueError,KeyError,RuntimeError) as exc:
        W.QMessageBox.warning(window,"无法建立工程",str(exc))
        return
    try:
        host=window.parentWidget()
        if hasattr(host,"_close_tools") and not host._close_tools():
            return
        project=stage.publish()
        details=stage.manifest
        if hasattr(host,"_switch"):
            host._switch(project,session)
            session=None
            host.log(f"从记录建立工程 · {project.root} · {details['time']:.3f} s · {len(details['files'])} 份源码 · {len(details['inputs'])} 份输入")
            for note in details["notes"]:
                host.log(note)
        else:
            window.statusBar().showMessage(f"已建立工程 · {project.root}",10000)
    except (OSError,ValueError,RuntimeError) as exc:
        W.QMessageBox.warning(window,"无法打开新工程",str(exc))
    finally:
        if session:
            session.close()
        stage.close()


class RunSourcesDialog(W.QDialog):
    def __init__(self, parent, log, root, rows):
        super().__init__(parent)
        self.log,self.root=Path(log),Path(root)
        self.setWindowTitle("运行当时的 Python 源码")
        area=self.screen().availableGeometry()
        self.resize(min(850,area.width()-40),min(570,area.height()-55))
        layout=W.QVBoxLayout(self)
        self.files=W.QComboBox()
        self.files.setAccessibleName("运行中观察到的源码版本")
        occurrences={}
        for row in rows:
            name=row.get("path","")
            occurrences[name]=occurrences.get(name,0)+1
            version=f" · 第 {occurrences[name]} 版" if occurrences[name]>1 else ""
            self.files.addItem(f"{name}{version}   ·   {row['t']:.3f} s",row)
        layout.addWidget(self.files)
        self.info=W.QLabel()
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.tabs=W.QTabWidget()
        self.code,self.diff=W.QPlainTextEdit(),W.QPlainTextEdit()
        font=G.QFontDatabase.systemFont(G.QFontDatabase.SystemFont.FixedFont)
        for edit,label in ((self.code,"运行源码"),(self.diff,"与当前工程比较")):
            edit.setReadOnly(True)
            edit.setLineWrapMode(W.QPlainTextEdit.LineWrapMode.NoWrap)
            edit.setFont(font)
            self.tabs.addTab(edit,label)
        from .workbench_editor import PythonColors
        self.syntax=PythonColors(self.code.document())
        layout.addWidget(self.tabs,1)
        buttons=W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Close)
        self.export_button=buttons.addButton("导出此版本…",W.QDialogButtonBox.ButtonRole.ActionRole)
        self.export_button.clicked.connect(self.choose_export)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.files.currentIndexChanged.connect(self.select_source)
        self.tabs.currentChanged.connect(self.refresh_diff)
        self.select_source()

    def select_source(self):
        self.raw=None
        self.code.clear()
        self.diff.clear()
        row=self.files.currentData()
        try:
            self.raw=read(self.log,row)
            self.code.setPlainText(decode(self.raw))
            state="已核对执行字节码与行号" if row["source_state"]=="executed" else "编译时报错的源文件"
            self.info.setText(f"{state}   ·   {len(self.raw):,} 字节   ·   SHA-256 {row['sha256'][:16]}…")
        except (KeyError,OSError,TypeError,ValueError,SyntaxError) as exc:
            self.raw=None
            self.info.setText(f"无法显示此版本 · {exc}")
        self.export_button.setEnabled(self.raw is not None)
        self.refresh_diff()

    def refresh_diff(self):
        if self.tabs.currentIndex()!=1 or self.raw is None:
            return
        name=self.files.currentData()["path"]
        try:
            file=local_file(self.root,name)
            if file.stat().st_size>1024*1024:
                raise ValueError("当前文件超过 1 MiB，可导出运行版本后在外部比较")
            current=file.read_bytes()
            if current==self.raw:
                result="与当前工程同路径文件的原始字节完全一致。"
            else:
                old,new=decode(self.raw).splitlines(),decode(current).splitlines()
                if max(len(old),len(new))>4000:
                    raise ValueError("文件超过 4,000 行，可导出运行版本后在外部比较")
                result="\n".join(unified_diff(old,new,fromfile="运行时 / "+name,
                                            tofile="当前工程 / "+name,lineterm=""))
                if not result:
                    result="文本行一致，原始字节有差别（例如编码或换行）。"
        except (OSError,ValueError,SyntaxError) as exc:
            result=str(exc)
        self.diff.setPlainText(result)

    def choose_export(self):
        name=Path(self.files.currentData()["path"]).name
        file,_=W.QFileDialog.getSaveFileName(self,"导出运行当时的字节",name,"Python 源码 (*.py *.pyw)")
        if file and self.raw is not None:
            try:
                atomic_write(file,self.raw)
                self.info.setText(f"已导出 · {file}")
            except OSError as exc:
                self.info.setText(str(exc))
