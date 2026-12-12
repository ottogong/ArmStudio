"""Read-only gamepad monitor and explicit single-axis calibration."""
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
from uuid import uuid4

from PySide6 import QtWidgets as W

from .gamepad import PadState
from .gamepad_calibration import AxisCalibration, AxisCapture, calibrate
from .gamepad_exchange import snapshot_time_ns, AXES
from .project import atomic_write
from .workbench_gamepad_tape import InputTape


class PadMonitor(W.QWidget):
    def __init__(self, project):
        super().__init__()
        self.project = project
        self.path = project.root / "input/gamepad-calibration.json"
        self.profiles = {}
        self.capture = None
        self.identity = None
        self.last_stamp = None
        self.raw = None
        self.connection = uuid4().hex
        self.confirmed_id = ""
        self.busy = False
        box = W.QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        self.source_label = W.QLabel("等待输入")
        box.addWidget(self.source_label)
        grid = W.QGridLayout()
        box.addLayout(grid)
        self.raw_cells, self.norm_cells = [], []
        for c,a in enumerate(AXES,1):
            grid.addWidget(W.QLabel(a),0,c)
            for r, cells in ((1,self.raw_cells),(2,self.norm_cells)):
                cell=W.QLabel("—")
                grid.addWidget(cell,r,c)
                cells.append(cell)
        grid.addWidget(W.QLabel("原始"),1,0)
        grid.addWidget(W.QLabel("校准后"),2,0)
        self.device_id = W.QLineEdit()
        self.device_id.setMaxLength(64)
        self.device_id.setPlaceholderText("可填已核对的设备编号以保存或载入校准；留空仅本次连接")
        self.device_id.setVisible(False)
        box.addWidget(self.device_id)
        opts=W.QHBoxLayout()
        box.addLayout(opts)
        self.axis=W.QComboBox()
        self.axis.addItems(AXES)
        self.direction=W.QComboBox()
        for label,mode in (("双向","both"),("仅正向","positive"),("仅负向","negative")):
            self.direction.addItem(label,mode)
        self.next=W.QPushButton("采集中位")
        self.cancel=W.QPushButton("取消")
        self.reset_button=W.QPushButton("复原本轴")
        for w in (self.axis,self.direction,self.next,self.cancel,self.reset_button):
            opts.addWidget(w)
        self.note=W.QLabel("原始值为解码后的归一化轴；校准后再应用手柄死区。")
        self.note.setWordWrap(True)
        box.addWidget(self.note)
        self.tape = InputTape(project)
        box.addWidget(self.tape)
        self.next.clicked.connect(self.advance)
        self.cancel.clicked.connect(lambda:self.abort("已取消采样"))
        self.reset_button.clicked.connect(self.restore)
        self.axis.currentTextChanged.connect(self.describe)
        self.device_id.editingFinished.connect(self.confirm_device)
        self._load()
        self.controls()

    def _read_profiles(self):
        if not self.path.resolve().is_relative_to(self.project.root.resolve()):
            raise ValueError("校准文件须位于工程内")
        if not self.path.is_file():
            return {}
        doc=json.loads(self.path.read_text(encoding="utf8"))
        if doc.get("version") != 1 or not isinstance(doc.get("profiles"),dict):
            raise ValueError("校准文件版本或格式错误")
        profiles={}
        for source, rows in doc["profiles"].items():
            if not isinstance(rows,dict) or not rows.keys() <= set(AXES):
                raise ValueError("校准文件轴名无效")
            profiles[source]={a:AxisCalibration(**row) for a,row in rows.items()}
        return profiles

    def _load(self):
        try:
            self.profiles=self._read_profiles()
        except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
            self.note.setText(f"无法读取原校准，使用恒等映射。{exc}")

    def forget_identity(self):
        self.tape.lost("输入身份已更换")
        self.identity = self.raw = self.last_stamp = None
        self.abort("等待所选来源的新样本")
        self.source_label.setText("等待输入")
        for cell in self.raw_cells+self.norm_cells:
            cell.setText("—")

    def switch(self, device):
        self.tape.switch()
        if self.identity and self.identity.startswith("temporary/"):
            self.profiles.pop(self.identity,None)
        self.device_id.clear()
        self.confirmed_id = ""
        self.device_id.setVisible(type(device) is int)
        self.connection = uuid4().hex
        self.forget_identity()

    def confirm_device(self):
        checked = self.device_id.text().strip()
        if checked != self.confirmed_id:
            self.confirmed_id = checked
            self.forget_identity()

    def key(self, device, path, sample):
        if device == "sim":
            return "keyboard", "本地屏幕摇杆 / 键盘"
        if device == "snapshot":
            path=Path(path)
            project_path=path.resolve().is_relative_to(self.project.root.resolve())
            label=path.resolve().relative_to(self.project.root.resolve()) if project_path else path.resolve()
            ref=sha256(os.path.normcase(str(label)).encode("utf8")).hexdigest()
            return f"json/{ref}/{sample.session}", f"{path.name} · 会话 {sample.session[:8]}"
        checked=self.confirmed_id
        if checked:
            return f"xinput/id/{checked}", f"XInput {device+1} · 已填设备标识 {checked}"
        return "temporary/"+self.connection, f"XInput {device+1} · 此连接临时配置"

    def observe(self, device, path, sample):
        key, label=self.key(device,path,sample)
        if self.identity != key:
            self.abort("来源已切换，等待采样")
            self.identity=key
            self.describe()
        self.raw=sample
        stamp=sample.mono_ns if device=="snapshot" else snapshot_time_ns()
        self.last_stamp=stamp
        raw=sample.axes
        profile=self.profiles.get(key,{})
        norm=calibrate(raw,profile)
        self.tape.observe(device, key, label, path, sample, stamp, norm)
        if self.capture is not None:
            try:
                self.capture.add(sample,stamp)
            except ValueError as exc:
                self.abort(str(exc))
        if self.isVisible():
            age=max(0.,(snapshot_time_ns()-stamp)/1e6)
            when="采样" if device=="snapshot" else "读取"
            self.source_label.setText(f"{label}    {when}距今 {age:.0f} ms    使能{'按下' if sample.enable else '松开'}")
            for a, original, adjusted in zip(AXES,self.raw_cells,self.norm_cells):
                original.setText(f"{raw.get(a,0.):+.3f}")
                adjusted.setText(f"{norm[a]:+.3f}")
        self.controls()
        return PadState(norm,sample.enable)

    def unavailable(self, device, reason):
        self.tape.lost(reason)
        age="" if self.last_stamp is None else f"；距上次有效样本 {(snapshot_time_ns()-self.last_stamp)/1e6:.0f} ms"
        self.raw=None
        self.source_label.setText(f"输入不可用{age} · {reason}")
        for cell in self.raw_cells+self.norm_cells:
            cell.setText("—")
        if self.capture:
            self.abort("输入中断，已取消此次采样")
        if type(device) is int and self.identity:
            if self.identity.startswith("temporary/"):
                self.profiles.pop(self.identity,None)
            self.connection=uuid4().hex
            self.device_id.clear()
            self.confirmed_id=""
        self.identity=None
        self.controls()

    def controls(self):
        self.tape.busy = self.busy
        self.tape.calibrating = self.capture is not None
        self.tape.controls()
        locked = self.tape.recorder is not None or self.tape.is_replay
        ready=self.raw is not None and self.identity is not None and not self.busy and not locked
        self.next.setEnabled(ready)
        self.axis.setEnabled(not self.capture and not self.busy and not locked)
        self.direction.setEnabled(self.axis.isEnabled())
        self.device_id.setEnabled(self.axis.isEnabled())
        self.cancel.setEnabled(self.capture is not None)
        self.reset_button.setEnabled(ready and not self.capture and
                                     self.axis.currentText() in self.profiles.get(self.identity,{}))

    def abort(self, reason=""):
        self.capture=None
        self.next.setText("采集中位")
        if reason:
            self.note.setText(reason)
        self.controls()

    def describe(self):
        axis=self.axis.currentText()
        rule=self.profiles.get(self.identity,{}).get(axis)
        if rule:
            self.note.setText(f"{axis} 负端 {rule.low:+.3f}，中位 {rule.center:+.3f}，正端 {rule.high:+.3f}。")
        else:
            self.note.setText(f"{axis} 使用恒等映射。请选择该轴实际具备的行程方向。")
        self.controls()

    def store(self, axis, rule):
        if not self.identity:
            raise ValueError("请选择有有效输入的来源")
        temporary=self.identity.startswith("temporary/")
        profiles=self.profiles.copy() if temporary else self._read_profiles()
        updated=profiles.get(self.identity,{}).copy()
        if rule is not None:
            updated[axis]=rule
        else:
            updated.pop(axis,None)
        profiles[self.identity]=updated
        if not temporary:
            doc={"version":1,"profiles":{k:{a:asdict(r) for a,r in p.items()} for k,p in profiles.items() if p}}
            atomic_write(self.path,json.dumps(doc,ensure_ascii=False,indent=2).encode("utf8"))
            profiles.update({k:p for k,p in self.profiles.items() if k.startswith("temporary/")})
        self.profiles=profiles

    def restore(self):
        try:
            self.store(self.axis.currentText(),None)
            self.describe()
        except (OSError,ValueError,TypeError,AttributeError) as exc:
            self.note.setText(str(exc))

    def advance(self):
        if self.busy or self.raw is None or self.tape.recorder or self.tape.is_replay:
            return
        if self.capture is None:
            self.capture=AxisCapture(self.identity,self.axis.currentText(),self.direction.currentData())
            self.next.setText("转至行程采样")
            self.note.setText("松开摇杆或扳机，保持中位至少 0.25 秒，再开始行程采样。")
            self.controls()
            return
        if snapshot_time_ns()-self.last_stamp > 250_000_000:
            self.abort("输入已过期，请重新采集")
            return
        try:
            result=self.capture.finish()
            if result is None:
                self.next.setText("应用本轴校准")
                self.note.setText("缓慢扫遍所选方向，端点各停留片刻，持续至少 0.6 秒。")
                return
            self.store(self.capture.axis,result)
            self.abort()
            self.describe()
        except (OSError,ValueError,TypeError,AttributeError) as exc:
            self.note.setText(f"未应用。{exc}")
