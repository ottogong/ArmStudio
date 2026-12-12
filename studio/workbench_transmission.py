"""V2 传动和试验载荷参数，复用主窗口的工程变更与重置流程。"""
from math import degrees, radians

from PySide6 import QtCore as C, QtWidgets as W

from .transmission import AXES, DEFAULTS, NOMINAL, settings


def _mode(config):
    if not config["enabled"]:
        return "直接位置控制"
    return f'传动开启，附加 {config["payload_kg"] * 1000:.2f} g'


def _owner(host):
    s = host.session
    instruments = host.workbenches.get("instruments")
    if (host.runner.active or s.teach.active or s.recording_reference()
            or (instruments and instruments.recording)):
        return "请先结束脚本、示教或录像，再调整传动参数"
    planner = host.workbenches.get("planning")
    if planner and (planner.worker or planner.shadow_job or (planner.execution and not planner.execution.done)):
        return "请先结束路径试算或执行"
    if s.trajectory_active:
        return "请先结束当前轨迹，暂停轨迹仍然保留控制权"
    pad = host.workbenches.get("gamepad")
    if pad and pad.jog.phase != "off":
        return "请先停用手柄，再调整传动参数"
    if host.tip_drag.trial.active:
        return "请先收起三维试走，再调整传动参数"
    if host.placement.active or host.viewport.tools.measuring or host.tip_drag.dragging:
        return "请先结束场景摆放、测量或拖动"
    return ""


class _Notice(C.QObject):
    """A short title prefix leaves the narrow status bar to position and contacts."""
    def __init__(self, host):
        super().__init__(host)
        self.decorated = None
        host.display_timer.timeout.connect(self.sync)

    def sync(self):
        host = self.parent()
        s = host.session
        title = host.windowTitle()
        if title != self.decorated:
            self.base = title
        config = s.engine.drive_config
        if config is not None and s.engine.project is not s.project:
            label = f'传动 {config["payload_kg"] * 1000:g} g' if config["enabled"] else "直接控制"
            self.decorated = f"【本次试用 · {label}】{self.base}"
        else:
            self.decorated = None
        if title != (self.decorated or self.base):
            host.setWindowTitle(self.decorated or self.base)


