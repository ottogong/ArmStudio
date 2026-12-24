"""Presentation only. All device state and authority live in HardwareService."""
from PySide6 import QtCore as C, QtWidgets as W

from .interface_resources import theme
from .hardware.catalog import DRIVERS
from .hardware.descriptions import allowed, confirmations
from .hardware_fields import make_field, read_field
from .hardware.contracts import DeviceError
from .hardware_text import tr, THEMES


def _ask(parent, title, detail):
    buttons = W.QMessageBox.StandardButton
    return W.QMessageBox.question(parent, title, detail, buttons.Yes | buttons.No, buttons.No) == buttons.Yes


def _target(service, language):
    status = service.status()
    kind = "mock" if status["is_mock"] else "physical"
    return f'{tr(kind, language)} · {service.capabilities()["name"]} · {status["port"]}'


def confirm_motion(parent, service, operation, params, language="zh"):
    """No default affirmative response. Display the requested parameters, never a command string."""
    title = _target(service, language)
    current = service.status()["connection_id"]
    description = service.capabilities()["motion_modes"][operation]
    fields = [f"{tr(k, language)} = {tr(str(params[k]), language)}" for k in description["fields"]]
    rules = confirmations(description, params)
    if not rules:
        return False
    for rule in rules:
        detail = "\n".join([tr(operation, language), *fields, "", tr(rule["prompt"], language),
                            tr("safety", language)])
        if not _ask(parent, title, detail):
            return False
    return current == service.status()["connection_id"]


def confirm_run(host, path):
    language = getattr(getattr(host, "interface", None), "language", "zh")
    details = f'{host.project.root.name} / {path.name}\n{path}\n\n{tr("script_prompt", language)}'
    return _ask(host, _target(host.hardware, language), details)


def _label():
    item = W.QLabel()
    item.setTextFormat(C.Qt.TextFormat.PlainText)
    item.setWordWrap(True)
    item.setTextInteractionFlags(C.Qt.TextInteractionFlag.TextSelectableByMouse)
    return item


def summary(status, lang="zh"):
    key = "script_owned" if status["script_owned"] else "enabled" if status["enabled"] else "readonly"
    return " · ".join((tr("mock" if status["is_mock"] else "physical",lang), status["device_id"],
                       tr(status["state"],lang), tr(key,lang)))


