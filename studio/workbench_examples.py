"""A relocatable gallery of the bundled projects, scripts and desktop tools."""
import json
from itertools import count
from pathlib import Path, PureWindowsPath
import xml.etree.ElementTree as ET

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .control import Session
from . import example_import
from .example_workspace import copy_template, ensure_example_workspace, workspace_file
from .project import Project
from .robot import describe, read_robot

ROOT=Path(__file__).resolve().parents[1]
TOOLS={"instruments":"相机与传感器","runs":"运行分析","planning":"路径试算","vision":"视觉实验室",
       "replay":"三维回放","arduino":"Arduino 工作台","gamepad":"手柄控制"}
KINDS={"block":"方块","obstacle":"障碍","table":"桌面","target":"目标区"}
TASKS = {"bench":("写自己的 Python","我的 Python 实验"),
         "v1":("一代手柄试车","我的 B125 手柄实验"),
         "vision":("三色桌视觉","我的视觉实验"),
         "vision_target":("棋盘选点与路径试算","我的棋盘选点实验"),
         "r2":("Arm500 R2","我的 R2 实验"),
         "v2_j1_j2":("V2 双轴裸臂","我的 V2 双轴实验"),
         "slides":("双滑台绕障","我的路径实验"),
         "pose_stage":("七轴工具位姿台","我的工具位姿实验"),
         "blank":("空工程","我的机械臂工程")}


def experiment_folder(parent,name):
    if (not name or name in (".","..") or name[-1] in " ."
            or any(c in '<>:"/\\|?*' or ord(c)<32 for c in name)
            or PureWindowsPath(name).is_reserved()):
        raise ValueError("请输入有效的实验目录名称")
    dest=Path(parent).resolve()/name
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise ValueError(f"已有同名文件或非空目录：{dest}。请更换实验名称。")
    return dest


def personal_script(project):
    folder=project.root/"scripts"
    folder.mkdir(exist_ok=True)
    for i in count(1):
        path=folder/("my_experiment.py" if i==1 else f"my_experiment_{i}.py")
        try:
            stream=path.open("x",encoding="utf8")
        except FileExistsError:
            continue
        with stream:
            stream.write('joints = arm.joints()\nprint("工程关节", list(joints))\n'
                         'print("末端 XYZ（m）", arm.pose()["pos"])\n')
        rel=path.relative_to(project.root).as_posix()
        project.data["scripts"].insert(0,rel)
        return rel


def _relative(base,relative):
    ref=Path(relative)
    target=(base/ref).resolve()
    if ref.is_absolute() or ref.drive or not target.is_relative_to(base.resolve()):
        raise ValueError(f"示例清单路径须位于安装目录内：{relative}")
    return target


def load_catalog(root=ROOT):
    root=Path(root).resolve()
    path=root/"assets/examples/catalog.json"
    data=json.loads(path.read_text(encoding="utf-8-sig"))
    if data.get("version")!=1 or not data.get("examples"):
        raise ValueError("示例清单版本不受支持或没有工程")
    entries=[]
    for e in data["examples"]:
        entries.append(dict(e,file=_relative(root,e["project"]),image=_relative(path.parent,e["preview"])))
    return entries


class ScenePreview(W.QWidget):
    empty_text="场景预览未安装"

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(128)
        self.setMaximumHeight(280)
        self.setSizePolicy(W.QSizePolicy.Policy.Expanding,W.QSizePolicy.Policy.Expanding)
        self.frame=G.QPixmap()

    def paintEvent(self,event):
        p=G.QPainter(self)
        p.fillRect(self.rect(),G.QColor("#222e39"))
        if self.frame.isNull():
            p.setPen(G.QColor("#e1e8ea"))
            p.drawText(self.rect(),C.Qt.AlignmentFlag.AlignCenter,self.empty_text)
            return
        size=self.frame.size().scaled(self.size(),C.Qt.AspectRatioMode.KeepAspectRatio)
        area=C.QRect(C.QPoint(),size)
        area.moveCenter(self.rect().center())
        p.setRenderHint(G.QPainter.RenderHint.SmoothPixmapTransform)
        p.drawPixmap(area,self.frame)


