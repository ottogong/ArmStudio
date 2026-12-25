"""Presentation only. All device state and authority live in HardwareService."""
from PySide6 import QtCore as C, QtWidgets as W

from .interface_resources import theme
from .hardware.catalog import DRIVERS
from .hardware.descriptions import allowed, confirmations
from .hardware_fields import make_field, read_field
from .hardware.contracts import DeviceError
from .hardware_text import tr, THEMES
from .hardware.d2f_model import ELBOW_ACTION, ELBOW_ID, elbow_capabilities, result_values
from .hardware import u3_model, wg2_model


def _u3_plan(operation, values, text, firmware):
    if operation in ("u3_line", "u3_grasp"):
        xyw = u3_model.feed_preview(operation, values, firmware)
        note = "u3_cube" if operation == "u3_grasp" else "u3_empty"
        if firmware == "U3V2" and operation == "u3_grasp":
            note = "u3_empty_cycle"
        parts = [text("u3_plan").format(*xyw), text(note)]
        if firmware == "U3V2":
            parts.append(text("u3_bearing_hint"))
        return "\n".join(parts)
    if operation == "u3_j2" and values["angle"] == 90:
        return text("d2f_span_prompt")
    angle = values["angle"]
    return text("u3_joint_plan").format("5.14" if angle == 5 else angle,
                                        text("u3_t" if angle < 20 else "u3_q"),
                                        4 if angle == 15 else 2.5)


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
    fields = [f"{tr(spec.get('label', k), language)} = {tr(str(params[k]), language)}"
              for k, spec in description["fields"].items()]
    rules = confirmations(description, params)
    if not rules:
        return False
    for rule in rules:
        span = operation in (ELBOW_ACTION, "u3_j2") and params.get("angle") == 90
        prompt = "d2f_span_prompt" if span else rule["prompt"]
        if operation.startswith("u3_"):
            fields.append(tr("u3_limits", language))
            if not span:
                fields.append(_u3_plan(operation, params, lambda key: tr(key, language),
                                       service.capabilities()["firmware"]))
        detail = "\n".join([tr(operation, language), *fields, "", tr(prompt, language),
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
    return " · ".join((tr("mock" if status["is_mock"] else "physical",lang), tr(status["device_id"], lang),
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
        self.readout = _label()
        self.layout_box.addWidget(self.readout)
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
        self.outcome_title = _label()
        self.layout_box.addWidget(self.outcome_title)
        self.outcomes = W.QTableWidget(0, 4)
        self.outcomes.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.outcomes.verticalHeader().hide()
        self.outcomes.horizontalHeader().setMinimumSectionSize(40)
        self.outcomes.horizontalHeader().setSectionResizeMode(W.QHeaderView.Stretch)
        self.outcomes.setMinimumWidth(0)
        self.outcomes.setSizeAdjustPolicy(W.QAbstractScrollArea.AdjustIgnored)
        self.layout_box.addWidget(self.outcomes)
        self._results_key = None
        self.fields = {}

    def _rebuild(self):
        while self.form.rowCount():
            self.form.removeRow(0)
        self.fields = {}
        action = self.action.currentData()
        description = self.service.capabilities()["motion_modes"].get(action, {})
        for name, spec in description.get("fields", {}).items():
            field = make_field(name, spec, self.text)
            if name == "bearing" and isinstance(field, W.QSpinBox):
                field.setWrapping(True)
                field.valueChanged.connect(self.refresh)
            self.fields[name] = field
            self.form.addRow(self.text(spec.get("label", name)), field)
            if description.get("hold") == "group":
                field.currentIndexChanged.connect(self.refresh)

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
                mode = self.service.capabilities()["motion_modes"].get(self.action.currentData(), {})
                spec = mode.get("fields", {}).get(name, {})
                self.form.labelForField(field).setText(self.text(spec.get("label", name)))
                if not isinstance(field, W.QComboBox):
                    continue
                for i in range(field.count()):
                    field.setItemText(i, self.text(str(field.itemData(i))))
        if self.key == "hardware" and self.port.count():
            self.port.setItemText(0, self.text("select"))
        self.refresh()

    def _measurements(self, status, caps):
        paired = caps.get("diagnostic") == "mt6701_pair"
        data = status["telemetry"]
        rows = []
        if caps.get("diagnostic") == "u3" and data and data.get("code") != "NONE":
            if not status["action"]:
                rows.append(self.text("wg_past"))
            angles = (data["p1"] * 360 / 11200, 90 + data["p2"] * 360 / 11200, data["p3"] * 360 / 4096)
            rows.append(self.text("u3_angles").format(*angles))
            rows.append(self.text("u3_steps").format(sum(angles) % 180, data["index"], data["pwm"]))
            rows.append(self.text("u3_counts").format(data["n1"], data["n2"], data["n3"]))
        if caps.get("diagnostic") == "wg2" and data and data.get("code") != "NONE":
            if not status["action"]:
                rows.append(self.text("wg_past"))
            if data["code"] in wg2_model.WRIST:
                rows.append(self.text("wg_status").format(data["pos"] * 360 / 4096, data["steps"]))
            else:
                rows.append(self.text("wg_servo").format(data["pwm"]))
        raw = data.get("firmware") == "D2F7"
        if paired and (status.get("sensor_deg") or raw):
            if self.key == "hardware":
                angles = ["—" if v is None else f"{v:.3f}°" for v in (data["j1"], data["j2"])]
                rows.append(self.text("d2f_raw").format(*angles))
                rows.append(self.text("d2f_attempts" if raw else "d2f_counts").format(
                    data["seq"], data["errors"], "—" if data["retries"] is None else data["retries"]))
            elif self.key == "hardware_motion":
                if data["phase"] == "HELD" and data["unheld"] is not None:
                    rows.append(self.text("d2f_energized").format(f'{data["unheld"]:+.3f}°'))
                elif status["measured_deg"] or (raw and data.get("mode") not in ("NONE", "LOCK")):
                    elbow = caps.get("feedback_axis") == "J2"
                    travel = data["delta"]
                    if elbow and not raw:
                        sign = data["sign"]
                        if not sign:
                            travel = abs(travel)
                        direction = {1: "d2f_up", -1: "d2f_down", 0: "d2f_pending"}[sign]
                        rows.append(self.text("d2f_direction").format(self.text(direction)))
                    offsets = "d2f_elbow_offsets" if elbow else "d2f_offsets"
                    values = ["—" if v is None else f"{v:+.3f}°" for v in (travel, data["drift"])]
                    rows.append(self.text(offsets).format(*values))
                if data["phase"] == "DONE" and data["released"] is not None:
                    rows.append(self.text("d2f_after").format(f'{data["released"]:+.3f}°'))
        self.readout.setVisible(bool(rows))
        self.readout.setText("\n".join(rows))
        if self.key != "hardware_motion":
            return
        self.outcome_title.setVisible(paired)
        self.outcomes.setVisible(paired)
        if not paired:
            self._results_key = None
            return
        history = self.service.outcomes()
        key = self.language.currentData(), status["connection_id"], len(history), (
            history[-1][2]["ticket"] if history else "")
        if self._results_key == key:
            return
        self._results_key = key
        self.outcome_title.setText(self.text("d2f_outcomes"))
        self.outcomes.setHorizontalHeaderLabels([self.text(k) for k in
            ("d2f_column", "d2f_peak", "d2f_error", "d2f_home")])
        latest = {p["angle"]: result_values(t) for _, p, t in history}
        options = caps["motion_modes"][self.action.currentData()]["options"]
        self.outcomes.setRowCount(len(options))
        for i, angle in enumerate(options):
            metrics = latest.get(int(angle), {})
            leg = "5.14" if options[angle]["mode"] == "E5" else angle
            values = [leg] + ["—" if metrics.get(k) is None else f"{metrics[k]:+.3f}"
                                for k in ("peak", "deviation", "final")]
            for j, value in enumerate(values):
                cell = W.QTableWidgetItem(value)
                cell.setTextAlignment(C.Qt.AlignCenter)
                self.outcomes.setItem(i, j, cell)
        self.outcomes.setFixedHeight(self.outcomes.horizontalHeader().height() +
                                     self.outcomes.verticalHeader().length() + 4)

    def refresh(self):
        status = self.service.status()
        caps = self.service.capabilities()
        state, d = status["state"], status["telemetry"]
        if caps["id"] == ELBOW_ID:
            caps = elbow_capabilities(d.get("firmware"))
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
                if field == "remaining_ms":
                    if not value:
                        continue
                    value, unit = f"{value/1000:.1f}", "s"
                elif isinstance(value, float):
                    value = f"{value:.3g}"
                info.append(f"{self.text(field)} {value} {unit}".strip())
        if not d and state == "running":
            info.append(self.text("awaiting"))
        if d.get("total"):
            info.append(f'{d.get("index",0)} / {d["total"]}')
        if caps.get("diagnostic") == "mt6701_pair" and d and state == "running":
            progress = "d2f_elbow_progress" if caps.get("feedback_axis") == "J2" else "d2f_progress"
            info.append(self.text(progress).format(d["steps"]))
        if (caps.get("diagnostic") == "mt6701_pair" and state == "running" and not d
                and status["action"] == "hold"):
            info.append(self.text("d2f_wait"))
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
            self.buttons["script"].setVisible(not caps.get("manual_only"))
            self.buttons["script"].setEnabled(not caps.get("manual_only") and manual
                                              and state == "connected" and not self.host.runner.active)
            version = self.text("verified" if active or state == "running" else "expected")
            link = " · ".join(str(caps[k]) for k in ("name", "kind", "transport", "baud") if caps[k] is not None)
            self.capability.setText(link + "\n" + version + " " + d.get("firmware", caps["firmware"]) + " · "
                                    + ", ".join(f"{n} ({axis['unit']})" for n, axis in caps["axes"].items()) + "\n"
                                    + " · ".join(map(self.text, caps["actions"]))
                                    + "\n" + ", ".join(map(self.text, caps["sensors"]))
                                    + ("\n"+self.text("offline") if caps["is_mock"] else ""))
        elif self.key == "hardware_motion":
            raw = d.get("firmware") == "D2F7"
            self.limits.setText(self.text("d2f_observe" if raw else caps["limits"]))
            identity = (caps["id"], tuple(caps["joints"]))
            if self._caps_id != identity:
                self._caps_id = identity
                self.action.clear()
                for operation in self.service.presets():
                    self.action.addItem(self.text(operation), operation)
            self.buttons["hold"].setVisible("hold" in caps["actions"])
            self.buttons["hold"].setText(self.text(caps.get("hold_label", "hold")))
            self.buttons["hold"].setEnabled(manual and state == "connected" and "hold" in caps["actions"]
                                            and bool(d.get("ready", True)))
            mode = caps["motion_modes"].get(self.action.currentData())
            if not mode or mode.get("hold") != "group":
                self.buttons["start"].setText(self.text("start"))
            valid = mode and allowed(mode, {k: read_field(v) for k, v in self.fields.items()})
            if not valid:
                self.limits.setText(self.text("invalid")+"\n"+self.limits.text())
            elif caps["id"] in (wg2_model.ID, u3_model.ID, u3_model.V2_ID):
                operation = self.action.currentData()
                self.buttons["start"].setText(self.text(operation))
                if operation.startswith("u3_"):
                    values = {key: read_field(field) for key, field in self.fields.items()}
                    info = _u3_plan(operation, values, self.text, caps["firmware"])
                elif operation == "wg_wrist":
                    direction = self.text("wg_" + read_field(self.fields["direction"]))
                    n = wg2_model.ANGLES[read_field(self.fields["angle"])]
                    info = self.text("wg_wrist_plan").format(direction, n, wg2_model.trip_seconds(n))
                else:
                    info = self.text(operation + "_plan")+"\n"+self.text("wg_pwm_note")
                self.limits.setText(info+"\n"+self.limits.text())
            elif mode.get("hold") == "group":
                angle = str(read_field(self.fields["angle"]))
                plan = mode["options"][angle]
                budget = mode["minimum_hold_ms"][angle]
                leg = "5.14" if plan["mode"] == "E5" else angle
                self.buttons["start"].setText(self.text("d2f_run").format(leg))
                info = self.text("d2f_plan").format(self.text(plan["profile"]), plan["interval_ms"],
                                                    plan["pulses"], plan["degrees"])
                valid = state == "holding" and d.get("ready") and d["remaining_ms"] >= budget
                if plan["mode"] == "E90":
                    self.buttons["start"].setText(self.text("d2f_span_run"))
                    info = self.text("d2f_span_plan")
                    if not plan["supported"]:
                        valid = False
                        info += "\n"+self.text("d2f_span_unavailable")
                if valid and not raw and caps.get("feedback_axis") == "J2" and plan["mode"] != "E5":
                    valid = any(t.get("mode") == "E5" and t.get("sign") in (-1, 1)
                                for _, _, t in self.service.outcomes())
                if state == "holding" and d["remaining_ms"] < budget:
                    info += "\n"+self.text("d2f_short").format(budget//1000)
                elif active and not raw and not d.get("ready"):
                    info += "\n"+self.text("d2f_wait")
                self.limits.setText(info+"\n"+self.limits.text())
            self.buttons["start"].setEnabled(bool(manual and active and valid))
        elif self._seen != self.service.record_count() and self.isVisible():
            self._seen = self.service.record_count()
            for row in self.service.recent_events(self.key == "hardware_log", 500, self.log.property("since") or 0):
                self.log.appendPlainText(row["timestamp"]+" "+row["event"]+" "+row["summary"])
                self.log.setProperty("since", row["seq"])
        self._measurements(status, caps)
        for key in ("release", "stop"):
            if key in self.buttons:
                self.buttons[key].setVisible(key in caps["actions"])
                self.buttons[key].setEnabled((active or state == "running") and key in caps["actions"])