class DevicePanel(W.QDialog):
    def __init__(self, host, key):
        super().__init__(host)
        self.host, self.service, self.key = host, host.hardware, key
        self.resize(470, 540)
        self.layout_box = W.QVBoxLayout(self)
        self.buttons = {}
        self._translated = {}
        self._caps_id = None
        self._seen = 0
        self.language = W.QComboBox()
        self.language.addItem("简体中文", "zh")
        self.language.addItem("English", "en")
        self.language.currentIndexChanged.connect(self._language_changed)
        header = W.QHBoxLayout()
        self.banner = _label()
        self.banner.setObjectName("deviceStatus")
        header.addWidget(self.banner, 1)
        header.addWidget(self.language)
        self.layout_box.addLayout(header)
        self.details = _label()
        self.layout_box.addWidget(self.details)
        if key == "hardware":
            self._device_form()
        elif key == "hardware_motion":
            self._motion_form()
        else:
            self._log_form()
        self.notice = _label()
        self.layout_box.addWidget(self.notice)
        self.fault = _label()
        self.layout_box.addWidget(self.fault)
        if key in ("hardware", "hardware_motion"):
            self.layout_box.addStretch()
            row = W.QHBoxLayout()
            self.layout_box.addLayout(row)
            self._button(row, "stop", self.service.stop)
            self._button(row, "release", self.service.release)
            self._message("safety")
        self.set_theme("standard")
        self.retranslate()
        self.timer = C.QTimer(self, interval=100)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

    def _language_changed(self):
        self.retranslate()
        interface = getattr(self.host, "interface", None)
        if interface is not None and interface.language != self.language.currentData():
            interface.set_language(self.language.currentData())

    def set_language(self, code):
        with C.QSignalBlocker(self.language):
            self.language.setCurrentIndex(self.language.findData(code))
        self.retranslate()

    def set_theme(self, name):
        if name in ("light", "dark"):
            color = theme(name)["error"]
            self.setStyleSheet(f"QPushButton#stop {{color: {color}; font-weight: bold;}} "
                               "QLabel#deviceStatus {font-weight: 600;}")
        else:
            self.setStyleSheet(THEMES[name])

    def text(self, name):
        return tr(name, self.language.currentData())

    def _button(self, layout, key, callback):
        button = W.QPushButton()
        button.setAutoDefault(False)
        button.setObjectName(key)
        button.clicked.connect(lambda: self._invoke(callback))
        self.buttons[key] = button
        self._translated[button] = key
        layout.addWidget(button)

    def _message(self, key):
        item = _label()
        self._translated[item] = key
        self.layout_box.addWidget(item)

    def _invoke(self, callback):
        self.notice.clear()
        try:
            callback()
        except DeviceError as e:
            self.notice.setText(self.text(e.code) + " " + e.detail)
        except (RuntimeError, ValueError, OSError) as e:
            self.notice.setText(str(e))
        self.refresh()

    def _device_form(self):
        self.device, self.port = W.QComboBox(), W.QComboBox()
        for key, spec in DRIVERS.items():
            self.device.addItem(spec.label, key)
        self.device.setCurrentIndex(self.device.findData(self.service.capabilities()["id"]))
        self.layout_box.addWidget(self.device)
        row = W.QHBoxLayout()
        self.layout_box.addLayout(row)
        row.addWidget(self.port, 1)
        self._button(row, "discover", self.scan)
        self._button(self.layout_box, "connect", self.connect_or_close)
        self._button(self.layout_box, "enable", self.toggle_permission)
        self._button(self.layout_box, "script", self.run_script)
        self.capability = _label()
        self.layout_box.addWidget(self.capability)
        self.device.currentIndexChanged.connect(lambda: self._invoke(self.select))

    def select(self):
        self.port.clear()
        self.service.select(DRIVERS[self.device.currentData()].create(""))

    def scan(self):
        spec = DRIVERS[self.device.currentData()]
        self.port.clear()
        self.port.addItem(self.text("select"), None)
        for port in spec.discover():
            self.port.addItem(port, port)

    def connect_or_close(self):
        if self.service.status()["state"] in ("disconnected", "fault"):
            spec = DRIVERS[self.device.currentData()]
            if spec.discover and not self.port.currentData():
                raise ValueError(self.text("select"))
            self.service.select(spec.create(self.port.currentData()))
            self.service.connect()
        else:
            self.service.disconnect()

    def toggle_permission(self):
        status = self.service.status()
        if status["enabled"]:
            self.service.enable(False)
        elif status["is_mock"] or _ask(self, _target(self.service, self.language.currentData()),
                                       self.text("enable_prompt")):
            if status["connection_id"] == self.service.status()["connection_id"]:
                self.service.enable(True)

    def run_script(self):
        editor = self.host.workbenches.get("editor") or self.host.show_tool("editor", floating=True)
        editor.run(device_control=True)

    def _motion_form(self):
        self.action = W.QComboBox()
        self.layout_box.addWidget(self.action)
        self.action.currentIndexChanged.connect(self._rebuild)
        self.form = W.QFormLayout()
        self.form.setRowWrapPolicy(W.QFormLayout.RowWrapPolicy.WrapLongRows)
        self.layout_box.addLayout(self.form)
        self._button(self.layout_box, "hold", lambda: self.execute("hold"))
        self._button(self.layout_box, "start", lambda: self.execute(self.action.currentData()))
        self.limits = _label()
        self.layout_box.addWidget(self.limits)
        self.fields = {}

    def _rebuild(self):
        while self.form.rowCount():
            self.form.removeRow(0)
        self.fields = {}
        action = self.action.currentData()
        description = self.service.capabilities()["motion_modes"].get(action, {})
        for name, spec in description.get("fields", {}).items():
            field = make_field(name, spec, self.text)
            self.fields[name] = field
            self.form.addRow(self.text(name), field)

    def execute(self, action):
        caps = self.service.capabilities()
        if self._caps_id != (caps["id"], tuple(caps["joints"])) or action not in caps["motion_modes"]:
            raise DeviceError("unsupported")
        description = caps["motion_modes"][action]
        params = {k: read_field(self.fields[k]) for k in description["fields"]}
        if not allowed(description, params):
            raise DeviceError("invalid")
        for rule in confirmations(description, params):
            params[rule["field"]] = True
        self.service.check_start(action, params)
        if not self.service.status()["is_mock"] and not confirm_motion(
                self, self.service, action, params, self.language.currentData()):
            return
        self.service.start(action, params)

    def _log_form(self):
        self.log = W.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        self.layout_box.addWidget(self.log, 1)
        self._message("log_limit")
        self._button(self.layout_box, "save", self.export)

    def export(self):
        path, _ = W.QFileDialog.getSaveFileName(self, self.text("save"), self.key+".jsonl", "JSONL (*.jsonl)")
        if path:
            self.service.export_records(path, wire=self.key == "hardware_log")
            self.notice.setText(path)

    def retranslate(self):
        self.setWindowTitle(self.text(self.key))
        for item, key in self._translated.items():
            item.setText(self.text(key))
        if self.key == "hardware_motion":
            for i in range(self.action.count()):
                self.action.setItemText(i, self.text(self.action.itemData(i)))
            for name, field in self.fields.items():
                self.form.labelForField(field).setText(self.text(name))
                if not isinstance(field, W.QComboBox):
                    continue
                for i in range(field.count()):
                    field.setItemText(i, self.text(str(field.itemData(i))))
        if self.key == "hardware" and self.port.count():
            self.port.setItemText(0, self.text("select"))
        self.refresh()

    def refresh(self):
        status = self.service.status()
        caps = self.service.capabilities()
        state, d = status["state"], status["telemetry"]
        active = state in ("connected", "holding")
        manual = status["enabled"] and not status["script_owned"]
        self.banner.setText(summary(status, self.language.currentData()))
        axes = status["active_drives"]
        drives = self.text("unknown" if axes is None else "released")
        if axes:
            drives = self.text("energized")+" "+", ".join(axes)
        info = [status["port"], self.text(status["action"])]
        for field, unit in caps["state_fields"].items():
            if field in d:
                value = d[field]
                if isinstance(value, float):
                    value = f"{value:.3g}"
                info.append(f"{self.text(field)} {value} {unit}".strip())
        if not d and state == "running":
            info.append(self.text("awaiting"))
        if d.get("total"):
            info.append(f'{d.get("index",0)} / {d["total"]}')
        self.details.setText(" · ".join(filter(None, info))+"\n"+f'{self.text("drivers")} {drives}')
        self.fault.setText((self.text(status["error_code"])+" "+status["fault"]).strip())
        if self.key == "hardware":
            free = state in ("disconnected", "fault")
            self.device.setEnabled(free)
            spec = DRIVERS[self.device.currentData()]
            for widget in (self.port, self.buttons["discover"]):
                widget.setVisible(spec.discover is not None)
                widget.setEnabled(free)
            self.buttons["connect"].setText(self.text("connect" if free else "disconnect"))
            self.buttons["connect"].setEnabled(state != "stopping")
            self.buttons["enable"].setText(self.text("disable" if status["enabled"] else "enable"))
            self.buttons["enable"].setEnabled(status["enabled"] or state == "connected")
            self.buttons["script"].setEnabled(manual and state == "connected" and not self.host.runner.active)
            version = self.text("verified" if active or state == "running" else "expected")
            link = " · ".join(str(caps[k]) for k in ("name", "kind", "transport", "baud") if caps[k] is not None)
            self.capability.setText(link + "\n" + version + " " + caps["firmware"] + " · "
                                    + ", ".join(f"{n} ({axis['unit']})" for n, axis in caps["axes"].items()) + "\n"
                                    + " · ".join(map(self.text, caps["actions"]))
                                    + "\n" + ", ".join(map(self.text, caps["sensors"]))
                                    + ("\n"+self.text("offline") if caps["is_mock"] else ""))
        elif self.key == "hardware_motion":
            self.limits.setText(self.text(caps["limits"]))
            identity = (caps["id"], tuple(caps["joints"]))
            if self._caps_id != identity:
                self._caps_id = identity
                self.action.clear()
                for operation in self.service.presets():
                    self.action.addItem(self.text(operation), operation)
            self.buttons["hold"].setVisible("hold" in caps["actions"])
            self.buttons["hold"].setEnabled(manual and state == "connected" and "hold" in caps["actions"])
            mode = caps["motion_modes"].get(self.action.currentData())
            valid = mode and allowed(mode, {k: read_field(v) for k, v in self.fields.items()})
            if not valid:
                self.limits.setText(self.text("invalid")+"\n"+self.limits.text())
            self.buttons["start"].setEnabled(bool(manual and active and valid))
        elif self._seen != self.service.record_count() and self.isVisible():
            self._seen = self.service.record_count()
            for row in self.service.recent_events(self.key == "hardware_log", 500, self.log.property("since") or 0):
                self.log.appendPlainText(row["timestamp"]+" "+row["event"]+" "+row["summary"])
                self.log.setProperty("since", row["seq"])
        for key in ("release", "stop"):
            if key in self.buttons:
                self.buttons[key].setEnabled((active or state == "running") and key in caps["actions"])
