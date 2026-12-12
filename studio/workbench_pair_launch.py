"""桌面启动同源手柄联调，两端均由 compare_gamepads 独立运行并收尾。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from PySide6 import QtCore as C, QtWidgets as W

from .example_workspace import ensure_example_workspace, workspace_file
from .gamepad_tape import read_take
from .project import local_file, Project


ROOT = Path(__file__).resolve().parents[1]
V1 = ROOT / "examples/V1_B125/project.json"
DEMO_TAPE = ROOT / "examples/bench/input/recordings/keyboard-demo.pad.json"
SOURCE_2D = ROOT.parent / "状态机/block_sandbox"


def is_v1(project):
    try:
        model = ET.parse(local_file(project.root, project.data["robot"])).getroot()
        base = model.find("./worldbody/body[@name='mount']/body[@name='first_link']")
        return (model.get("model", "").startswith("V1 B125") and base is not None
                and base.find("joint[@name='J1']") is not None
                and base.find("body[@name='tool_link']/joint[@name='J2']") is not None)
    except (OSError, KeyError, ValueError, ET.ParseError):
        return False


class PairLaunchDialog(W.QDialog):
    def __init__(self, viewer):
        super().__init__(viewer, C.Qt.Window)
        self.viewer = viewer
        self.setWindowTitle("启动双沙盒手柄联调")
        self.resize(530, 315)
        self.process = None
        self.control = None
        self.closing = False
        self.last_record = None
        self.pending_load = None
        self.inputs = {"take": "", "input": ""}
        self.suggested_input = ""
        layout = W.QVBoxLayout(self)
        self.settings = W.QWidget()
        form = W.QFormLayout(self.settings)
        form.setContentsMargins(0, 0, 0, 0)
        form.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        self.project_label = W.QLabel()
        self.project_label.setWordWrap(True)
        form.addRow("三维工作台", self.project_label)
        self.mode = W.QComboBox()
        self.mode.setObjectName("pairInputMode")
        for name, key in (("随包录制 · 双轴手柄动作", "demo"), ("自己的手柄录制", "take"),
                          ("外部程序 · 实时 JSON 快照", "input")):
            self.mode.addItem(name, key)
        form.addRow("输入源", self.mode)
        self.path = W.QLineEdit()
        self.path.setObjectName("pairInputFile")
        self.browse = W.QPushButton("选择文件…")
        row = W.QHBoxLayout()
        row.addWidget(self.path, 1)
        row.addWidget(self.browse)
        form.addRow("源文件", row)
        self.seconds = W.QSpinBox()
        self.seconds.setRange(1, 300)
        self.seconds.setValue(15)
        self.seconds.setSuffix(" 秒")
        form.addRow("就绪后最长运行", self.seconds)
        self.custom = W.QCheckBox("指定其他二维工程")
        form.addRow(self.custom)
        self.paths = W.QWidget()
        paths = W.QFormLayout(self.paths)
        paths.setContentsMargins(0, 0, 0, 0)
        self.sandbox = W.QLineEdit()
        self.python = W.QLineEdit()
        self.python.setPlaceholderText("默认使用所选工程的 .venv/Scripts/python.exe")
        for label, field, directory in (("二维目录", self.sandbox, True), ("解释器", self.python, False)):
            row = W.QHBoxLayout()
            row.addWidget(field)
            button = W.QPushButton("浏览…")
            button.clicked.connect(lambda _, f=field, d=directory: self.choose_sandbox(f, d))
            row.addWidget(button)
            paths.addRow(label, row)
        self.paths.hide()
        self.custom.toggled.connect(self.paths.setVisible)
        form.addRow(self.paths)
        layout.addWidget(self.settings)
        self.status = W.QLabel("启动后请让二维窗口保持前台。实时输入须先松开使能并回中。")
        self.status.setTextFormat(C.Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        layout.addWidget(self.status)
        layout.addStretch()
        actions = W.QHBoxLayout()
        actions.addStretch()
        self.stop_button = W.QPushButton("停止并保存")
        self.stop_button.setObjectName("pairStop")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.request_stop)
        actions.addWidget(self.stop_button)
        self.start_button = W.QPushButton("启动联调")
        self.start_button.setObjectName("pairStart")
        self.start_button.setDefault(True)
        self.start_button.clicked.connect(self.start)
        actions.addWidget(self.start_button)
        layout.addLayout(actions)
        self.path.textEdited.connect(self.remember_input)
        self.browse.clicked.connect(self.choose_input)
        self.mode.currentIndexChanged.connect(self.mode_changed)
        W.QApplication.instance().aboutToQuit.connect(self.shutdown)
        self.mode_changed()

    def present(self):
        self.closing = False
        if self.process is None:
            current = self.viewer.project
            self.use_current = current.root.resolve() != V1.parent and is_v1(current)
            target = current.root if self.use_current else workspace_file(V1).parent
            self.project_label.setText(("当前已保存的一代 B125" if self.use_current else "个人示例 · 一代 B125") + "  /  " + target.name)
            self.project_label.setToolTip(str(target))
            provider = getattr(self.viewer.parentWidget(), "file_path", None)
            if provider is not None:
                if not self.inputs["input"] or self.inputs["input"] == self.suggested_input:
                    self.inputs["input"] = provider.text()
                self.suggested_input = provider.text()
            self.mode_changed()
        self.show()
        self.raise_()
        self.activateWindow()

    def remember_input(self, text):
        mode = self.mode.currentData()
        if mode in self.inputs:
            self.inputs[mode] = text

    def mode_changed(self):
        mode = self.mode.currentData()
        self.path.setText(str(DEMO_TAPE) if mode == "demo" else self.inputs[mode])
        self.path.setToolTip(self.path.text())
        self.path.end(False)
        self.path.setReadOnly(mode == "demo")
        self.browse.setEnabled(mode != "demo")
        self.path.setPlaceholderText("可输入发布器即将创建的 JSON 路径" if mode == "input" else "*.pad.json")

    def choose_input(self):
        taking = self.mode.currentData() == "take"
        path, _ = W.QFileDialog.getOpenFileName(self, "选择输入源", self.path.text() or str(self.viewer.project.root),
                                                "手柄录制 (*.pad.json)" if taking else "实时快照 (*.json)")
        if path:
            self.path.setText(path)
            self.remember_input(path)

    def choose_sandbox(self, field, directory):
        path = (W.QFileDialog.getExistingDirectory(self, "选择原二维工程", field.text())
                if directory else W.QFileDialog.getOpenFileName(self, "选择原二维的 Python", field.text(),
                                                               "Python (python.exe pythonw.exe)")[0])
        if path:
            field.setText(path)

    def arguments(self):
        mode = self.mode.currentData()
        source = Path(self.path.text()).expanduser()
        if mode == "input":
            if not self.path.text().strip() or not source.parent.is_dir() or source.is_dir():
                raise ValueError("请选择一个 JSON 快照文件，或填写已有目录下的快照路径。")
        else:
            read_take(source)
        args = ["--input" if mode == "input" else "--take", str(source.resolve()), "--seconds", str(self.seconds.value())]
        if self.custom.isChecked() or not (ROOT/"sandbox-addon/launch.py").is_file():
            if self.custom.isChecked() and not self.sandbox.text().strip():
                raise ValueError("请先选择含 main.py 的原二维工程目录。")
            sandbox = Path(self.sandbox.text()).resolve() if self.custom.isChecked() else SOURCE_2D
            custom_py = self.python.text().strip() if self.custom.isChecked() else ""
            executable = Path(custom_py) if custom_py else sandbox/".venv/Scripts/python.exe"
            if not (sandbox/"main.py").is_file() or not executable.is_file():
                raise ValueError("未找到二维工程或其 Python。可安装二维附包，或勾选“指定其他二维工程”。")
            args += ["--sandbox", str(sandbox), "--sandbox-python", str(executable.resolve())]
        manifest = self.viewer.project.root/"project.json" if self.use_current else ensure_example_workspace(V1)
        if not is_v1(Project.open(manifest)):
            raise ValueError("所选个人工程已换用其他模型，请恢复一代 B125 或打开其副本后再联调。")
        self.output = manifest.parent/"runs/pad-compare"
        return args + ["--project", str(manifest), "--out", str(self.output)]

    def start(self):
        if self.process is not None:
            return
        try:
            args = self.arguments()
            self.control = TemporaryDirectory(prefix="armstudio-pair-")
        except (OSError, ValueError, KeyError) as exc:
            self.status.setText(f"无法启动 · {exc}")
            return
        self.closing = False
        self.stopping = False
        self.last_record = self.pending_load = None
        folder = Path(self.control.name)
        self.result_file = folder/"result.json"
        self.stop_file = folder/"stop"
        script = ROOT/"tools/compare_gamepads.py"
        proc = C.QProcess(self)
        self.process = proc
        proc.setWorkingDirectory(str(ROOT))
        proc.setProcessChannelMode(C.QProcess.MergedChannels)
        env = C.QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        proc.setProcessEnvironment(env)
        self.tail = ""
        proc.readyReadStandardOutput.connect(self.read_output)
        proc.finished.connect(self.finish_process)
        proc.errorOccurred.connect(self.process_error)
        self.settings.setEnabled(False)
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.status.setText("正在启动二维窗口和一代工作台。请保持二维在前台；两侧就绪后开始记录。")
        proc.start(sys.executable, ["-X", "utf8", "-u", str(script), *args, "--stop-file", str(self.stop_file),
                                    "--result-file", str(self.result_file)])

    def read_output(self):
        if self.process is not None:
            self.tail = (self.tail + bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace"))[-3500:]

    def process_error(self, error):
        if error == C.QProcess.FailedToStart:
            self.finish_process(-1)

    def request_stop(self):
        if self.process is None:
            return
        self.stop_file.touch()
        self.stopping = True
        self.stop_button.setEnabled(False)
        self.status.setText("正在结束两个接收端并保存记录…")

    def finish_process(self, code, *_):
        proc = self.process
        if proc is None:
            return
        self.read_output()
        try:
            if code != 0:
                tail = self.tail.strip().splitlines()
                raise ValueError(tail[-1] if tail else proc.errorString())
            if self.stopping and not self.result_file.is_file():
                self.status.setText("已停止。两侧尚未就绪，未生成联调表。")
                return
            result = json.loads(self.result_file.read_bytes())
            folder = Path(result["folder"]).resolve()
            if folder.parent != self.output.resolve() or Path(result["summary"]).resolve() != folder/"summary.json":
                raise ValueError("本次结果目录与启动设置不符。")
            count = json.loads((folder/"summary.json").read_bytes())["common_frames"]
            self.last_record = folder/"paired.csv"
            if count and self.last_record.is_file():
                self.status.setText(f"已保存 {count} 个共同帧。")
                if not self.closing:
                    self.pending_load = self.last_record
                    self.open_result()
            else:
                self.status.setText(f"本次没有两端共同收到的源帧。接收日志位于 {folder}")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.status.setText(f"联调未完成 · {exc}")
        finally:
            self.process = None
            self.control.cleanup()
            self.control = None
            self.settings.setEnabled(True)
            self.start_button.setEnabled(True)
            self.stop_button.setEnabled(False)
            proc.deleteLater()

    def open_result(self):
        if self.closing or self.pending_load is None:
            return
        if self.viewer.task is not None:
            self.viewer.task.finished.connect(self.open_result, C.Qt.QueuedConnection)
            return
        path, self.pending_load = self.pending_load, None
        self.viewer.load(path)
        self.hide()
        self.viewer.raise_()
        self.viewer.activateWindow()

    def shutdown(self, display_result=False):
        self.closing = not display_result
        if self.closing:
            self.pending_load = None
        if self.process is not None:
            self.request_stop()
            # The independent supervisor closes each receiver and the publisher before it exits.
            if not self.process.waitForFinished(23000) and self.process is not None:
                self.status.setText("接收端正在收尾。请稍后再次关闭。")
                return False
        self.hide()
        return True

    def closeEvent(self, event):
        if self.shutdown(display_result=self.viewer.isVisible()):
            event.accept()
        else:
            event.ignore()

    def reject(self):
        self.close()