class TransmissionDialog(W.QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.session = host.session
        self.initial_engine = host.session.engine
        self.saved = settings(host.project.data.get("transmission", {}))
        current = self.session.transmission()
        self.current = current
        temporary = self.saved != current
        legacy = "transmission" not in host.project.data
        if not hasattr(host, "_transmission_notice"):
            host._transmission_notice = _Notice(host)
        host._transmission_notice.sync()
        self.setWindowTitle("V2 传动与负载")
        self.setObjectName("transmissionDialog")
        self.setMinimumWidth(450)
        outer = W.QVBoxLayout(self)
        header = W.QHBoxLayout()
        self.status = W.QLabel()
        self.status.setObjectName("transmissionStatus")
        self.status.setStyleSheet("font-weight:600; color:#154e87")
        stored = "旧版直接位置控制" if legacy else _mode(self.saved)
        self.status.setText(f"本次试用 · {_mode(current)}\n工程设置 · {stored}" if temporary
                            else f"使用工程设置 · {stored}")
        header.addWidget(self.status, 1)
        self.quick = W.QPushButton("试用设计估算")
        self.quick.setObjectName("tryEstimatedTransmission")
        self.quick.setToolTip("本次仿真使用空载、80°/s、240°/s²、1.1 N·m，复位但不保存")
        self.quick.clicked.connect(lambda: self.switch(dict(DEFAULTS, enabled=True)))
        self.quick.setVisible(legacy and not temporary)
        header.addWidget(self.quick)
        self.restore = W.QPushButton("恢复工程设置")
        self.restore.setObjectName("restoreTransmission")
        self.restore.clicked.connect(lambda: self.switch(self.saved))
        self.restore.setVisible(temporary)
        header.addWidget(self.restore)
        outer.addLayout(header)
        note = W.QLabel("切换会复位仿真。试用参数不会随普通保存、另存或重开工程带入。")
        note.setWordWrap(True)
        outer.addWidget(note)
        scroll = W.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(W.QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(C.Qt.ScrollBarAlwaysOff)
        form = W.QWidget()
        layout = W.QVBoxLayout(form)
        layout.setContentsMargins(0, 2, 3, 2)
        layout.setSizeConstraint(W.QLayout.SetMinimumSize)
        scroll.setWidget(form)
        outer.addWidget(scroll, 1)
        self.enabled = W.QCheckBox("启用 J1/J2 传动估算（限速、加减速、齿隙、限矩）")
        self.enabled.setObjectName("transmissionEnabled")
        layout.addWidget(self.enabled)
        self.fields = {}
        self.controls = W.QGroupBox("输出轴参数")
        grid = W.QGridLayout(self.controls)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        for col, axis in enumerate(AXES, 1):
            title = W.QLabel("肩轴 J1" if axis == "J1" else "肘轴 J2")
            title.setAlignment(C.Qt.AlignCenter)
            grid.addWidget(title, 0, col)
        for row, (key, name, lo, hi, decimals) in enumerate((
                ("backlash_rad", "换向总齿隙 (°)", 0, 10, 4),
                ("speed_rad_s", "最高指令速度 (°/s)", .01, 3600, 2),
                ("acceleration_rad_s2", "指令加减速度 (°/s²)", .01, 36000, 2),
                ("torque_nm", "输出力矩上限 (N·m)", .001, 4, 3)), 1):
            grid.addWidget(W.QLabel(name), row, 0)
            for col, axis in enumerate(AXES, 1):
                field = W.QDoubleSpinBox()
                field.setObjectName(axis + "_" + key)
                field.setDecimals(decimals)
                field.setRange(lo, 3 if key == "torque_nm" and axis == "J2" else hi)
                field.setSingleStep(.01 if key in ("torque_nm", "backlash_rad") else 5)
                field.setAlignment(C.Qt.AlignRight)
                saved_value = self.saved[axis][key]
                if current[axis][key] != saved_value:
                    original = saved_value if key == "torque_nm" else degrees(saved_value)
                    field.setToolTip(f"工程设置为 {original:.{decimals}f}" if self.saved["enabled"]
                                     else "工程采用直接位置控制，此项仅在启用传动时生效")
                    field.setStyleSheet("QDoubleSpinBox:enabled {color:#154e87; font-weight:600}")
                self.fields[axis, key] = field
                grid.addWidget(field, row, col)
        self.load = W.QDoubleSpinBox()
        self.load.setObjectName("payloadGrams")
        self.load.setToolTip("原装 V2 只有两节臂和传动，端面无执行器。裸臂保持 0 g。")
        self.load.setRange(0, 5000)
        self.load.setDecimals(2)
        self.load.setSingleStep(25)
        self.load.setAlignment(C.Qt.AlignRight)
        grid.addWidget(W.QLabel("端面中心附加质量 (g)"), 5, 0)
        grid.addWidget(self.load, 5, 1, 1, 2)
        layout.addWidget(self.controls)
        self.enabled.toggled.connect(self.controls.setEnabled)
        self.readings_box = readings = W.QGroupBox("当前仿真反馈")
        feedback = W.QGridLayout(readings)
        for col, text in enumerate(("轴", "反馈角", "目标减反馈", "位置越界量")):
            feedback.addWidget(W.QLabel(text), 0, col)
        self.readings = {}
        for row, axis in enumerate(AXES, 1):
            feedback.addWidget(W.QLabel(axis), row, 0)
            self.readings[axis] = [W.QLabel() for _ in range(3)]
            for col, field in enumerate(self.readings[axis], 1):
                field.setObjectName(axis + ("Feedback", "Error", "Overrun")[col-1])
                feedback.addWidget(field, row, col)
        layout.addWidget(readings)
        self.monitor = C.QTimer(self, interval=100)
        self.monitor.timeout.connect(self.observe)
        note = W.QLabel("16 齿小轮与 56 齿输出轮反向转动。CAD 名义总齿隙为 0.15 mm，折算约 0.246°。"
                       "速度、加速度与力矩为试算值。附加质量只参与动力学。软限位允许反馈短暂越界。")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch()
        self.pause = W.QPushButton("暂停仿真后调整")
        self.pause.setObjectName("pauseTransmission")
        self.pause.clicked.connect(self.pause_run)
        outer.addWidget(self.pause)
        self.error = W.QLabel()
        self.error.setStyleSheet("color:#a3201b")
        self.error.setWordWrap(True)
        self.error.setVisible(False)
        outer.addWidget(self.error)
        buttons = W.QDialogButtonBox()
        defaults = buttons.addButton("设计估算", W.QDialogButtonBox.ResetRole)
        defaults.setToolTip("将表格填入空载估算值，可继续修改，尚不应用")
        defaults.clicked.connect(lambda: self.load_values(dict(DEFAULTS, enabled=True)))
        buttons.addButton("取消", W.QDialogButtonBox.RejectRole)
        self.save = buttons.addButton("保存到工程并重置", W.QDialogButtonBox.ActionRole)
        self.save.setObjectName("applyTransmission")
        self.save.clicked.connect(self.apply)
        self.trial = buttons.addButton("本次仿真试用", W.QDialogButtonBox.ActionRole)
        self.trial.setObjectName("tryTransmission")
        self.trial.setToolTip("应用表中的修改，复位仿真，工程文件保持原样")
        self.trial.setStyleSheet("QPushButton:enabled {background:#145da5; color:white}"
                                "QPushButton:enabled:hover {background:#104a87}")
        self.trial.clicked.connect(lambda: self.switch(self.values()))
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        # Return in a numerical field must never write project.json.
        for button in self.findChildren(W.QPushButton):
            button.setAutoDefault(False)
        self.load_values(current)
        self.enabled.toggled.connect(self.buttons)
        for field in (self.load, *self.fields.values()):
            field.valueChanged.connect(self.buttons)
        self.observe()
        self.monitor.start()
        self.finished.connect(self.monitor.stop)
        size = self.screen().availableGeometry()
        self.resize(min(526, size.width()-24), min(563, size.height()-65))

    def blocked(self):
        if self.host.session is not self.session or self.session.engine is not self.initial_engine:
            return "仿真已切换，请关闭并重新打开传动窗口"
        return _owner(self.host)

    def pause_run(self):
        if not self.blocked() and self.session.status == "running":
            self.host._transport("pause")
            self.observe()

    def buttons(self):
        free = not self.blocked() and self.session.status != "running"
        draft = self.values()
        self.readings_box.setTitle("当前仿真反馈 · 修改尚未应用" if draft != self.current else "当前仿真反馈")
        self.trial.setEnabled(free and draft != self.current)
        self.save.setEnabled(free and draft != self.saved)
        self.quick.setEnabled(free and draft == self.current)
        self.restore.setEnabled(free)

    def observe(self):
        reason = self.blocked()
        running = self.session.status == "running"
        self.pause.setVisible(running and not reason)
        self.buttons()
        if reason:
            self.error.setText(reason)
            self.error.show()
            return
        joints = self.session.joints()
        for axis, fields in self.readings.items():
            joint = joints[axis]
            drive = joint["drive"]
            fields[0].setText(f'{degrees(joint["value"]):.3f}°')
            fields[1].setText(f'{degrees(drive["tracking_error_rad"]):+.3f}°')
            excess = degrees(drive["limit_excess_rad"])
            if abs(excess) <= 1e-8:
                fields[2].setText("范围内")
            else:
                side = "高于上限" if excess > 0 else "低于下限"
                fields[2].setText(f"{side} {abs(excess):.4g}°")

    def load_values(self, config):
        self.source = config
        self.enabled.setChecked(config["enabled"])
        self.controls.setEnabled(config["enabled"])
        self.load.setValue(config["payload_kg"] * 1000)
        for (axis, key), field in self.fields.items():
            value = config[axis][key]
            field.setValue(value if key == "torque_nm" else degrees(value))
        self.displayed = {k: field.value() for k, field in self.fields.items()}
        self.displayed_load = self.load.value()
        self.buttons()

    def values(self):
        mass = self.source["payload_kg"] if self.displayed_load == self.load.value() else self.load.value() / 1000
        config = dict(enabled=self.enabled.isChecked(), payload_kg=mass)
        for axis in AXES:
            config[axis] = {}
            for key in NOMINAL:
                value = self.fields[axis, key].value()
                if value == self.displayed[axis, key]:
                    config[axis][key] = self.source[axis][key]
                else:
                    config[axis][key] = value if key == "torque_nm" else radians(value)
        return config

    def apply(self):
        self.switch(self.values(), save=True)

    def switch(self, config, *, save=False):
        host = self.host
        try:
            if reason := self.blocked():
                raise ValueError(reason)
            if self.session.status == "running":
                raise ValueError("请先暂停仿真")
            if save:
                host._change(lambda p: p.data.update(transmission=config))
                meaning = "已保存到工程"
            else:
                self.session.transmission(config)
                host.tip_drag.rebind()
                host._transport("pause")
                host._joint_selected(host.joint_select.currentText())
                meaning = "已恢复工程设置" if config == self.saved else "本次仿真试用，未写入工程"
            host._transmission_notice.sync()
            host.log(f"V2 · {meaning} · {_mode(config)} · 已复位")
        except (OSError, ValueError, RuntimeError) as exc:
            self.error.setText(f"未应用 · {exc}")
            self.error.show()
            return
        self.accept()


def configure_transmission(host):
    if reason := _owner(host):
        raise ValueError(reason)
    if host.session.engine.drive_config is None:
        raise ValueError("请从入门示例库打开 V2 双轴裸臂，或选择已有的同款工程")
    dlg = TransmissionDialog(host)
    try:
        return dlg.exec()
    finally:
        dlg.deleteLater()
