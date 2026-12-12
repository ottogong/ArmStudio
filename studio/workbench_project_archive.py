"""工程 ZIP 导出与显式恢复。耗时文件操作在线程中进行，切换前校核新模型。"""
from pathlib import Path
from time import monotonic

from PySide6 import QtCore as C, QtWidgets as W

from .control import Session
from .project_archive import export_archive, inspect_archive, inventory, stage_import


def size_label(number):
    value = float(number)
    for unit in ("B","KiB","MiB","GiB"):
        if value < 1024 or unit=="GiB":
            return f"{value:.1f} {unit}" if unit!="B" else f"{number} B"
        value /= 1024


class Job(C.QThread):
    advanced = C.Signal(str,int)

    def __init__(self, fn, parent):
        super().__init__(parent)
        self.fn = fn
        self.result = self.error = None

    def run(self):
        last = 0.
        def progress(name, done, total):
            nonlocal last
            now = monotonic()
            if now-last >= .075 or done == total:
                last = now
                self.advanced.emit(name,round(1000*done/max(1,total)))
        try:
            self.result = self.fn(self.isInterruptionRequested,progress)
        except Exception as exc:
            self.error = exc


class Progress(W.QDialog):
    def __init__(self, host, title, fn):
        super().__init__(host)
        self.setWindowTitle(title)
        self.resize(395,140)
        layout = W.QVBoxLayout(self)
        self.label = W.QLabel("正在准备…")
        self.label.setWordWrap(True)
        self.bar = W.QProgressBar()
        self.bar.setRange(0,0)
        self.cancel = W.QPushButton("取消")
        self.cancel.clicked.connect(self.reject)
        for widget in (self.label,self.bar,self.cancel):
            layout.addWidget(widget)
        self.job = Job(fn,self)
        self.job.advanced.connect(self.update_progress)
        self.job.finished.connect(self.accept)

    def update_progress(self, name, fraction):
        self.label.setText(name)
        self.bar.setRange(0,1000)
        self.bar.setValue(fraction)

    def reject(self):
        if self.job.isRunning():
            self.job.requestInterruption()
            self.cancel.setEnabled(False)
            self.label.setText("正在取消…")
        else:
            super().reject()

    def closeEvent(self,event):
        if self.job.isRunning():
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)

    def run(self):
        self.job.start()
        self.exec()
        self.job.wait()
        if self.job.error is not None:
            raise self.job.error
        return self.job.result


def _dirty(host):
    result = []
    controls = host.workbenches
    editor = controls.get("editor")
    if editor and editor.code.document().isModified():
        result.append(("Python 脚本",editor.save))
    firmware = controls.get("arduino")
    if firmware and firmware.editor.document().isModified():
        result.append(("Arduino 草图",firmware.save))
    points = controls.get("waypoints")
    if points and points.dirty:
        result.append(("关节路点",points.save))
    return result


def _writing(host):
    if host.runner.active or host.session.teach.active or host.session.recording_reference():
        return True
    camera = host.workbenches.get("instruments")
    if camera and camera.recording:
        return True
    runs = host.workbenches.get("runs")
    sweep = getattr(runs,"sweep",None)
    if sweep and getattr(sweep,"task",None) and sweep.task.isRunning():
        return True
    pad = host.workbenches.get("gamepad")
    if pad:
        from .workbench_gamepad_tape import InputTape
        tape = pad.findChild(InputTape)
        if tape and tape.recorder is not None:
            return True
    return False


