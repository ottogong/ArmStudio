"""在归档 JSONL 中按需查看与导出脚本控制台。索引只保留匹配项的文件偏移。"""
from array import array
from functools import lru_cache
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event

from PySide6 import QtCore as C, QtWidgets as W


STREAMS={"stdout":"stdout","stderr":"stderr","legacy":"旧记录"}


def output_rows(path,stream="",needle="",cancelled=None):
    with Path(path).open("rb") as file:
        needle=needle.casefold()
        while True:
            if cancelled is not None and cancelled.is_set():
                raise InterruptedError("已取消")
            offset=file.tell()
            line=file.readline()
            if not line:
                return
            if not line.strip():
                continue
            record=json.loads(line)
            if record.get("event")!="output":
                continue
            source=record.get("stream","legacy")
            text=record["text"]
            if (not stream or source==stream) and (not needle or needle in text.casefold()):
                yield offset,record


def export_output(log,destination,stream="",cancelled=None):
    destination=Path(destination)
    if destination.resolve()==Path(log).resolve():
        raise ValueError("请选择新的文本文件，原始运行记录仍需用于回放")
    temp=None
    try:
        with NamedTemporaryFile(dir=destination.parent,prefix=".console-",suffix=".tmp",delete=False) as file:
            temp=Path(file.name)
            for _,record in output_rows(log,stream,cancelled=cancelled):
                data=record["text"]+record.get("end","\n")
                file.write(data.encode("utf8","backslashreplace"))
        if cancelled is not None and cancelled.is_set():
            raise InterruptedError("已取消")
        os.replace(temp,destination)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


class OutputTask(C.QThread):
    def __init__(self,parent,path,stream,needle="",destination=None):
        super().__init__(parent)
        self.path,self.stream,self.needle=path,stream,needle
        self.destination=destination
        self.offsets=array("Q")
        self.cancelled=Event()
        self.error=""
        self.legacy=False

    def run(self):
        try:
            if self.destination is not None:
                export_output(self.path,self.destination,self.stream,self.cancelled)
            else:
                for offset,record in output_rows(self.path,self.stream,self.needle,self.cancelled):
                    self.offsets.append(offset)
                    self.legacy|="end" not in record
        except InterruptedError:
            pass
        except (OSError,UnicodeError,ValueError,KeyError,TypeError) as exc:
            self.error=str(exc)


class OutputModel(C.QAbstractTableModel):
    def __init__(self,path,parent):
        super().__init__(parent)
        self.path=path
        self.offsets=array("Q")
        # A table may repaint the same visible row for multiple columns and roles.
        self.read=lru_cache(maxsize=200)(self._read)

    def _read(self,offset):
        with self.path.open("rb") as file:
            file.seek(offset)
            return json.loads(file.readline())

    def reset_offsets(self,offsets):
        self.beginResetModel()
        self.read.cache_clear()
        self.offsets=offsets
        self.endResetModel()

    def rowCount(self,parent=C.QModelIndex()):
        return 0 if parent.isValid() else len(self.offsets)

    def columnCount(self,parent=C.QModelIndex()):
        return 0 if parent.isValid() else 4

    def headerData(self,col,orientation,role):
        if orientation==C.Qt.Orientation.Horizontal and role==C.Qt.ItemDataRole.DisplayRole:
            return ("仿真秒","来源","文本","结尾")[col]

    def data(self,index,role):
        if not index.isValid() or role not in (C.Qt.ItemDataRole.DisplayRole,C.Qt.ItemDataRole.ToolTipRole):
            return None
        try:
            r=self.read(self.offsets[index.row()])
            return (f"{r['t']:.6f}",STREAMS.get(r.get("stream","legacy"),"未知"),r["text"],
                    {"\n":"换行","":"无换行"}.get(r.get("end"),"未记录"))[index.column()]
        except (OSError,KeyError,TypeError,ValueError,IndexError):
            return "读取失败"


class Transcript(W.QDialog):
    def __init__(self,owner):
        super().__init__(owner)
        self.path=Path(owner.path)
        self.reader=self.writer=None
        self.setWindowTitle("完整脚本控制台")
        size=self.screen().availableGeometry()
        self.resize(min(820,size.width()-32),min(535,size.height()-50))
        layout=W.QVBoxLayout(self)
        row=W.QHBoxLayout()
        self.stream=W.QComboBox()
        self.stream.addItem("全部来源","")
        for key,label in STREAMS.items():
            self.stream.addItem(label,key)
        self.needle=W.QLineEdit()
        self.needle.setClearButtonEnabled(True)
        self.needle.setPlaceholderText("在全部输出片段中查找文字")
        row.addWidget(self.stream)
        row.addWidget(self.needle,1)
        layout.addLayout(row)
        self.model=OutputModel(self.path,self)
        self.table=W.QTableView()
        self.table.setModel(self.model)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setColumnWidth(0,95)
        self.table.setColumnWidth(1,80)
        self.table.setColumnWidth(3,74)
        self.table.horizontalHeader().setSectionResizeMode(2,W.QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table,1)
        footer=W.QHBoxLayout()
        self.status=W.QLabel()
        self.status.setWordWrap(True)
        footer.addWidget(self.status,1)
        self.save=W.QPushButton("导出所选来源的全部文本…")
        footer.addWidget(self.save)
        layout.addLayout(footer)
        self.delay=C.QTimer(self,interval=170,singleShot=True)
        self.delay.timeout.connect(self.index_output)
        self.stream.currentIndexChanged.connect(self.reselect)
        self.needle.textChanged.connect(self.reselect)
        self.save.clicked.connect(self.export)
        self.index_output()

    def reselect(self,*_):
        if self.reader:
            self.reader.cancelled.set()
        self.delay.start()

    def index_output(self):
        if self.reader is not None:
            self.reader.cancelled.set()
            return
        self.status.setText("正在检索…")
        self.reader=OutputTask(self,self.path,self.stream.currentData(),self.needle.text())
        self.reader.finished.connect(self.index_ready)
        self.reader.start()

    def index_ready(self):
        task,self.reader=self.reader,None
        if task is None:
            return
        if task.cancelled.is_set():
            if self.isVisible() and not self.delay.isActive():
                self.index_output()
        else:
            self.model.reset_offsets(task.offsets)
            note="。旧记录按片段补换行" if task.legacy else ""
            self.status.setText(task.error or f"{len(task.offsets):,} 个片段{note}")
        task.deleteLater()

    def export(self):
        stream=self.stream.currentData()
        dest,_=W.QFileDialog.getSaveFileName(self,"导出所选来源的全部文本",
                    str(self.path.with_suffix(f".{stream or 'console'}.txt")),"文本 (*.txt)")
        if dest:
            self.save.setEnabled(False)
            self.writer=OutputTask(self,self.path,stream,destination=dest)
            self.writer.finished.connect(self.written)
            self.writer.start()

    def written(self):
        task,self.writer=self.writer,None
        if task is not None:
            self.status.setText(task.error or ("已取消" if task.cancelled.is_set() else f"已保存 {task.destination}"))
            task.deleteLater()
        self.save.setEnabled(True)

    def closeEvent(self,event):
        self.delay.stop()
        for task in (self.reader,self.writer):
            if task:
                task.cancelled.set()
                if not task.wait(1500):
                    event.ignore()
                    return
        super().closeEvent(event)