class ExamplesDialog(W.QDialog):
    def __init__(self,host,root=ROOT,personal=False):
        super().__init__(host)
        self.host=host
        self.install=Path(root).resolve()
        self.entries=load_catalog(root)
        self.personal=personal
        if personal:
            order=list(TASKS)
            self.entries.sort(key=lambda e:order.index(e["id"]) if e["id"] in TASKS else len(order))
            self.entries.append(dict(id="blank",title="空工程",image=None,
                                summary="从固定底座和基础桌面场景开始，可通过模型菜单导入自己的机器人。"))
        self.copies=host.__dict__.setdefault("_example_copies",{})
        self.project=None
        self.setWindowTitle(("新建实验" if personal else "示例工程")+" · ArmStudio")
        self.setObjectName("exampleLibrary")
        area=host.screen().availableGeometry()
        self.resize(min(870,max(300,area.width()-35)),min(650,max(250,area.height()-65)))
        self.setSizeGripEnabled(True)
        layout=W.QVBoxLayout(self)
        self.compact=W.QComboBox()
        self.compact.setObjectName("exampleSelect")
        titles=[TASKS.get(e["id"],(e["title"],))[0] if personal else e["title"] for e in self.entries]
        self.compact.addItems(titles)
        self.compact.setAccessibleName("实验类型" if personal else "示例工程")
        layout.addWidget(self.compact)
        content=W.QHBoxLayout()
        self.nav=W.QListWidget()
        self.nav.setObjectName("exampleList")
        self.nav.setIconSize(C.QSize(70,43))
        self.nav.setMinimumWidth(168)
        self.nav.setMaximumWidth(215)
        self.nav.setHorizontalScrollBarPolicy(C.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for e,title in zip(self.entries,titles):
            icon=G.QIcon(str(e["image"])) if e["image"] else G.QIcon()
            item=W.QListWidgetItem(icon,title)
            item.setSizeHint(C.QSize(175,56))
            self.nav.addItem(item)
        content.addWidget(self.nav,1)
        self.scroll=W.QScrollArea()
        self.scroll.setObjectName("exampleDetails")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(W.QFrame.Shape.NoFrame)
        content.addWidget(self.scroll,3)
        details=W.QWidget()
        self.scroll.setWidget(details)
        info=W.QVBoxLayout(details)
        info.setContentsMargins(4,0,5,4)
        self.name=self._label()
        font=self.name.font()
        font.setPointSizeF(font.pointSizeF()*1.42)
        font.setBold(True)
        self.name.setFont(font)
        title_row=W.QHBoxLayout()
        title_row.addWidget(self.name,1)
        self.movies=self._button("观看操作短片…","exampleTutorials",lambda:host.show_tool("tutorials"))
        self.movies.setAutoDefault(False)
        title_row.addWidget(self.movies)
        info.addLayout(title_row)
        self.summary=self._label()
        info.addWidget(self.summary)
        self.preview=ScenePreview()
        self.preview.setObjectName("examplePreview")
        self.preview.setToolTip("内置工程初始姿态 · MuJoCo 实际渲染")
        info.addWidget(self.preview,2)
        self.model=self._label()
        self.model.setObjectName("exampleModel")
        self.objects=self._label()
        self.objects.setObjectName("exampleObjects")
        info.addWidget(self.model)
        info.addWidget(self.objects)
        first=self.first=W.QLabel("先做这个实验")
        font=first.font()
        font.setBold(True)
        first.setFont(font)
        info.addWidget(first)
        self.guide=self._label()
        info.addWidget(self.guide)
        info.addWidget(W.QLabel("打开后进入"))
        self.experiment=W.QComboBox()
        self.experiment.setObjectName("exampleExperiment")
        self.experiment.setMinimumContentsLength(14)
        self.experiment.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        info.addWidget(self.experiment)
        self.add_experiment=self._button("将所选实验加入当前工程…","exampleAddExperiment",self.import_selected)
        info.addWidget(self.add_experiment)
        self.experiment.currentIndexChanged.connect(self.sync_import)
        self.experiment.currentIndexChanged.connect(self.practice_guide)
        info.addStretch()
        layout.addLayout(content,1)
        self.project_name=W.QLineEdit(self)
        self.project_name.setVisible(personal)
        self.project_name.setObjectName("experimentName")
        if personal:
            name_row=W.QHBoxLayout()
            name_label=W.QLabel("实验名称(&N)")
            name_label.setBuddy(self.project_name)
            name_row.addWidget(name_label)
            name_row.addWidget(self.project_name,1)
            layout.addLayout(name_row)
            path_row=W.QHBoxLayout()
            path_label=W.QLabel("存放位置(&L)")
            self.parent_path=W.QLineEdit(str(getattr(host,"_experiment_parent",
                C.QStandardPaths.writableLocation(C.QStandardPaths.StandardLocation.DocumentsLocation))))
            self.parent_path.setObjectName("experimentLocation")
            path_label.setBuddy(self.parent_path)
            path_row.addWidget(path_label)
            path_row.addWidget(self.parent_path,1)
            path_row.addWidget(self._button("浏览…","experimentBrowse",self.browse_parent))
            layout.addLayout(path_row)
            self.project_name.textChanged.connect(self.sync_current)
            self.parent_path.textChanged.connect(self.sync_current)
        self.status=self._label()
        self.status.setObjectName("exampleStatus")
        self.status.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Preferred)
        layout.addWidget(self.status)
        self.bar=W.QBoxLayout(W.QBoxLayout.Direction.LeftToRight)
        self.current=self._button("在当前工程中进入","exampleCurrent",lambda:self.enter("current"))
        self.original=self._button("打开我的示例","exampleOriginal",lambda:self.enter("original"))
        self.clone=self._button("创建并打开(&C)" if personal else "复制到空目录并打开…","exampleCopy",self.choose_copy)
        self.clone.setShortcut("Alt+C")
        self.clone.setToolTip("创建并打开（Alt+C）" if personal else "选择保存位置（Alt+C）")
        for b in (self.current,self.original,self.clone):
            self.bar.addWidget(b)
        layout.addLayout(self.bar)
        self.clone.setDefault(True)
        self.nav.currentRowChanged.connect(self.select)
        self.compact.currentIndexChanged.connect(self.select)
        self.select(0)
        self.host.installEventFilter(self)

    @staticmethod
    def _label():
        label=W.QLabel()
        label.setWordWrap(True)
        label.setTextFormat(C.Qt.TextFormat.PlainText)
        label.setMinimumWidth(0)
        return label

    def _button(self,text,name,action):
        b=W.QPushButton(text)
        b.setObjectName(name)
        b.clicked.connect(action)
        return b

    def eventFilter(self,watched,event):
        if watched is self.host and event.type()==C.QEvent.Type.Hide:
            self.hide()
        return super().eventFilter(watched,event)

    def resizeEvent(self,event):
        narrow=self.width()<670
        focus=self.nav.hasFocus() or self.compact.hasFocus()
        self.nav.setVisible(not narrow)
        self.compact.setVisible(narrow)
        self.name.setVisible(not narrow)
        self.bar.setDirection(W.QBoxLayout.Direction.TopToBottom if self.width()<470
                              else W.QBoxLayout.Direction.LeftToRight)
        if focus:
            (self.compact if narrow else self.nav).setFocus()
        super().resizeEvent(event)

    def _is_current(self):
        root=self.host.project.root
        return self.project and (root==self.personal_root() or self.copies.get(root)==self.entry["id"])

    def personal_root(self):
        return workspace_file(self.entry["file"],self.host.recent.profile,install=self.install).parent

    def feedback(self,text):
        self.status.setText(text)
        self.status.setToolTip(text)
        self.status.setVisible(bool(text))

    def suggest_name(self):
        if not self.personal or self.project_name.isModified():
            return
        base=TASKS.get(self.entry["id"],("", "我的实验"))[1]
        selected=self.experiment.currentData()
        if self.entry["id"]=="v2_j1_j2" and selected and selected[0]=="practice":
            from .v2_practice import PRACTICES
            base="V2 "+PRACTICES[selected[1]][0]
        parent=Path(self.parent_path.text()).expanduser()
        name=base
        for i in count(2):
            if not parent.is_absolute() or not (parent/name).exists():
                break
            name=f"{base} {i}"
        self.project_name.setText(name)

    def practice_guide(self):
        if not self.personal or self.entry["id"]!="v2_j1_j2":
            return
        choice=self.experiment.currentData()
        if choice and choice[0]=="practice":
            from .v2_practice import PRACTICES
            self.guide.setText(PRACTICES[choice[1]][1]+"  原工程保持不变。")
        else:
            self.guide.setText(self.entry.get("guide",""))
        self.suggest_name()

    def sync_current(self,*_):
        self.sync_import()
        if self.personal:
            self.current.hide()
            self.original.hide()
            self.feedback("")
            return
        owned=bool(self._is_current())
        self.current.setVisible(bool(owned and self.host.project.root!=self.personal_root()))
        if self.project is None:
            return
        self.original.setText("进入我的示例" if self.host.project.root==self.personal_root() else "打开我的示例")
        self.original.setToolTip(str(self.personal_root()))
        self.feedback(f"当前工程 · {self.host.project.root}" if owned else f"我的示例将保存在 {self.personal_root()}")

    def sync_import(self):
        selected=self.experiment.currentData()
        enabled=not self.personal and selected and selected[0]=="script" and selected[1] in self.entry.get("installable",{})
        self.add_experiment.setVisible(bool(enabled))

    def import_selected(self):
        selected=self.experiment.currentData()
        if self.personal or self.project is None or not selected or selected[0]!="script":
            return
        script=selected[1]
        requirements=self.entry.get("installable",{}).get(script)
        if requirements is None:
            return
        target=self.host.project
        try:
            plan=example_import.preview(self.project,target,script,requirements,self.host.session,self.install)
            lines=[f"{item.rel}  ·  {item.status}" for item in plan.entries]
            if requirements.get("setup"):
                lines.append(requirements["setup"])
            if plan.register:
                lines.append("将此脚本登记到当前工程的脚本列表。")
            if plan.entries[0].status==example_import.CONFLICT:
                lines.append("同名个人脚本将保留其内容和登记状态。")
            if any(item.status==example_import.CONFLICT for item in plan.entries[1:]):
                lines.append("模板脚本读取工程中现有的数据，运行前可先检查其内容及单位。")
            changed=plan.register or any(item.status==example_import.ADD for item in plan.entries)
            dialog=W.QMessageBox(self)
            dialog.setWindowTitle("添加示例实验")
            dialog.setTextFormat(C.Qt.TextFormat.PlainText)
            dialog.setText(f"当前工程 · {target.root}")
            dialog.setInformativeText("\n".join(lines))
            if not changed:
                dialog.setStandardButtons(W.QMessageBox.StandardButton.Close)
                dialog.exec()
                return
            apply=dialog.addButton("添加以上缺少的项目",W.QMessageBox.ButtonRole.AcceptRole)
            cancel=dialog.addButton(W.QMessageBox.StandardButton.Cancel)
            dialog.setDefaultButton(cancel)
            dialog.exec()
            if dialog.clickedButton()!=apply:
                return
            if target is not self.host.project:
                raise ValueError("当前工程已切换，请重新选择实验。")
            example_import.install_experiment(self.project,target,script,requirements,self.host.session,self.install,plan)
            self.host._populate_scripts(self.host.scripts.currentData())
            editor=self.host.workbenches.get("editor")
            if editor is not None:
                editor.project_sources.refresh()
            self.feedback("已处理当前工程的实验文件。"+"  /  ".join(lines))
        except (OSError,ValueError,RuntimeError,KeyError) as exc:
            self.feedback(str(exc))

    def select(self,index):
        if not 0<=index<len(self.entries):
            return
        with C.QSignalBlocker(self.compact),C.QSignalBlocker(self.nav):
            self.nav.setCurrentRow(index)
            self.compact.setCurrentIndex(index)
        e=self.entry=self.entries[index]
        self.movies.setVisible(e["id"]=="v2_j1_j2")
        name=TASKS.get(e["id"],(e["title"],))[0]
        self.name.setText(name if self.personal else e["title"])
        self.suggest_name()
        self.summary.setText(e["summary"])
        self.guide.setText(e.get("guide",""))
        self.first.setVisible(not self.personal and e["id"]!="blank")
        self.guide.setVisible(e["id"]!="blank")
        self.preview.setVisible(e["image"] is not None)
        self.preview.frame=G.QPixmap(str(e["image"])) if e["image"] else G.QPixmap()
        self.preview.update()
        self.experiment.clear()
        self.project=None
        self.model.clear()
        self.objects.clear()
        if e["id"]=="blank":
            self.experiment.addItem("工程工作区",("workspace",""))
            if e["id"]=="v2_j1_j2":
                self.experiment.addItem("双轴构型空间 · J1/J2 与端面圆弧",("tool","cspace"))
            self.experiment.setEnabled(False)
            self.model.setText("机器人   固定底座")
            self.objects.setText("场景   桌面、方块、目标区")
            self.clone.setEnabled(True)
            self.sync_current()
            return
        error=""
        try:
            self.project=p=Project.open(e["file"])
            joints=describe(p)["joints"]
            followers={item.get("joint1") for item in ET.fromstring(read_robot(p)).findall("equality/joint")}
            words=[]
            for j in joints:
                kind="移动" if j["kind"]=="slide" else "旋转"
                if j["name"] in followers:
                    kind+="，从动"
                words.append(f"{j['name']}（{kind}）")
            self.model.setText("关节   "+("、".join(words) if words else "固定视觉台架"))
            self.objects.setText("场景   "+"、".join(f"{o['name']}（{KINDS[o['kind']]}）" for o in p.data["scene"]))
            self.experiment.addItem("工程工作区",("workspace",""))
            if self.personal:
                self.experiment.addItem("新建个人 Python 脚本",("fresh",""))
                if e["id"]=="v2_j1_j2":
                    from .v2_practice import PRACTICES
                    for key,(title,_) in PRACTICES.items():
                        self.experiment.addItem("练习 · "+title,("practice",key))
            for script in p.data["scripts"]:
                self.experiment.addItem("编辑脚本 · "+e["scripts"].get(script,Path(script).stem),("script",script))
            for tool in e["tools"]:
                self.experiment.addItem("工具 · "+TOOLS[tool],("tool",tool))
            kind,value=next(iter(e["first"].items()))
            if self.personal and e["id"]=="bench":
                kind,value="fresh",""
                self.guide.setText("打开新工程中的个人脚本，按 F5 读取台架的关节和末端位置。")
            elif self.personal and e["id"]=="vision":
                kind,value="tool","instruments"
                self.guide.setText("从虚拟仪器查看俯视相机的彩色图与深度图。工程内还带有桌码与方块定位脚本。")
            default=next((i for i in range(self.experiment.count()) if tuple(self.experiment.itemData(i))==(kind,value)),0)
            self.experiment.setCurrentIndex(default)
        except (KeyError,ValueError,OSError,ET.ParseError) as exc:
            self.project=None
            error=f"无法读取此示例 · {exc}"
        self.original.setEnabled(self.project is not None)
        self.clone.setEnabled(self.project is not None)
        self.experiment.setEnabled(self.project is not None)
        self.sync_current()
        if error:
            self.feedback(error)
        self.scroll.verticalScrollBar().setValue(0)

    def browse_parent(self):
        folder=W.QFileDialog.getExistingDirectory(self,"选择存放实验的父目录",self.parent_path.text())
        if folder:
            self.parent_path.setText(folder)

    def choose_copy(self):
        if self.personal:
            try:
                parent=Path(self.parent_path.text()).expanduser()
                if not parent.is_absolute() or not parent.is_dir():
                    raise ValueError("存放位置需要现有目录的完整路径，可点击“浏览”选择。")
                dest=experiment_folder(parent,self.project_name.text())
                self.enter("personal",dest)
            except (ValueError,OSError) as exc:
                self.feedback(str(exc))
            return
        location=C.QStandardPaths.writableLocation(C.QStandardPaths.StandardLocation.DocumentsLocation)
        folder=W.QFileDialog.getExistingDirectory(self,"选择或新建空目录",location)
        if folder:
            self.enter("copy",folder)

    def _activate(self,target):
        kind,value=target
        if kind=="practice":
            from .v2_practice import activate
            activate(self.host,value)
            return True
        if kind=="workspace":
            return True
        if kind=="tool":
            if value=="cspace":
                self.host.workspace.select("observe")
                self.host.show_tool(value).example()
            else:
                self.host.show_tool(value)
            return True
        if value not in self.host.project.data["scripts"]:
            if value in self.entry.get("installable",{}):
                raise ValueError("这份工程还没有所选脚本。点“将所选实验加入当前工程…”可查看脚本和配套输入。")
            raise ValueError("这份个人工程没有所选脚本。可选择其他脚本，或从当前模板复制一份新工程。")
        previous=self.host.scripts.currentData()
        self.host._populate_scripts(value)
        editor=self.host.show_tool("editor")
        if editor.path!=(self.host.project.root/value).resolve():
            self.host._populate_scripts(previous)
            return False
        return True

    def enter(self,mode,folder=None):
        blank=self.personal and self.entry["id"]=="blank"
        if (self.project is None and not blank) or not self.experiment.currentData():
            return
        target=tuple(self.experiment.currentData())
        try:
            if mode=="current":
                if not self._is_current():
                    raise ValueError("当前主窗口已切换工程，请重新选择")
            elif mode in ("copy","personal") or self.host.project.root!=self.personal_root():
                if mode in ("copy","personal"):
                    dest=Path(folder).resolve()
                    if not blank and (dest==self.project.root or dest.is_relative_to(self.project.root) or self.project.root.is_relative_to(dest)):
                        raise ValueError("副本与示例原工程目录须互不包含")
                    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
                        raise ValueError("复制需要空目录，所选目录已含文件")
                if not self.host._close_tools():
                    self.show()
                    self.raise_()
                    self.activateWindow()
                    self.clone.setFocus()
                    self.feedback("已取消切换工程")
                    return
                # Saving an existing editor during _close_tools can update scripts or the source manifest.
                if blank:
                    project=Project.create(dest)
                else:
                    if mode=="personal":
                        def prepare(clone):
                            nonlocal target
                            clone.data["name"]=dest.name
                            if target[0]=="fresh":
                                target=("script",personal_script(clone))
                            elif target[0]=="practice":
                                from .v2_practice import prepare
                                prepare(clone,target[1])
                        project=copy_template(self.entry["file"],dest,prepare=prepare)
                    elif mode=="copy":
                        project=copy_template(self.entry["file"],dest)
                    else:
                        work=ensure_example_workspace(self.entry["file"],self.host.recent.profile,install=self.install)
                        project=Project.open(work)
                session=Session(project)
                if mode=="personal" and target[0]!="script":
                    self.host.workspace.select("observe" if target==("tool","instruments") else "control")
                self.host._switch(project,session)
                if mode=="personal":
                    self.host._experiment_parent=dest.parent
                if mode in ("copy","personal") and not blank:
                    self.copies[project.root]=self.entry["id"]
            if mode=="personal" and target[0]=="script":
                self.host.workspace.select("program")
            if not self._activate(target):
                self.feedback("编辑器保留了原来的文件")
                return
            if mode=="personal":
                self.project_name.setModified(False)
            self.hide()
            if target[0]=="workspace":
                self.host.raise_()
                self.host.activateWindow()
        except (OSError,ValueError,RuntimeError,KeyError) as exc:
            self.feedback(str(exc))

    def showEvent(self,event):
        self.suggest_name()
        self.sync_current()
        super().showEvent(event)


def show_examples(host,personal=False):
    dialog=getattr(host,"_example_library",None)
    if dialog is not None and dialog.personal!=personal:
        dialog.close()
        dialog.deleteLater()
        dialog=None
    if dialog is None:
        dialog=ExamplesDialog(host,personal=personal)
        host._example_library=dialog
        if personal and {"J1","J2"}==set(host.session.joints()) and host.session.engine.model.names.startswith(b"V2_J1_J2\0"):
            index=next((i for i,e in enumerate(dialog.entries) if e["id"]=="v2_j1_j2"),None)
            if index is not None:
                dialog.select(index)
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    (dialog.nav if dialog.nav.isVisible() else dialog.compact).setFocus()
    return dialog
