"""Editable draft and immutable snapshot views."""
import json
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from . import experiments


TEMPLATES = {
    "reach": ("radius = 0.45, 0.65", "target_x, target_y, error_mm, actual_mm"),
    "search": ("size = 16, 24\ndensity = 0.2, 0.3", "search_time, expanded, cost"),
    "sorting": ("clearance = 0, 1", "picked, deadlocks, distance"),
    "minimal": ("threshold = 0.5, 0.8", "score"),
    "drive": ("backlash = 0, 0.004\nkp = 20, 30", "rmse, final_error, vibration_rms, peak_effort, duration_s"),
}


def row(*widgets):
    box = W.QHBoxLayout()
    box.setContentsMargins(0, 0, 0, 0)
    for widget in widgets:
        if isinstance(widget, W.QLayout):
            box.addLayout(widget)
        elif widget is None:
            box.addStretch()
        else:
            box.addWidget(widget)
    return box


def spin(low, high, value, suffix=""):
    box = W.QDoubleSpinBox() if type(low) is float else W.QSpinBox()
    box.setRange(low, high)
    box.setValue(value)
    box.setSuffix(suffix)
    box.setKeyboardTracking(False)
    box.setMinimumWidth(95)
    return box


def grid(form, *items):
    form.setHorizontalSpacing(14)
    form.setVerticalSpacing(8)
    form.setColumnStretch(1, 1)
    form.setColumnStretch(3, 1)
    for i, item in enumerate(items):
        form.addWidget(item, i // 4, i % 4)


def scroll(content):
    box = W.QScrollArea()
    box.setWidgetResizable(True)
    box.setFrameShape(W.QFrame.NoFrame)
    box.setWidget(content)
    return box


def form_page():
    panel = W.QWidget()
    form = W.QFormLayout(panel)
    form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
    form.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
    form.setVerticalSpacing(10)
    return scroll(panel), form


class ExperimentConfig:
    def __init__(self, window):
        self.window = window
        self.setup, setup = form_page()
        self.scan, scan = form_page()
        self.template = W.QComboBox(objectName="experimentTemplate")
        for key in TEMPLATES:
            self.template.addItem(key, key)
        self.template.setMinimumWidth(205)
        self.use_template = window.button("load_template", self.apply_template)
        setup.addRow(window.label("template"), row(self.template, self.use_template, None))
        self.name = W.QLineEdit(objectName="experimentName")
        self.name.setMaxLength(250)
        self.script = W.QLineEdit(objectName="experimentScript")
        self.project = W.QLineEdit(objectName="experimentProject")
        setup.addRow(window.label("name"), self.name)
        setup.addRow(window.label("script"), row(self.script, window.button("browse", self.choose_script)))
        setup.addRow(window.label("project"), row(self.project, window.button("browse", self.choose_project)))
        setup.addRow(row(window.button("algorithm_only", self.project.clear),
                         window.button("current", self.current), None))
        self.count = spin(1, 1000000, 10)
        self.seed = W.QLineEdit()
        self.seed.setValidator(G.QRegularExpressionValidator(C.QRegularExpression("[0-9]{0,10}")))
        self.workers = spin(0, 32, 0)
        self.timeout = spin(.01, 86400., 30., " s")
        self.repeats = spin(1, 1000000, 1)
        self.metrics = W.QLineEdit()
        controls = W.QGridLayout()
        grid(controls, window.label("count"), self.count, window.label("seed"), self.seed,
             window.label("workers"), self.workers, window.label("timeout"), self.timeout)
        setup.addRow(controls)
        setup.addRow(window.label("metrics"), self.metrics)
        self.info = window.label("about", wrap=True)
        setup.addRow(self.info)
        self.seeds = W.QPlainTextEdit()
        self.params = W.QPlainTextEdit()
        self.algorithms = W.QPlainTextEdit()
        for field, name in ((self.seeds, "seeds"), (self.params, "params"), (self.algorithms, "algorithms")):
            field.setObjectName("experiment_" + name)
            field.setTabChangesFocus(True)
            field.setLineWrapMode(W.QPlainTextEdit.NoWrap)
            field.setFixedHeight(64 if name != "seeds" else 49)
        scan.addRow(window.label("params"), self.params)
        scan.addRow(window.label("params_hint", wrap=True))
        scan.addRow(window.label("algorithms"), self.algorithms)
        scan.addRow(row(window.button("add_algorithm", self.add_algorithm),
                        window.button("add_main", lambda: self.append(self.script.text())), None))
        scan.addRow(window.label("algorithms_hint", wrap=True))
        scan.addRow(window.label("seeds"), self.seeds)
        self.warmup = spin(0, 100, 0)
        self.memory_mb = spin(128, 65536, 768, " MiB")
        self.disk_mb = spin(1, 1048576, 512, " MiB")
        limits = W.QGridLayout()
        grid(limits, window.label("repeat"), self.repeats, window.label("warmup"), self.warmup,
             window.label("memory"), self.memory_mb, window.label("disk"), self.disk_mb)
        scan.addRow(limits)
        self.save_success = W.QCheckBox()
        window.bind(self.save_success, "full")
        scan.addRow(self.save_success)
        self.numbers = ("count", "workers", "timeout", "repeats", "warmup", "memory_mb", "disk_mb")
        self.lines = ("name", "script", "project", "seed", "metrics")
        self.loading = False
        self.editable = True
        for key in (*self.lines, "params", "algorithms", "seeds"):
            getattr(self, key).textChanged.connect(self.changed)
        for key in self.numbers:
            getattr(self, key).valueChanged.connect(self.changed)
        self.save_success.toggled.connect(self.changed)
        self.retranslate()

    def set_editable(self, editable):
        if self.editable == editable:
            return
        self.editable = editable
        # Keep text selectable and the two pages scrollable when reviewing a snapshot.
        for key in (*self.lines, *self.numbers, "params", "seeds", "algorithms"):
            getattr(self, key).setReadOnly(not editable)
        self.template.setEnabled(editable)
        self.save_success.setEnabled(editable)
        for panel in (self.setup, self.scan):
            for button in panel.findChildren(W.QPushButton):
                button.setEnabled(editable)

    def changed(self):
        if not self.loading:
            self.window.schedule_estimate()

    def retranslate(self):
        tr = self.window.t
        for i, key in enumerate(TEMPLATES):
            self.template.setItemText(i, tr(key))
        self.workers.setSpecialValueText(tr("auto", n=experiments.recommend_workers()))
        self.seed.setPlaceholderText(tr("seed_hint"))
        self.project.setPlaceholderText(tr("algorithm_only"))
        self.metrics.setPlaceholderText(tr("metrics_hint"))
        self.seeds.setPlaceholderText(tr("seeds_hint"))
        self.info.setText(tr("saved" if self.window.view else "about"))

    def choose_script(self):
        path, _ = W.QFileDialog.getOpenFileName(self.window, self.window.t("script"), "", "Python (*.py)")
        if path:
            self.script.setText(path)

    def choose_project(self):
        path, _ = W.QFileDialog.getOpenFileName(self.window, self.window.t("project"), "", "ArmStudio (project.json)")
        if path:
            self.project.setText(str(Path(path).parent))

    def current(self):
        self.project.setText(str(self.window.host.project.root))

    def add_algorithm(self):
        path, _ = W.QFileDialog.getOpenFileName(self.window, self.window.t("algorithms"), "", "Python (*.py)")
        self.append(path)

    def append(self, path):
        if path:
            self.algorithms.appendPlainText(f"{Path(path).stem} = {path}")

    def read(self):
        fields = {key: getattr(self, key).text().strip() for key in self.lines}
        fields.update({key: getattr(self, key).value() for key in self.numbers})
        for key in ("params", "seeds", "algorithms"):
            fields[key] = getattr(self, key).toPlainText()
        fields["save_success"] = self.save_success.isChecked()
        fields["project"] = fields["project"] or None
        return fields

    def apply_template(self):
        kind = self.template.currentData()
        params, metrics = TEMPLATES[kind]
        self.fill(dict(name=self.window.t(kind), script=f"examples/experiments/{kind}.py", project="examples/V2_J1_J2"
                       if kind in ("reach", "drive") else "", count=2 if kind == "drive" else 10,
                       seed=12345, workers=0, timeout=30,
                       params=params, metrics=metrics, seeds="", repeats=1, warmup=0,
                       algorithms=("Dijkstra = examples/experiments/search.py\nA* = examples/experiments/astar.py"
                                   if kind == "search" else ""),
                       save_success=False, memory_mb=768, disk_mb=512))

    def from_drive(self, project, cfg):
        def line(key, values):
            return f"{key} = " + json.dumps(values, ensure_ascii=False, separators=(",", ":"))

        def points(key, fallback):
            value = cfg[key]
            return [value, value*.75 if value else fallback]

        self.count.setValue(1)
        self.project.setText(str(project))
        self.seed.setText(str(cfg["seed"]))
        self.seeds.setPlainText(f"1 = {cfg['seed']}")
        self.params.setPlainText("\n".join((
            line("backlash", points("backlash", .004 if cfg["kind"] == "hinge" else .00025)),
            line("kp", points("kp", 30 if cfg["kind"] == "hinge" else 1200)),
            line("base", [cfg]))))
        self.changed()

    def snapshot(self, view):
        meta, root = view.meta, view.root
        algorithms = meta["algorithms"]
        if list(algorithms.values()) == [meta["script"]]:
            algorithms = {}
        def lines(values):
            return "\n".join(f"{k} = {v}" for k, v in values.items())

        self.fill(dict(meta, script=str(root/meta["script"]), project=str(root/meta["project"]) if meta["project"] else "",
                       metrics=", ".join(meta["metrics"]), seeds=lines(meta["seeds"]),
                       algorithms=lines({k: str(root/v) for k, v in algorithms.items()}),
                       params=lines({k: json.dumps(v, ensure_ascii=False) for k, v in meta["parameters"].items()})))

    def fill(self, values):
        self.loading = True
        try:
            for key in self.lines:
                field = getattr(self, key)
                field.setText(str(values[key]))
                field.setCursorPosition(0)
            for key in self.numbers:
                getattr(self, key).setValue(values[key])
            for key in ("params", "algorithms", "seeds"):
                getattr(self, key).setPlainText(values[key])
            self.save_success.setChecked(values["save_success"])
        finally:
            self.loading = False
        self.changed()
