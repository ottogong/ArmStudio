"""USB 手柄和原始摇杆助手。采集子进程独占 GLFW，主窗口只消费同一快照协议。"""
import json
from pathlib import Path
import sys

from PySide6 import QtCore as C, QtWidgets as W

from .gamepad import AXES
from .project import atomic_write
from .joystick_calibration import rule
from .workbench_joystick_calibration import RawAxisDialog


class JoystickAssistant(W.QDialog):
    def __init__(self, pad, *, worker_args=None):
        super().__init__(pad,C.Qt.WindowType.Window)
        self.pad = pad
        self.setWindowTitle("USB 手柄与自制摇杆")
        self.resize(620,525)
        self.output = pad.host.project.root/"runs"/"inputs"/"usb-gamepad.json"
        self.profiles = pad.host.project.root/"input"/"usb-mappings.json"
        self.worker_args = worker_args or ["-u","-m","studio.joystick_bridge","--worker"]
        self.process = C.QProcess(self)
        self.process.setWorkingDirectory(str(Path(__file__).resolve().parents[1]))
        env = C.QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING","utf-8")
        self.process.setProcessEnvironment(env)
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.readyReadStandardError.connect(self._stderr)
        self.process.errorOccurred.connect(lambda _:self.warn(self.process.errorString()))
        self.process.finished.connect(self._finished)
        self.buffer = b""
        self.state = "idle"
        self.selected_token = self.confirmed_token = None
        self.latest = self.pending_gesture = None
        self.slots = {}
        self.axis_rules = {}
        self.raw_wizard = None

        root = W.QVBoxLayout(self)
        top = W.QHBoxLayout()
        self.devices = W.QComboBox()
        self.devices.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.devices.setMinimumContentsLength(14)
        self.devices.currentIndexChanged.connect(self.choose_device)
        self.refresh = W.QPushButton("刷新设备")
        self.refresh.clicked.connect(self._list)
        top.addWidget(W.QLabel("USB 设备"))
        top.addWidget(self.devices,1)
        top.addWidget(self.refresh)
        root.addLayout(top)
        self.device_info = W.QLabel("正在枚举本机设备…")
        self.device_info.setWordWrap(True)
        root.addWidget(self.device_info)
        self.mode = W.QComboBox()
        self.mode.addItem("标准游戏手柄映射","standard")
        self.mode.addItem("自定义原始轴和按钮","raw")
        self.mode.currentIndexChanged.connect(self._mode_changed)
        root.addWidget(self.mode)
        self.mapping = W.QGroupBox("输入到沙盒的映射")
        grid = W.QGridLayout(self.mapping)
        self.bindings = {}
        for row,axis in enumerate(AXES):
            choice = W.QComboBox()
            inverse = W.QCheckBox("反向")
            detect = W.QPushButton("拨动识别")
            detect.clicked.connect(lambda _=False,k=axis:self._learn(k))
            calibrate = W.QPushButton("校准行程…")
            calibrate.setObjectName("calibrateRaw"+axis)
            calibrate.clicked.connect(lambda _=False,k=axis:self.calibrate_axis(k))
            choice.currentIndexChanged.connect(lambda _,k=axis:self.axis_rules.pop(k,None))
            self.bindings[axis] = (choice,inverse)
            grid.addWidget(W.QLabel(axis),row,0)
            grid.addWidget(choice,row,1)
            grid.addWidget(inverse,row,2)
            grid.addWidget(detect,row,3)
            grid.addWidget(calibrate,row,4)
        self.enable_button = W.QComboBox()
        detect = W.QPushButton("按键识别")
        detect.clicked.connect(lambda:self._learn("enable"))
        grid.addWidget(W.QLabel("使能键"),len(AXES),0)
        grid.addWidget(self.enable_button,len(AXES),1)
        grid.addWidget(detect,len(AXES),3)
        self.save_profile = W.QPushButton("保存该型号的映射")
        self.save_profile.clicked.connect(self._save)
        grid.addWidget(self.save_profile,len(AXES)+1,1)
        root.addWidget(self.mapping)
        self.raw = W.QLabel("选择设备后可查看原始输入。")
        self.raw.setWordWrap(True)
        self.raw.setTextFormat(C.Qt.TextFormat.PlainText)
        root.addWidget(self.raw)
        root.addStretch()
        path_row = W.QHBoxLayout()
        self.path = W.QLineEdit(str(self.output))
        self.path.setReadOnly(True)
        copy = W.QPushButton("复制路径")
        copy.clicked.connect(lambda:W.QApplication.clipboard().setText(str(self.output)))
        path_row.addWidget(W.QLabel("本机快照"))
        path_row.addWidget(self.path,1)
        path_row.addWidget(copy)
        root.addLayout(path_row)
        self.message = W.QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(C.Qt.TextFormat.PlainText)
        root.addWidget(self.message)
        actions = W.QHBoxLayout()
        self.start = W.QPushButton("开始发布")
        self.stop = W.QPushButton("停止发布")
        self.back = W.QPushButton("返回手柄窗口")
        self.start.clicked.connect(self._start)
        self.stop.clicked.connect(lambda:self.command("stop"))
        self.back.clicked.connect(self._back)
        for b in (self.start,self.stop,self.back):
            actions.addWidget(b)
        root.addLayout(actions)
        self._buttons()

    def open_assistant(self):
        self.show()
        self.raise_()
        self.activateWindow()
        self._list()

    def _list(self):
        if self.process.state()==C.QProcess.ProcessState.NotRunning:
            self.buffer = b""
            self.process.start(sys.executable,self.worker_args)
        elif self.process.state()==C.QProcess.ProcessState.Running:
            self.command("list")

    def command(self, op, **fields):
        if self.process.state()==C.QProcess.ProcessState.Running:
            self.process.write((json.dumps(dict(op=op,**fields))+"\n").encode("utf8"))

    def warn(self, message):
        self.message.setText(str(message))

    def _stderr(self):
        text = bytes(self.process.readAllStandardError()).decode("utf8","replace").strip()
        if text:
            self.warn(text[-600:])

    def _read(self):
        self.buffer += bytes(self.process.readAllStandardOutput())
        while b"\n" in self.buffer:
            line,self.buffer = self.buffer.split(b"\n",1)
            try:
                self._event(json.loads(line))
            except (ValueError,KeyError,TypeError) as exc:
                self.warn(f"设备助手数据无效 · {exc}")

    def _event(self, event):
        kind = event["type"]
        if kind=="devices":
            self.slots = {dev["token"]:dev for dev in event["devices"]}
            keep = self.selected_token if self.selected_token in self.slots else None
            self.devices.blockSignals(True)
            self.devices.clear()
            self.devices.addItem("选择 USB 手柄…" if self.slots else "未发现 USB 摇杆或游戏手柄", None)
            for token,dev in self.slots.items():
                self.devices.addItem(f"{dev['name']}  ·  槽 {dev['id']+1}",token)
            self.devices.setCurrentIndex(max(0,self.devices.findData(keep)) if keep else 0)
            self.devices.blockSignals(False)
            if self.selected_token != keep:
                self.choose_device()
            if not self.slots:
                self.device_info.setText("接入 USB 或已配对的手柄后，点“刷新设备”。")
            self._buttons()
        elif kind=="status":
            self.state = event["state"]
            self.confirmed_token = event.get("token")
            if self.raw_wizard and (self.state!="monitor" or self.confirmed_token!=self.selected_token):
                self.raw_wizard.reject()
            self.warn(event["message"])
            if self.state=="publishing" and Path(self.pad.file_path.text()) != self.output:
                self.pad.set_input_file(self.output)
            self._buttons()
        elif kind=="sample" and event.get("token")==self.selected_token:
            self.latest = event
            vals = "   ".join(f"{i} {x:+.2f}" for i,x in enumerate(event["raw_axes"]))
            buttons = ", ".join(str(i) for i,b in enumerate(event["raw_buttons"]) if b)
            self.raw.setText(f"轴  {vals or '无'}\n按下的按钮  {buttons or '无'}")
            if self.raw_wizard:
                self.raw_wizard.sample(event)
            elif self.mode.currentData()=="raw":
                preview=[]
                for key,(box,invert) in self.bindings.items():
                    i=box.currentData()
                    if i is not None and i<len(event["raw_axes"]):
                        x=event["raw_axes"][i]
                        if key in self.axis_rules:
                            x=rule(self.axis_rules[key]).value(x)
                        preview.append(f"{key} {(-x if invert.isChecked() else x):+.2f}")
                if preview:
                    self.raw.setText(self.raw.text()+"\n归一化  "+"   ".join(preview))
            self._learn_sample(event)
        elif kind=="error":
            self.warn(event["message"])
            self._buttons()

    def choose_device(self):
        if self.raw_wizard:
            self.raw_wizard.reject()
        self.axis_rules.clear()
        token = self.devices.currentData()
        self.selected_token = token
        self.confirmed_token = self.latest = self.pending_gesture = None
        self.raw.setText("正在等待设备采样…" if token else "请选择要监视的设备。")
        dev = self.slots.get(token)
        self.command("monitor",id=dev["id"] if dev else None,token=token)
        if dev:
            self.device_info.setText(f"{dev['axes']} 个原始轴  ·  {dev['buttons']} 个按钮  ·  GUID {dev['guid']}")
            self.mode.model().item(0).setEnabled(dev["standard"])
            self.mode.setCurrentIndex(0 if dev["standard"] else 1)
            for box,invert in self.bindings.values():
                self._indices(box,dev["axes"],"轴")
                invert.setChecked(False)
            self._indices(self.enable_button,dev["buttons"],"按钮")
            try:
                profile = self._profiles().get(dev["guid"])
                if profile:
                    self._restore(profile)
            except (OSError,KeyError,ValueError,TypeError) as exc:
                self.warn(f"设备映射未载入 · {exc}")
        self._buttons()

    @staticmethod
    def _indices(box,n,label):
        box.clear()
        box.addItem("未绑定",None)
        for i in range(n):
            box.addItem(f"{label} {i}",i)

    def _mode_changed(self):
        if self.raw_wizard:
            self.raw_wizard.reject()
        self.pending_gesture = None
        self._buttons()

    def _buttons(self):
        dev = self.selected_token in self.slots
        publishing = self.state == "publishing"
        self.devices.setEnabled(not publishing)
        self.mode.setEnabled(dev and not publishing)
        self.mapping.setVisible(dev and self.mode.currentData()=="raw")
        self.mapping.setEnabled(not publishing)
        self.start.setEnabled(dev and self.confirmed_token==self.selected_token and self.state=="monitor" and not self.raw_wizard)
        self.stop.setEnabled(publishing)
        self.back.setText("后台发布并返回" if publishing else "返回手柄窗口")

    def _learn(self, axis):
        if self.latest is None:
            self.warn("请等到有设备读数再识别")
            return
        self.pending_gesture = axis, self.latest
        self.warn("请按下并松开使能按钮。" if axis=="enable" else f"请向 {axis} 的正方向单独拨动一个轴。")

    def calibrate_axis(self,axis):
        if self.raw_wizard:
            self.raw_wizard.raise_()
            return
        dev=self.slots.get(self.selected_token)
        if not dev or not dev["guid"] or self.state!="monitor" or self.confirmed_token!=self.selected_token:
            self.warn("请先选择有 GUID 的设备，停止发布后在只读监看中校准。")
            return
        box,invert=self.bindings[axis]
        self.pending_gesture=None
        dlg=RawAxisDialog(self,axis,box.currentData(),self.selected_token)
        self.raw_wizard=dlg
        token=self.selected_token
        def measured(item):
            if token!=self.confirmed_token or self.state!="monitor":
                return
            if any(k!=axis and b.currentData()==item["index"] for k,(b,_) in self.bindings.items()):
                self.warn("识别到的物理轴已绑定到另一个输出，请先解除旧绑定。")
                return
            box.setCurrentIndex(box.findData(item["index"]))
            invert.setChecked(item["invert"])
            self.axis_rules[axis]=item["calibration"]
            c=self.axis_rules[axis]
            self.warn(f"{axis} 轴 {item['index']}：负端 {c['low']:+.3f}，中位 {c['center']:+.3f}，正端 {c['high']:+.3f}，中位带 ±{c['noise']:.3f}。保存映射后可复用。")
        def finished():
            self.raw_wizard=None
            self._buttons()
            dlg.deleteLater()
        dlg.measured.connect(measured)
        dlg.cleared.connect(lambda:self.axis_rules.pop(axis,None))
        dlg.finished.connect(finished)
        self._buttons()
        dlg.show()

    def _learn_sample(self, event):
        if self.pending_gesture is None:
            return
        target,initial = self.pending_gesture
        if target=="enable":
            pressed = [i for i,(a,b) in enumerate(zip(initial["raw_buttons"],event["raw_buttons"])) if not a and b]
            if len(pressed)!=1:
                return
            self.enable_button.setCurrentIndex(self.enable_button.findData(pressed[0]))
        else:
            changes = [(i,x-y) for i,(x,y) in enumerate(zip(event["raw_axes"],initial["raw_axes"])) if abs(x-y)>.35]
            if len(changes)!=1:
                return
            idx,delta = changes[0]
            box,invert = self.bindings[target]
            box.setCurrentIndex(box.findData(idx))
            invert.setChecked(delta<0)
        self.pending_gesture = None
        self.warn("已识别输入，可以继续配置其他轴。")

    def raw_mapping(self):
        axes = {axis:dict(index=box.currentData(),invert=invert.isChecked()) for axis,(box,invert)
                in self.bindings.items() if box.currentData() is not None}
        button = self.enable_button.currentData()
        if not axes or button is None:
            raise ValueError("自定义映射需要至少一个输入轴和一个使能按钮")
        if len({v["index"] for v in axes.values()}) != len(axes):
            raise ValueError("同一个原始轴只能绑定到一个输出轴")
        config=dict(enable_button=button,axes=axes)
        if self.axis_rules:
            dev=self.slots[self.selected_token]
            for key,data in self.axis_rules.items():
                axes[key]["calibration"]=data.copy()
            config.update(device_guid=dev["guid"],layout=[dev["axes"],dev["buttons"]])
        return config

    def _profiles(self):
        if not self.profiles.is_file():
            return {}
        profiles = json.loads(self.profiles.read_text(encoding="utf8"))
        if not isinstance(profiles,dict):
            raise ValueError("USB 映射文件应为按设备 GUID 保存的对象")
        return profiles

    def _restore(self, profile):
        dev=self.slots[self.selected_token]
        if not isinstance(profile,dict) or not isinstance(profile.get("axes"),dict):
            raise ValueError("设备映射需要按输出轴登记通道")
        for key,item in profile["axes"].items():
            if (not isinstance(item,dict) or key not in self.bindings or type(item.get("index")) is not int or not 0<=item["index"]<dev["axes"]
                    or type(item.get("invert",False)) is not bool):
                raise ValueError("映射中的物理通道或反向设置无效")
            if "calibration" in item:
                if profile.get("device_guid")!=dev["guid"] or profile.get("layout")!=[dev["axes"],dev["buttons"]]:
                    raise ValueError("已保存校准与当前设备身份或通道布局不符")
                rule(item["calibration"])
        if type(profile["enable_button"]) is not int or not 0<=profile["enable_button"]<dev["buttons"]:
            raise ValueError("已保存的使能键在当前设备上不可用")
        self.enable_button.setCurrentIndex(max(0,self.enable_button.findData(profile["enable_button"])))
        for axis,item in profile["axes"].items():
            box,invert = self.bindings[axis]
            box.setCurrentIndex(max(0,box.findData(item["index"])))
            invert.setChecked(item.get("invert",False))
            if "calibration" in item:
                self.axis_rules[axis]=item["calibration"].copy()
        self.mode.setCurrentIndex(1)

    def _save(self):
        try:
            profile = self.raw_mapping()
            guid = self.slots[self.selected_token]["guid"]
            if not guid:
                raise ValueError("未收到设备 GUID，此次映射可在本次连接使用")
            profiles = self._profiles()
            profiles[guid] = profile
            atomic_write(self.profiles,(json.dumps(profiles,indent=2)+"\n").encode("utf8"))
            self.warn("已保存此 GUID 对应的轴布局。下次仍需选择设备并开始发布。")
        except (OSError,TypeError,ValueError,KeyError) as exc:
            self.warn(exc)

    def _start(self):
        try:
            mode = self.mode.currentData()
            payload = dict(path=str(self.output),mode=mode)
            if mode=="raw":
                payload["mapping"] = self.raw_mapping()
            self.command("start",**payload)
            self.start.setEnabled(False)
        except ValueError as exc:
            self.warn(exc)

    def _back(self):
        self.hide()
        self.pad.raise_()
        self.pad.activateWindow()
        if self.state=="publishing":
            self.pad.status.setText("USB 手柄正在发布。点“启用控制并运行仿真”，回中后按住使能键。")

    def _finished(self,*_):
        self._read()
        if self.raw_wizard:
            self.raw_wizard.reject()
        self.state = "idle"
        self.selected_token = self.confirmed_token = None
        self.slots = {}
        self.devices.blockSignals(True)
        self.devices.clear()
        self.devices.blockSignals(False)
        self.latest = self.pending_gesture = None
        self.axis_rules.clear()
        self._buttons()

    def shutdown(self):
        if self.process.state()!=C.QProcess.ProcessState.NotRunning:
            self.command("quit")
            self.process.closeWriteChannel()
            if not self.process.waitForFinished(700):
                self.process.kill()
                self.process.waitForFinished(350)

    def closeEvent(self,event):
        self.shutdown()
        super().closeEvent(event)