class ExportOptions(W.QDialog):
    def __init__(self, host, counts, dirty):
        super().__init__(host)
        self.setObjectName("projectArchiveOptions")
        self.setWindowTitle("导出工程归档")
        self.resize(430,240)
        layout = W.QVBoxLayout(self)
        caption = W.QLabel(f"{host.project.data['name']}\n{host.project.root}")
        caption.setTextFormat(C.Qt.TextFormat.PlainText)
        caption.setWordWrap(True)
        layout.addWidget(caption)
        source,records = counts["source"],counts["records"]
        self.source = W.QRadioButton(f"仅工程源文件 · {source[0]} 个文件 / {size_label(source[1])}")
        self.source.setChecked(True)
        self.all = W.QRadioButton(f"工程及原始记录 · {source[0]+records[0]} 个文件 / {size_label(source[1]+records[1])}")
        self.all.setObjectName("archiveWithRecords")
        layout.addWidget(self.source)
        layout.addWidget(self.all)
        note=W.QLabel("工程源含模型、脚本、配置和工程内自备数据。原始记录含仿真、相机、参数实验、串口与手柄录制。")
        note.setWordWrap(True)
        layout.addWidget(note)
        if _writing(host):
            self.all.setEnabled(False)
            note.setText("当前工程正在运行或记录。可先归档工程源，结束记录后可一并导出原始数据。")
        if counts.get("records_error"):
            self.all.setText("工程及原始记录")
            self.all.setEnabled(False)
            note.setText("原始记录暂时无法归档 · "+counts["records_error"])
        self.save_first = W.QCheckBox()
        if dirty:
            self.save_first.setText("先保存未写入磁盘的"+"、".join(name for name,_ in dirty))
            self.save_first.setToolTip("未勾选时，归档采用磁盘上的已保存版本。")
            layout.addWidget(self.save_first)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Ok|W.QDialogButtonBox.StandardButton.Cancel)
        buttons.button(W.QDialogButtonBox.StandardButton.Ok).setText("选择归档位置…")
        buttons.button(W.QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


def export_dialog(host):
    project = host.project
    try:
        counts=Progress(host,"读取工程目录",lambda stop,_:inventory(project,stop)).run()
        dirty=_dirty(host)
        options=ExportOptions(host,counts,dirty)
        if options.exec()!=W.QDialog.DialogCode.Accepted:
            return
        desktop = C.QStandardPaths.writableLocation(C.QStandardPaths.StandardLocation.DocumentsLocation)
        chosen,_=W.QFileDialog.getSaveFileName(host,"保存工程归档",str(Path(desktop)/(project.root.name+".armstudio.zip")),
                                              "ArmStudio 工程归档 (*.zip)")
        if not chosen:
            return
        if options.save_first.isChecked() and not all(save() for _,save in dirty):
            return
        path=Path(chosen)
        if not path.suffix:
            path=path.with_suffix(".zip")
        full=options.all.isChecked()
        if full and _writing(host):
            raise ValueError("有正在写入的运行，请结束记录后重试")
        data=Progress(host,"导出工程归档",lambda stop,progress:
                      export_archive(project,path,records=full,cancelled=stop,progress=progress)).run()
        host.log(f"已导出工程归档 · {len(data['files'])} 个文件 · {path}")
        host.statusBar().showMessage(f"工程归档已保存到 {path}",8000)
        return path
    except InterruptedError:
        host.statusBar().showMessage("已取消工程归档",4000)


def import_dialog(host):
    path,_=W.QFileDialog.getOpenFileName(host,"选择 ArmStudio 工程归档","","ArmStudio 工程归档 (*.zip)")
    if not path:
        return
    try:
        info=Progress(host,"读取归档清单",lambda stop,_:inspect_archive(path)).run()
        size=size_label(sum(row["bytes"] for row in info["files"]))
        folder=W.QFileDialog.getExistingDirectory(host,f"选择空目录恢复 {info['name']}（{size}）",
                  C.QStandardPaths.writableLocation(C.QStandardPaths.StandardLocation.DocumentsLocation))
        if not folder:
            return
        dest=Path(folder).resolve()
        if dest.is_relative_to(host.project.root) or host.project.root.is_relative_to(dest):
            raise ValueError("恢复目录与当前打开的工程目录须互不包含")
        def prepare(stop,progress):
            stage=stage_import(path,dest,cancelled=stop,progress=progress)
            session=None
            try:
                if stage.manifest!=info:
                    raise ValueError("归档文件在选择目录期间发生变化，请重新打开")
                session=Session(stage.project)
                if stop():
                    raise InterruptedError()
                return stage,session
            except BaseException:
                if session:
                    session.close()
                stage.close()
                raise
        stage,session=Progress(host,"校验归档并载入模型",prepare).run()
        try:
            if not host._close_tools():
                host.statusBar().showMessage("已取消切换，目标目录保留原样",5000)
                return
            project=stage.publish()
            host._switch(project,session)
            session=None
            host.log(f"已从归档恢复工程 · {project.root}")
            return project
        finally:
            if session:
                session.close()
            stage.close()
    except InterruptedError:
        host.statusBar().showMessage("已取消恢复工程",5000)
