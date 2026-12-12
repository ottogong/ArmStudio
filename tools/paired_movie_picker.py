"""选择双沙盒记录并调用同目录的回放导出器。"""
import sys
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from studio.experiment_movie import _film_font
from studio.paired_gamepad import read_pairs


RENDERER = Path(__file__).resolve().with_name("render_paired_demo.py")


class RecordScan(C.QThread):
    def __init__(self, path, parent):
        super().__init__(parent)
        self.path = path
        self.sessions = {}
        self.error = ""

    def is_set(self):
        return self.isInterruptionRequested()

    def run(self):
        try:
            groups = read_pairs(self.path, self)
            self.sessions = {name:(len(rows), rows[-1]["t"]) for name, rows in groups.items()}
        except InterruptedError:
            pass
        except Exception as exc:
            self.error = str(exc)


class MoviePicker(W.QWidget):
    def __init__(self):
        app = W.QApplication.instance()
        font = G.QFont(app.font())
        font.setFamily(_film_font(app))
        app.setFont(font)
        super().__init__()
        self.setWindowTitle("导出双沙盒影片")
        self.record = None
        self.scan = None
        self.process = None
        self.stop_dir = None
        self.closing = False
        self.inputs = W.QWidget()
        form = W.QFormLayout(self.inputs)
        form.setContentsMargins(0, 0, 0, 0)
        form.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        self.source = W.QLineEdit()
        self.source.textChanged.connect(self.source.setToolTip)
        self.source.setReadOnly(True)
        self.source.setPlaceholderText("选择 paired.csv 或包含它的联调记录目录")
        source_row = W.QHBoxLayout()
        source_row.addWidget(self.source, 1)
        for title, callback in (("选文件…", self.pick_file), ("选目录…", self.pick_directory)):
            button = W.QPushButton(title)
            button.clicked.connect(callback)
            source_row.addWidget(button)
        form.addRow("联调记录", source_row)
        self.session = W.QComboBox()
        form.addRow("源会话", self.session)
        form.setRowVisible(self.session, False)
        self.session.currentIndexChanged.connect(self.refresh)
        self.form = form

        self.output = W.QLineEdit()
        self.output.textChanged.connect(self.output.setToolTip)
        self.output.setPlaceholderText("选择新影片的位置和名称")
        self.output.textChanged.connect(self.refresh)
        output_row = W.QHBoxLayout()
        output_row.addWidget(self.output, 1)
        save = W.QPushButton("另存为…")
        save.clicked.connect(self.pick_output)
        output_row.addWidget(save)
        form.addRow("输出 MP4", output_row)
        self.speed = W.QDoubleSpinBox()
        self.speed.setDecimals(3)
        self.speed.setRange(0.125, 16)
        self.speed.setSingleStep(0.25)
        self.speed.setValue(1)
        self.speed.setSuffix(" ×")
        form.addRow("回放速度", self.speed)
        self.fps = W.QSpinBox()
        self.fps.setRange(5, 60)
        self.fps.setValue(30)
        self.fps.setSuffix(" 帧/秒")
        form.addRow("影片帧率", self.fps)
        self.estimate = W.QLabel()
        self.estimate.setObjectName("pairMovieEstimate")
        self.estimate.setWordWrap(True)
        form.addRow(self.estimate)
        self.speed.valueChanged.connect(self.refresh)
        self.fps.valueChanged.connect(self.refresh)

        self.progress = W.QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.status = W.QLabel("可以单独使用 paired.csv。同目录的 2d.jsonl 和 3d.jsonl 会自动参与核验。")
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(2*self.status.fontMetrics().lineSpacing()+3)
        self.status.setTextFormat(C.Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(C.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.start_button = W.QPushButton("导出影片")
        self.start_button.setStyleSheet(
            "QPushButton { background:#146d64; color:white; border:1px solid #146d64; border-radius:4px; padding:4px 14px; }"
            "QPushButton:hover { background:#105e55; } QPushButton:disabled { background:#e5eeec; color:#637b77; border-color:#ccd9d6; }")
        self.start_button.clicked.connect(self.start_render)
        self.cancel_button = W.QPushButton("取消")
        self.cancel_button.clicked.connect(self.cancel)
        buttons = W.QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.start_button)
        layout = W.QVBoxLayout(self)
        layout.addWidget(self.inputs)
        layout.addWidget(self.progress)
        layout.addWidget(self.status)
        layout.addLayout(buttons)
        self.refresh()
        width=min(600, max(360, self.screen().availableGeometry().width()-44))
        self.resize(width, layout.totalHeightForWidth(width) if layout.hasHeightForWidth() else self.sizeHint().height())

    def refresh(self):
        busy = bool(self.scan or self.process)
        selected = self.session.currentData()
        self.estimate.setVisible(bool(selected))
        if selected:
            count, duration = selected
            fps = self.fps.value()
            frames = max(1, ceil(duration / self.speed.value() * fps) + 1)
            self.estimate.setText(f"源记录 {count} 个共同帧 · {duration:.3f} 秒　"
                                  f"预计成片 {frames} 帧 · {frames / fps:.3f} 秒")
        self.inputs.setEnabled(not busy)
        self.start_button.setEnabled(bool(self.record and not busy and self.output.text().strip()
                                          and self.session.currentIndex() >= 0))
        self.cancel_button.setEnabled(busy)

    def pick_file(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "选择双沙盒记录", self.source.text(), "联调记录 (*.csv)")
        if path:
            self.load_record(Path(path))

    def pick_directory(self):
        folder = W.QFileDialog.getExistingDirectory(self, "选择包含 paired.csv 的目录",
                                                     str(self.record.parent) if self.record else "")
        if folder:
            self.load_record(Path(folder) / "paired.csv")

    def load_record(self, path):
        if self.scan or self.process:
            return
        self.record = None
        self.source.setText(str(path))
        self.session.clear()
        self.form.setRowVisible(self.session, False)
        self.progress.setRange(0, 0)
        self.status.setText("正在读取共同源帧…")
        self.scan = RecordScan(path, self)
        self.scan.finished.connect(self.scan_finished)
        self.refresh()
        self.scan.start()

    def scan_finished(self):
        scan = self.scan
        self.scan = None
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        if scan.error:
            self.status.setText(f"读取失败 · {scan.error}")
        elif scan.isInterruptionRequested() or not scan.sessions:
            self.status.setText("已取消读取。")
        else:
            self.record = scan.path
            for key, metadata in scan.sessions.items():
                self.session.addItem(key,metadata)
            multi = len(scan.sessions) > 1
            if multi:
                self.session.setPlaceholderText("请选择要导出的源会话")
                self.session.setCurrentIndex(-1)
            self.form.setRowVisible(self.session, multi)
            self.status.setText("请选择源会话和新影片的位置。" if multi else "请选择新影片的位置。")
        scan.deleteLater()
        self.refresh()
        if self.closing:
            self.close()

    def pick_output(self):
        default = self.output.text() or str((self.record.parent if self.record else Path.home()) / "双沙盒回放.mp4")
        name, _ = W.QFileDialog.getSaveFileName(self, "选择新影片的位置", default, "MP4 影片 (*.mp4)")
        if name:
            path = Path(name)
            if not path.suffix:
                path = path.with_suffix(".mp4")
            self.output.setText(str(path))

    def start_render(self):
        if not self.start_button.isEnabled():
            return
        destination = Path(self.output.text().strip()).expanduser().absolute()
        if destination.suffix.lower() != ".mp4" or not destination.parent.is_dir() or destination.exists():
            self.status.setText("请在已有目录中选择一个尚未使用的 .mp4 文件名。")
            return
        try:
            self.stop_dir = TemporaryDirectory(prefix="ArmStudio-movie-")
        except OSError as exc:
            self.status.setText(str(exc))
            return
        self.stop_file = Path(self.stop_dir.name) / "cancel"
        self.destination = destination
        self.error_tail = b""
        self.process = C.QProcess(self)
        self.process.setProgram(str(Path(sys.executable).with_name("python.exe")))
        args = ["-B", "-X", "utf8", "-u", str(RENDERER), "--record", str(self.record),
                "--output", str(destination), "--speed", str(self.speed.value()),
                "--fps", str(self.fps.value()), "--cancel-file", str(self.stop_file)]
        if self.session.count() > 1:
            args.extend(["--session", self.session.currentText()])
        self.process.setArguments(args)
        self.process.readyReadStandardOutput.connect(self.read_progress)
        self.process.readyReadStandardError.connect(self.read_errors)
        self.process.finished.connect(self.render_finished)
        self.process.errorOccurred.connect(self.process_error)
        self.progress.setRange(0, 0)
        self.status.setText("正在核对记录并准备影片…")
        self.refresh()
        self.process.start()

    def read_progress(self):
        while self.process.canReadLine():
            fields = bytes(self.process.readLine()).split()
            if len(fields) == 3 and fields[0] == b"PROGRESS" and all(x.isdigit() for x in fields[1:]):
                frame, total = map(int, fields[1:])
                self.progress.setRange(0, total)
                self.progress.setValue(frame)
                if not self.stop_file.exists():
                    self.status.setText(f"导出进度 {frame} / {total}")

    def read_errors(self):
        self.error_tail = (self.error_tail + bytes(self.process.readAllStandardError()))[-4096:]

    def process_error(self, error):
        if error == C.QProcess.ProcessError.FailedToStart:
            self.end_render("无法启动渲染器 · " + self.process.errorString())

    def render_finished(self, code, exit_status):
        self.read_progress()
        self.read_errors()
        if code == 0 and exit_status == C.QProcess.ExitStatus.NormalExit and self.destination.is_file():
            self.end_render("影片已保存。完整位置见“输出 MP4”。", complete=True)
        elif code == 2 and self.stop_file.exists():
            self.end_render("已取消导出。")
        else:
            message = self.error_tail.decode("utf-8", errors="replace").strip().splitlines()
            self.end_render(f"导出失败（{code}） · " + (message[-1] if message else "渲染器未生成影片。"))

    def end_render(self, message, complete=False):
        self.process.deleteLater()
        self.process = None
        self.stop_dir.cleanup()
        self.stop_dir = None
        self.progress.setRange(0, 100)
        self.progress.setValue(100 if complete else 0)
        self.status.setText(message)
        self.status.setToolTip(str(self.destination) if complete else message)
        self.refresh()
        if self.closing:
            self.close()

    def cancel(self):
        if self.scan:
            self.scan.requestInterruption()
        elif self.process:
            try:
                self.stop_file.touch()
            except OSError as exc:
                self.status.setText(str(exc))
                return
        self.status.setText("正在取消…")
        self.cancel_button.setEnabled(False)

    def closeEvent(self, event):
        if self.scan or self.process:
            self.closing = True
            self.cancel()
            event.ignore()
        else:
            event.accept()


if __name__ == "__main__":
    app = W.QApplication(sys.argv)
    window = MoviePicker()
    window.show()
    sys.exit(app.exec())
