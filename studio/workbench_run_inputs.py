"""Inspect explicit input versions. No executable formats are loaded or interpreted."""
from hashlib import sha256
from codecs import getincrementaldecoder
from pathlib import Path
from PySide6 import QtWidgets as W

from .project import atomic_write,local_file
from .run_inputs import SCHEMA,bounded_read,name_of,read_version
from .workbench_project_archive import Progress


class RunInputsDialog(W.QDialog):
    def __init__(self,parent,log,root,rows,schema):
        super().__init__(parent)
        self.log,self.root=Path(log),Path(root)
        self.setWindowTitle("本次运行读取的工程输入")
        self.resize(740,395)
        self.files=W.QComboBox()
        versions={}
        for row in rows:
            key=(row.get("path"),row.get("sha256"))
            if key not in versions:
                versions[key]=row
                self.files.addItem(f"{key[0]}   ·   {str(key[1])[:12]}   ·   首见 {row['t']:.4f} s",row)
        self.info=W.QLabel()
        self.info.setWordWrap(True)
        self.preview=W.QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.verify=W.QPushButton("核验并预览此版本")
        self.compare=W.QPushButton("与当前工程同路径文件比较")
        self.export=W.QPushButton("导出此版本…")
        layout=W.QVBoxLayout(self)
        layout.addWidget(self.files)
        layout.addWidget(self.info)
        layout.addWidget(self.preview,1)
        row=W.QHBoxLayout()
        layout.addLayout(row)
        for w in (self.verify,self.compare,self.export):
            row.addWidget(w)
            w.setEnabled(bool(rows))
        self.verify.clicked.connect(self.show_version)
        self.compare.clicked.connect(self.compare_current)
        self.export.clicked.connect(self.save_version)
        self.files.currentIndexChanged.connect(self.changed)
        if rows:
            self.changed()
        else:
            self.info.setText("脚本未通过 arm.read_input 登记数据文件。" if schema==SCHEMA else
                              "此旧运行没有显式输入清单，无法据此确定历史外部文件。")

    def changed(self):
        row=self.files.currentData()
        self.preview.clear()
        self.info.setText(f"归档声明 {row.get('bytes')} 字节   ·   SHA-256 {row.get('sha256')}")

    def job(self,title,fn):
        try:
            return Progress(self,title,lambda stop,update:fn(stop)).run()
        except (OSError,ValueError,KeyError,TypeError) as exc:
            self.info.setText(str(exc))
            return None

    def show_version(self):
        row=self.files.currentData()
        raw=self.job("校验输入附件",lambda stop:read_version(self.log,row,stop))
        if raw is not None:
            self.info.setText(f"已核验 {len(raw):,} 字节   ·   SHA-256 {row['sha256']}")
            prefix=raw[:2048]
            try:
                text=getincrementaldecoder("utf-8-sig")().decode(prefix,final=len(prefix)==len(raw))
                if any(ord(c)<32 and c not in "\r\n\t" for c in text):
                    raise ValueError()
            except (ValueError,UnicodeError):
                text=raw[:128].hex(" ")
            self.preview.setPlainText(text)

    def compare_current(self):
        row=self.files.currentData()
        def compare(stop):
            historic=read_version(self.log,row,stop)
            raw=bounded_read(local_file(self.root,name_of(row["path"])),stop)
            return ("两份文件的原始字节完全一致。" if raw==historic else
                    f"原始字节不同。当前文件 {len(raw):,} 字节，SHA-256 {sha256(raw).hexdigest()}")
        text=self.job("比较当前工程文件",compare)
        if text is not None:
            self.info.setText(text)

    def save_version(self):
        row=self.files.currentData()
        file,_=W.QFileDialog.getSaveFileName(self,"导出此输入版本",Path(row["path"]).name)
        if not file:
            return
        target=Path(file).resolve()
        if target.is_relative_to(self.log.parent.resolve()):
            self.info.setText("请选择运行记录目录之外的导出位置")
            return
        raw=self.job("校验待导出的输入附件",lambda stop:read_version(self.log,row,stop))
        if raw is not None:
            try:
                atomic_write(target,raw)
                self.info.setText(f"已导出 {len(raw):,} 字节到 {target}")
            except OSError as exc:
                self.info.setText(str(exc))
