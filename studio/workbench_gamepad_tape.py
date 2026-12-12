"""Record normalized monitor samples and control the separate replay publisher."""
import json
from datetime import datetime
from pathlib import Path
import sys
from uuid import uuid4

from PySide6 import QtCore as C, QtWidgets as W

from .gamepad_exchange import snapshot_time_ns, MAX_AGE_NS
from .gamepad_tape import TakeRecorder, read_take, replay_origin


class InputTape(W.QWidget):
    select_output = C.Signal(object)

    def __init__(self, project):
        super().__init__()
        self.root = project.root.resolve()
        self.folder = self.root / "input/recordings"
        self.output = self.root / "input/gamepad-replay.json"
        self.recorder = self.process = self.latest = None
        self.last_path = self.marker_key = None
        self.is_replay = self.paused = self.busy = self.calibrating = False
        self.error = ""
        layout = W.QGridLayout(self)
        layout.setContentsMargins(0, 2, 0, 0)
        self.record = W.QPushButton("录制输入")
        self.discard = W.QPushButton("丢弃本次录制")
        self.files = W.QComboBox()
        self.files.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.files.setMinimumContentsLength(11)
        self.play = W.QPushButton("回放")
        self.pause = W.QPushButton("暂停")
        self.stop = W.QPushButton("停播")
        self.note = W.QLabel("录像保存校准后的五轴和使能位。回放将选择独立的工程快照。")
        self.note.setWordWrap(True)
        layout.addWidget(self.record, 0, 0)
        layout.addWidget(self.discard, 0, 1)
        layout.addWidget(self.files, 0, 2, 1, 3)
        for i, w in enumerate((self.play,self.pause,self.stop)):
            layout.addWidget(w, 1, i)
        layout.addWidget(self.note, 2, 0, 1, 5)
        self.record.clicked.connect(self.toggle_record)
        self.discard.clicked.connect(lambda: self.finish("已丢弃", save=False))
        self.play.clicked.connect(self.start_play)
        self.pause.clicked.connect(self.pause_play)
        self.stop.clicked.connect(lambda: self.command("stop"))
        self.refresh_files()

    def project_path(self, path):
        path = Path(path).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("录像与回放输出须位于本工程内")
        return path

    def refresh_files(self):
        self.files.clear()
        try:
            for path in sorted(self.project_path(self.folder).glob("*.pad.json")):
                self.files.addItem(path.name, str(self.project_path(path)))
        except (OSError,ValueError) as exc:
            self.note.setText(str(exc))
        if self.last_path:
            self.files.setCurrentIndex(max(0,self.files.findData(str(self.last_path))))
        self.controls()

    def controls(self):
        recording = self.recorder is not None
        playing = self.process is not None
        self.record.setText("停止并保存" if recording else "录制输入")
        self.record.setEnabled(recording or bool(self.latest and not self.is_replay and not playing and not self.calibrating))
        self.discard.setEnabled(recording)
        self.play.setEnabled(bool(self.files.count() and not playing and not recording and not self.busy and not self.calibrating))
        self.files.setEnabled(not playing)
        self.pause.setEnabled(playing)
        self.pause.setText("继续" if self.paused else "暂停")
        self.stop.setEnabled(playing)

    def observe(self, device, key, label, path, sample, stamp, values):
        kind = "keyboard" if device == "sim" else "snapshot" if device == "snapshot" else "xinput"
        if device=="sim" and getattr(sample,"pointer",False):
            kind="screen"
        if kind == "snapshot" and self.marker_key != key:
            self.is_replay = replay_origin(path,sample.session)
            self.marker_key = key
        if kind != "snapshot":
            self.marker_key = None
            self.is_replay = False
        self.latest = (kind,label,key,stamp,values,sample.enable)
        if self.recorder:
            try:
                if kind=="screen":
                    self.recorder.source.update(kind="screen",label=label)
                self.recorder.add(key,stamp,values,sample.enable)
            except ValueError as exc:
                self.finish(str(exc))

    def lost(self, reason):
        self.latest = None
        if self.recorder:
            self.finish(reason)
        self.controls()

    def switch(self):
        self.lost("来源切换")
        self.is_replay = False
        self.marker_key = None
        self.command("stop")

    def toggle_record(self):
        if self.recorder:
            self.finish("手动保存")
            return
        if self.latest is None or self.process or self.calibrating or self.is_replay:
            return
        kind,label,key,stamp,axes,enable = self.latest
        if snapshot_time_ns()-stamp > MAX_AGE_NS:
            self.note.setText("等待新鲜输入后再录制")
            return
        self.recorder = TakeRecorder(kind,label,key)
        self.recorder.add(key,stamp,axes,enable)
        self.note.setText("正在录制五轴与使能键，可保持仿真暂停。")
        self.controls()

    def finish(self, reason, save=True):
        rec, self.recorder = self.recorder, None
        if not rec:
            return
        try:
            if save:
                folder = self.project_path(self.folder)
                folder.mkdir(parents=True,exist_ok=True)
                name = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8] + ".pad.json"
                path = folder / name
                rec.save(path,reason)
                self.last_path = path
                self.refresh_files()
                self.note.setText(f"{reason} · 已保存 {len(rec.frames)} 帧至 input/recordings/{name}")
            else:
                self.note.setText(reason)
        except (OSError,ValueError) as exc:
            self.note.setText(f"{reason} · 无法保存：{exc}")
        self.controls()

    def start_play(self):
        if self.busy or self.calibrating or self.recorder or self.process or not self.files.currentData():
            return
        try:
            take = self.project_path(self.files.currentData())
            read_take(take)
            output = self.project_path(self.output)
            self.project_path(str(output)+".armstudio-playback.json")
        except (OSError,ValueError) as exc:
            self.note.setText(f"无法回放：{exc}")
            return
        self.select_output.emit(output)
        proc = C.QProcess(self)
        self.process = proc
        self.error = ""
        self.paused = False
        proc.readyReadStandardOutput.connect(self.read_events)
        proc.readyReadStandardError.connect(self.read_errors)
        proc.finished.connect(self.finished)
        proc.errorOccurred.connect(self.process_error)
        proc.start(sys.executable, ["-I","-S",str(Path(__file__).with_name("gamepad_tape.py")),str(take),str(output),"--stdio"])
        self.note.setText("启动本机录像发布进程…")
        self.controls()

    def command(self, action):
        proc = self.process
        if proc and proc.state() != C.QProcess.NotRunning:
            proc.write((action+"\n").encode("ascii"))

    def pause_play(self):
        self.command("resume" if self.paused else "pause")

    def read_events(self):
        if not self.process:
            return
        while self.process.canReadLine():
            row = json.loads(bytes(self.process.readLine()))
            event = row.get("event")
            if event == "started":
                self.note.setText("录像发布中，开头预留 2 秒中立。观察输入，或点击启用接管仿真。")
            elif event in ("paused","resumed"):
                self.paused = event == "paused"
                self.note.setText("已暂停，持续发布中立输入" if self.paused else "已继续发布录像输入")
            self.controls()

    def read_errors(self):
        if self.process:
            data = bytes(self.process.readAllStandardError()).decode("utf8","replace").strip()
            if data:
                try:
                    self.error = json.loads(data)["error"]
                except (ValueError,TypeError,KeyError):
                    self.error = data[:512]

    def process_error(self, error):
        if self.process and error == C.QProcess.FailedToStart:
            self.error = self.process.errorString()
            self.finished()

    def finished(self, *args):
        if not self.process:
            return
        self.read_events()
        self.read_errors()
        proc, self.process = self.process, None
        crashed = len(args) >= 2 and args[1] == C.QProcess.CrashExit
        self.note.setText(self.error or ("发布进程意外退出，快照将在 250 ms 内过期" if crashed else "发布已停止，最后一帧为中立"))
        proc.deleteLater()
        self.paused = False
        self.controls()

    def close_worker(self):
        self.lost("关闭输入监视")
        proc = self.process
        if proc:
            self.command("stop")
            if not proc.waitForFinished(700):
                proc.kill()
                proc.waitForFinished(500)
