"""随运行记录保存读得的组件版本。归档只含可迁移字段。"""
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import platform
import sys


PACKAGES = {"MuJoCo":"mujoco","NumPy":"numpy","OpenCV":"opencv-python-headless",
            "Qt for Python":"PySide6_Essentials","STEP 内核绑定":"cadquery-ocp-novtk"}
COMPONENTS = {"Python":"python","平台":"platform","ArmStudio 发行提交":"build",**PACKAGES}


@lru_cache(maxsize=1)
def current():
    root = Path(__file__).resolve().parents[1]
    values = {"python":f"{sys.implementation.name} {platform.python_version()}",
              "platform":f"{platform.system()} {platform.machine()}"}
    manifest = root/"portable-manifest.json"
    if manifest.is_file():
        try:
            commit=json.loads(manifest.read_bytes()).get("application_git_commit")
            values["build"]=commit if isinstance(commit,str) else "无提交信息"
        except (OSError, ValueError, AttributeError):
            values["build"]="发行清单无法读取"
    else:
        values["build"]="源码工作区"
    for key in PACKAGES.values():
        try:
            # MuJoCo 4's core wheel supplies the actual solver, including in
            # compute-only environments where the desktop metapackage is absent.
            if key=="mujoco":
                try:
                    values[key]=version("mujoco-core")
                    continue
                except PackageNotFoundError:
                    pass
            values[key]=version(key) or "缺少版本号"
        except PackageNotFoundError:
            values[key]="未安装"
    return values


def show_dialog(parent, archived=None, *, history=False):
    from PySide6 import QtCore as C, QtWidgets as W
    dialog=W.QDialog(parent)
    dialog.setAttribute(C.Qt.WidgetAttribute.WA_DeleteOnClose)
    dialog.setWindowTitle("运行环境对照" if history else "当前 Python 运行环境")
    dialog.resize(700 if history else 520,385)
    layout=W.QVBoxLayout(dialog)
    path=W.QLineEdit(sys.executable)
    path.setReadOnly(True)
    form=W.QFormLayout()
    form.addRow("本机解释器",path)
    layout.addLayout(form)
    has_versions=isinstance(archived,dict)
    headers=["组件","本机"]+(["记录当时"] if history else [])
    table=W.QTableWidget(len(COMPONENTS),len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
    table.horizontalHeader().setSectionResizeMode(0,W.QHeaderView.ResizeToContents)
    for column in range(1,len(headers)):
        table.horizontalHeader().setSectionResizeMode(column,W.QHeaderView.Stretch)
    values=current()
    for index,(label,key) in enumerate(COMPONENTS.items()):
        row=[label,values[key]]
        if history:
            saved=archived.get(key) if has_versions else None
            row.append(saved if isinstance(saved,str) else "未记录")
        for column,value in enumerate(row):
            item=W.QTableWidgetItem(value)
            item.setToolTip(value)
            if history and column==2 and value not in ("未记录",row[1]):
                font=item.font()
                font.setBold(True)
                item.setFont(font)
            table.setItem(index,column,item)
    layout.addWidget(table)
    if history and not has_versions:
        layout.addWidget(W.QLabel("这份记录没有保存运行环境。"))
    buttons=W.QDialogButtonBox(W.QDialogButtonBox.Close)
    buttons.rejected.connect(dialog.close)
    layout.addWidget(buttons)
    dialog.show()
    return dialog
