"""从工程内示教记录选择一段，生成可用 F5 运行的 Python。"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

from PySide6 import QtCore as C, QtWidgets as W

from .teach import export_teach
from .teach_keyframes import Recording
from .waypoints import check_model, export_script
from .workbench_teach_fit import FitPanel


class TeachExportDialog(W.QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.setWindowTitle("示教转路点 / Python")
        self.setStyleSheet("""
            QTabBar::tab { background: #e0e0e0; color: #393939; padding: 7px 14px; border-top: 2px solid transparent; }
            QTabBar::tab:selected { background: #ffffff; color: #161616; border-top-color: #0f62fe; }
            QTableWidget { background: white; selection-background-color: #d0e2ff; selection-color: #161616; }
            QDoubleSpinBox:disabled { background: #e0e0e0; color: #525252; }
            QPushButton#teachImport:enabled { background: #0f62fe; color: #ffffff; border-color: #0f62fe; }
            QPushButton#teachImport:hover:enabled { background: #0043ce; }
        """)
        available = host.screen().availableGeometry()
        self.resize(min(810, available.width()-32), min(675, available.height()-64))
        self.host = host
        self.project = host.project
        self.path = None
        self.sections = []
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="teach-export")
        self.task = None
        self.read_cancel = Event()
        self.exporting = False
        self.poll = C.QTimer(self, interval=40)
        self.poll.timeout.connect(self._poll)
        self.finished.connect(self._finish)
        outer = W.QVBoxLayout(self)
        layout = W.QFormLayout()
        outer.addLayout(layout)
        row = W.QHBoxLayout()
        self.source = W.QLineEdit(readOnly=True)
        self.source.setPlaceholderText("选择 runs 文件夹中的示教记录")
        self.browse = W.QPushButton("选择记录…")
        self.browse.clicked.connect(self._choose)
        row.addWidget(self.source, 1)
        row.addWidget(self.browse)
        layout.addRow("来源", row)
        self.segments = W.QComboBox()
        self.segments.currentIndexChanged.connect(self._selection)
        layout.addRow("记录段", self.segments)
        self.message = W.QLabel()
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(C.Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addRow(self.message)
        self.tabs = W.QTabWidget()
        outer.addWidget(self.tabs, 1)
        self.fit = FitPanel(host)
        self.fit.inputPending.connect(self._input_pending)
        self.fit.send.setObjectName("teachImport")
        self.fit.send.clicked.connect(self._import)
        self.fit.generate.clicked.connect(self._generate)
        scroll = W.QScrollArea()
        scroll.setFrameShape(W.QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.fit)
        self.tabs.addTab(scroll, "提取关键帧与误差预览")
        exact = W.QWidget()
        form = W.QFormLayout(exact)
        info = W.QLabel("原始复演保留每个物理步写入的目标和顺序。可复演记录会先复位同一模型。"
                        "关键帧页中的平滑和容差不会影响此处生成的脚本。")
        info.setWordWrap(True)
        form.addRow(info)
        self.name = W.QLineEdit()
        self.name.setPlaceholderText("留空可自动命名")
        form.addRow("新脚本名", self.name)
        self.save = W.QPushButton("生成并选中原始复演脚本")
        form.addRow(self.save)
        self.tabs.addTab(exact, "原始逐步复演")
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Cancel)
        buttons.button(W.QDialogButtonBox.StandardButton.Cancel).setText("关闭")
        self.save.setEnabled(False)
        self.save.clicked.connect(self._export)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        self.memory = host.__dict__.setdefault("_teach_dialog_choices", {})
        self.restoring = self.memory.get(self.project.root)
        if self.restoring is None:
            try:
                self.restoring = self.fit.storage.load_choice()
            except (OSError, KeyError, TypeError, ValueError, RecursionError) as exc:
                self.restoring = {}
                host.log(f"示教记录选择读取失败 · {exc}")
        recent = host.session.teach.last_record
        if recent is None:
            recent = max((self.project.root/"runs").glob("teach-*.jsonl"), default=None)
        self.latest = recent
        if recent == self.restoring.get("latest") and self.restoring.get("path"):
            previous = self.restoring["path"]
            if previous.is_file():
                recent = previous
        self.tabs.setCurrentIndex(self.restoring.get("tab", 0))
        for button in self.findChildren(W.QPushButton):
            button.setAutoDefault(False)
        if recent:
            self.load(recent)

    def _input_pending(self, pending):
        self.browse.setEnabled(not pending)
        self.segments.setEnabled(not pending)

    def _choose(self):
        file, _ = W.QFileDialog.getOpenFileName(self, "选择示教记录", str(self.project.root/"runs"),
                                               "示教记录 (*.jsonl)")
        if file:
            self.load(Path(file))

    def load(self, path):
        self.poll.stop()
        self.read_cancel.set()
        if self.task:
            self.task.cancel()
        self.fit.bind()
        self.path = Path(path)
        display = self.path.relative_to(self.project.root) if self.path.is_relative_to(self.project.root) else self.path
        self.source.setText(str(display))
        self.source.setToolTip(str(self.path))
        self.source.setCursorPosition(len(self.source.text()))
        self.sections = []
        self.segments.clear()
        self.save.setEnabled(False)
        if self.host.session.teach.active and self.path.resolve() == self.host.session.teach.last_record.resolve():
            self.task = None
            self.message.setText("这次示教仍在记录。请先在主窗口点“结束示教”，再生成脚本。")
            return
        self.message.setText("正在读取记录段…")
        self.read_cancel = Event()
        self.task = self.worker.submit(Recording.read, self.path, self.read_cancel)
        self.poll.start()

    def _selection(self, index):
        if not 0 <= index < len(self.sections):
            return
        info = self.sections[index]
        self.message.setText("关键帧从当前驱动目标入场。若需要按原指令和初态重跑，请选「原始逐步复演」。"
                             if info["reproducible"] else info["reason"] + " 原始脚本仅供阅读。")
        self.save.setEnabled(True)
        self.fit.bind(self.recording, index)

    def _import(self):
        try:
            plan = self.fit.preview.plan
            check_model(self.host.session, plan.model)
            tool = self.host.show_tool("waypoints")
            if tool.import_teaching(plan):
                self.accept()
                tool.raise_()
                tool.activateWindow()
        except (OSError, RuntimeError, ValueError) as exc:
            self.message.setText(str(exc))

    def _generate(self):
        try:
            plan = self.fit.preview.plan
            check_model(self.host.session, plan.model)
            path = export_script(self.project, plan)
            self.host.add_script(path)
            self.accept()
            editor = self.host.show_tool("editor")
            if editor.path == path and not editor._debugging():
                if editor.project_sources.fixed:
                    editor.project_sources.select(path.relative_to(self.project.root).as_posix())
                editor.code.setFocus()
                self.host.log(f"关键帧脚本已打开 · 按 F5 运行 {path.name}")
            else:
                self.host.log(f"已生成 {path.name}。编辑器保留先前文件，可在主窗口运行新脚本。")
        except (OSError, RuntimeError, ValueError) as exc:
            if self.isVisible():
                self.message.setText(str(exc))
            else:
                self.host.log(str(exc))

    def _export(self):
        self.exporting = True
        self.tabs.setEnabled(False)
        self.save.setEnabled(False)
        self.browse.setEnabled(False)
        self.name.setEnabled(False)
        self.segments.setEnabled(False)
        self.message.setText("正在生成工程脚本…")
        self.task = self.worker.submit(export_teach, self.project, self.path,
                                       self.segments.currentIndex(), self.name.text().strip() or None)
        self.poll.start()

    def _poll(self):
        if self.task is None or not self.task.done():
            return
        self.poll.stop()
        done, self.task = self.task, None
        try:
            result = done.result()
            if self.exporting:
                self.host.add_script(result)
                self.host.log(f"示教已生成 · {result.name}")
                self.exporting = False
                self.accept()
                return
            self.recording = result
            self.sections = result.summaries()
            self.segments.blockSignals(True)
            for index, item in enumerate(self.sections, 1):
                self.segments.addItem(f"第 {index} 段   {item['start']:.3f} – {item['end']:.3f} s"
                                      f"   ·   {item['changes']} 条目标指令")
            self.segments.blockSignals(False)
            if self.path == self.restoring.get("path"):
                with C.QSignalBlocker(self.segments):
                    self.segments.setCurrentIndex(min(self.restoring.get("segment", 0), len(self.sections)-1))
            self._selection(self.segments.currentIndex())
        except Exception as exc:
            self.exporting = False
            self.tabs.setEnabled(True)
            self.browse.setEnabled(True)
            self.name.setEnabled(True)
            self.segments.setEnabled(True)
            self.save.setEnabled(bool(self.sections))
            self.message.setText(str(exc))

    def reject(self):
        if not self.exporting:
            super().reject()

    def _finish(self):
        current = self.segments.currentIndex()
        choice = dict(path=self.path, segment=max(0, current), latest=self.latest,
                      tab=self.tabs.currentIndex())
        self.memory[self.project.root] = choice
        try:
            self.fit.storage.save_choice(choice)
        except (OSError, ValueError) as exc:
            self.host.log(f"示教记录选择保存在当前窗口，无法写入个人设置 · {exc}")
        self.poll.stop()
        self.read_cancel.set()
        self.fit.shutdown()
        self.worker.shutdown(wait=False, cancel_futures=True)


def export_recording(host):
    dialog = TeachExportDialog(host)
    dialog.exec()
    dialog.deleteLater()
