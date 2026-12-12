"""按当前工程生成 PowerShell 命令或供外部程序使用的 Python 代码。"""
from pathlib import Path
import sys

from PySide6 import QtCore as C,QtWidgets as W
from .powershell import literal


ROOT=Path(__file__).resolve().parents[1]
MODES=(
    ("example","运行一次双轴步进","输出本工程的初始反馈、冻结构型和 100 步后的端面世界坐标。"),
    ("compare","对照两条构型路径","从工程初始姿态取一段 J1 运动，用相同端点比较关节直线和端面直线。输出为 JSON。"),
    ("script","运行已保存的工程脚本","脚本会在独立的无渲染进程运行。加上记录可回到桌面查看这次运行。"),
    ("client","从 PowerShell 按反馈点动","启动一个本地仿真子进程。示例客户端每 10 个物理步读取反馈，再决定是否继续。"),
    ("local","看两轴正转时端面往哪走","从工程初始姿态读取端面世界位置，以及各关节正转时的切向分量，单位为毫米/度。"),
    ("python","从自己的 Python 程序调用","从工程初始姿态开始，按已有目标推进，输出反馈与端面坐标。"),
)


def interpreter():
    exe=Path(sys.executable).resolve()
    if exe.name.lower()=="pythonw.exe":
        exe=exe.with_name("python.exe")
    return exe


def python_example(root, python, project, *, steps=5, probe=False, checkpoint=None):
    """绝对路径使用 Python 字符串字面量，复制出的程序可以从其他工作目录运行。"""
    if steps not in (5, 100):
        raise ValueError("示例步数可选 5 或 100")
    root, python, project = (Path(path).resolve() for path in (root, python, project))
    lines = [
        "from pathlib import Path",
        "from runpy import run_path",
        "",
        f"app = Path({root.as_posix()!r})",
        'StepClient = run_path(str(app / "studio" / "step_client.py"))["StepClient"]',
        f"project = {project.as_posix()!r}",
    ]
    if python == root / "runtime" / "python.exe":
        options = "runtime=app"
    else:
        lines.append(f"service_python = {python.as_posix()!r}")
        options = "runtime=service_python, app_dir=app"
    if checkpoint is not None:
        lines.append(f"checkpoint = {Path(checkpoint).resolve().as_posix()!r}")
        options += ", from_checkpoint=checkpoint"
    lines.extend([
        "",
        f"with StepClient(project, {options}) as arm:",
        '    print("起始时刻 (s)", arm.observe()["time_s"])',
        f"    state = arm.step({steps})",
        '    print("步进后时刻 (s)", state["time_s"])',
        '    print("反馈角 (rad)", state["q_rad"])',
        '    print("端面世界坐标 (m)", state["tip_world_m"])',
    ])
    if probe:
        lines.extend([
            "    trial = arm.probe()",
            '    print("当前构型受阻", trial["blocked"])',
        ])
    return "\n".join(lines) + "\n"


def command(root,python,project,mode,*,script=None,record=False,checkpoint=None):
    root,python,project=(Path(p).resolve() for p in (root,python,project))
    start="& "+literal(python)+" -B -X utf8 "
    if mode=="client":
        return "& "+literal(root/"tools/headless_client.ps1")+" -Python "+literal(python)+" -Project "+literal(project)
    if mode=="example":
        return start+literal(root/"tools/headless_example.py")+" "+literal(project)+" --steps 100"
    launch=start+literal(root/"main.py")+" "+literal(project)
    if mode=="script":
        if not script:
            raise ValueError("此工程没有已保存的 Python 脚本。")
        launch+=" --no-render --script "+literal(script)
        if record:
            launch+=" --record"
    elif mode=="compare":
        launch+=" --cspace --compare-paths --samples 81"
    elif mode=="local":
        launch+=" --cspace --local"
    else:
        raise ValueError("未知终端操作")
    if checkpoint:
        launch+=" --from-checkpoint "+literal(Path(checkpoint).resolve())
    return launch


class HeadlessWindow(W.QDialog):
    def __init__(self,host):
        super().__init__(host)
        self.project=host.project
        self.checkpoint=None
        self.setWindowTitle("当前工程的无渲染命令 · ArmStudio")
        area=self.screen().availableGeometry()
        self.resize(min(670,max(270,area.width()-50)),min(465,max(220,area.height()-65)))
        layout=W.QVBoxLayout(self)
        scroll=W.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(W.QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(C.Qt.ScrollBarAlwaysOff)
        body=W.QWidget()
        box=W.QVBoxLayout(body)
        box.setContentsMargins(0,0,4,0)
        def label(text):
            line=W.QLabel(text)
            line.setTextFormat(C.Qt.PlainText)
            line.setWordWrap(True)
            line.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Preferred)
            box.addWidget(line)
            return line
        label("当前工程")
        self.path=W.QLineEdit(str(self.project.root/"project.json"))
        self.path.setReadOnly(True)
        self.path.setAccessibleName("命令所用的工程文件")
        self.path.setCursorPosition(0)
        box.addWidget(self.path)
        self.mode=W.QComboBox()
        self.mode.setAccessibleName("无渲染运行方式")
        box.addWidget(self.mode)
        self.note=label("")
        self.script=W.QComboBox()
        self.script.setAccessibleName("已保存的工程脚本")
        self.script.setMinimumContentsLength(12)
        self.script.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        for rel in self.project.data.get("scripts",[]):
            self.script.addItem(str(rel),str(rel))
        box.addWidget(self.script)
        self.record=W.QCheckBox("保存运行记录")
        box.addWidget(self.record)
        self.python_options=W.QWidget()
        row=W.QHBoxLayout(self.python_options)
        row.setContentsMargins(0,0,0,0)
        self.steps=W.QComboBox()
        self.steps.setAccessibleName("Python 示例的步进数")
        for count in (5,100):
            self.steps.addItem(f"推进 {count} 步",count)
        self.probe=W.QCheckBox("试算当前构型是否受阻")
        row.addWidget(self.steps)
        row.addWidget(self.probe)
        row.addStretch()
        box.addWidget(self.python_options)
        self.origin=W.QPushButton("选取动力学现场…")
        self.origin.clicked.connect(self.pick)
        box.addWidget(self.origin)
        self.clear_btn=W.QPushButton("改用工程初始姿态")
        self.clear_btn.clicked.connect(self.clear_checkpoint)
        box.addWidget(self.clear_btn)
        self.field=W.QPlainTextEdit()
        self.field.setReadOnly(True)
        self.field.setAccessibleName("可复制的 PowerShell 命令")
        self.field.setMinimumHeight(62)
        box.addWidget(self.field)
        self.usage=label("")
        scroll.setWidget(body)
        layout.addWidget(scroll,1)
        buttons=W.QDialogButtonBox(W.QDialogButtonBox.Close)
        buttons.button(W.QDialogButtonBox.Close).setText("关闭")
        self.copy=buttons.addButton("复制命令",W.QDialogButtonBox.ActionRole)
        self.copy.clicked.connect(self.copy_command)
        for b in buttons.buttons():
            b.setAutoDefault(False)
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)
        from .configuration_space import default_axes
        pair=hasattr(host.session.engine,"tip_chain") and len(default_axes(host.session.engine))==2
        for key,title,_ in MODES:
            self.mode.addItem(title,key)
            self.mode.model().item(self.mode.count()-1).setEnabled(bool(self.script.count()) if key=="script" else pair)
        first=next((i for i in range(self.mode.count()) if self.mode.model().item(i).isEnabled()),-1)
        self.mode.setCurrentIndex(first)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.script.currentIndexChanged.connect(self.refresh)
        self.record.toggled.connect(self.refresh)
        self.steps.currentIndexChanged.connect(self.refresh)
        self.probe.toggled.connect(self.refresh)
        self.refresh()

    def refresh(self,*_):
        mode=self.mode.currentData()
        is_python=mode=="python"
        checkpoint_mode=mode in ("compare","local","script","python")
        self.python_options.setVisible(is_python)
        self.script.setVisible(mode=="script")
        self.record.setVisible(mode=="script")
        self.origin.setVisible(checkpoint_mode)
        self.clear_btn.setVisible(bool(self.checkpoint) and checkpoint_mode)
        self.origin.setText("现场文件 · "+self.checkpoint.name if self.checkpoint else "选取动力学现场…")
        self.origin.setToolTip(str(self.checkpoint) if self.checkpoint else "默认从工程初始姿态运行")
        self.copy.setText("复制 Python 代码" if is_python else "复制命令")
        self.field.setAccessibleName("可复制的 Python 代码" if is_python else "可复制的 PowerShell 命令")
        self.usage.setText("复制代码到自己的 .py 文件，用自己的 Python 运行。仿真使用 ArmStudio 的解释器，只输出读数。"
                           if is_python else "命令使用磁盘上已保存的工程和脚本。可以在其他目录的 PowerShell 里运行。")
        if not mode:
            self.note.setText("此工程没有两个可用主动转轴或已保存脚本。")
            self.field.clear()
            self.copy.setEnabled(False)
            return
        note=next(row[2] for row in MODES if row[0]==mode)
        if self.checkpoint and checkpoint_mode:
            note=(note.replace("从工程初始姿态","从所选现场的姿态") if mode in ("compare","local","python")
                  else "从所选现场的速度、关节反馈和剩余轨迹开始运行脚本。")
        self.note.setText(note)
        project=self.project.root/"project.json"
        if is_python:
            content=python_example(ROOT,interpreter(),project,steps=self.steps.currentData(),
                                   probe=self.probe.isChecked(),checkpoint=self.checkpoint)
        else:
            content=command(ROOT,interpreter(),project,mode,script=self.script.currentData(),
                            record=self.record.isChecked(),checkpoint=self.checkpoint if checkpoint_mode else None)
        self.field.setPlainText(content)
        self.copy.setEnabled(True)

    def copy_command(self):
        if self.field.toPlainText():
            W.QApplication.clipboard().setText(self.field.toPlainText())
            self.copy.setText("已复制 Python 代码" if self.mode.currentData()=="python" else "已复制")

    def pick(self):
        path,_=W.QFileDialog.getOpenFileName(self,"用已有动力学现场生成命令",str(self.project.root),
                                             "ArmStudio 动力学现场 (*.armstate)")
        if path:
            self.checkpoint=Path(path)
            self.refresh()

    def clear_checkpoint(self):
        self.checkpoint=None
        self.refresh()
