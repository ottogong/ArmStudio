"""Dockable, offline drive lab. Worker jobs only receive files and data snapshots."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

from PySide6 import QtCore as C, QtWidgets as W

from . import drivelab as lab
from .drive_lab_form import Settings
from .drive_lab_results import Results
from .interface_resources import text, theme


EXAMPLES = Path(__file__).resolve().parents[1]/"examples"


def row(*widgets):
    layout = W.QHBoxLayout()
    for widget in widgets:
        layout.addWidget(widget)
    return layout


class DriveLabWindow(W.QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.language = host.property("uiLanguage") or "zh"
        self.resize(1070, 725)
        self.captions, self.choices = [], []
        self.job = self.status_key = self.project = None
        self.cancel = Event()
        self.destroyed.connect(self.cancel.set)
        self.timer = C.QTimer(self, interval=45)
        self.timer.timeout.connect(self.tick)
        self.split = W.QSplitter(C.Qt.Horizontal, childrenCollapsible=False)
        self.left, self.right = W.QWidget(), W.QWidget()
        self.split.addWidget(self.left)
        self.split.addWidget(self.right)
        self.split.setStretchFactor(0, 0)
        self.split.setStretchFactor(1, 1)
        self.model = self.combo(("v2", "xyz", "saved"))
        self.reload = self.button("reload", self.read_model)
        self.example = self.button("example", self.use_example)
        self.axis = W.QComboBox()
        self.axis.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.limits = W.QLabel(textFormat=C.Qt.PlainText, wordWrap=True)
        self.form = Settings(self)
        self.load = self.button("load", self.import_config)
        self.store = self.button("store", self.export_config)
        self.reset = self.button("reset", self.reset_form)
        self.scan = self.button("scan", self.scan_config)
        self.run = self.button("run", self.compare)
        self.stop = self.button("stop", self.stop_run)
        self.save = self.button("save", self.export_result)
        self.summary = W.QLabel(textFormat=C.Qt.PlainText, wordWrap=True, objectName="heading")
        self.warning = self.label("stale", wrap=True)
        self.warning.setObjectName("driveWarning")
        self.warning.hide()
        self.results = Results(self)
        self.status = W.QLabel(textFormat=C.Qt.PlainText, wordWrap=True)
        self.status.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        self.status.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        self.progress = W.QProgressBar(textVisible=False, minimum=0, maximum=0)
        self.progress.setFixedSize(80, 10)
        box = W.QVBoxLayout(self)
        box.addWidget(self.split, 1)
        box.addLayout(row(self.status, self.progress))
        left = W.QVBoxLayout(self.left)
        right = W.QVBoxLayout(self.right)
        for layout in (left, right):
            layout.setContentsMargins(3, 3, 3, 3)
        left.addLayout(row(self.model, self.reload, self.example))
        left.addLayout(row(self.label("axis"), self.axis, self.limits))
        left.addWidget(self.form, 1)
        left.addLayout(row(self.load, self.store, self.reset))
        left.addLayout(row(self.run, self.stop, self.scan))
        headline = row(self.summary, self.save)
        headline.setStretch(0, 1)
        right.addLayout(headline)
        right.addWidget(self.warning)
        right.addWidget(self.results, 1)
        self.split.setSizes([397, 642])
        self.set_theme(host.property("uiTheme") or "light")
        self.set_language(self.language)
        self.model.currentIndexChanged.connect(self.read_model)
        self.axis.currentIndexChanged.connect(self.reset_form)
        self.read_model()

    @property
    def busy(self):
        return self.job is not None

    def t(self, key, **values):
        return text("drive."+key, self.language, **values)

    def label(self, key, wrap=False):
        label = W.QLabel(self.t(key), wordWrap=wrap, textFormat=C.Qt.PlainText)
        self.captions.append((label, key))
        return label

    def combo(self, options):
        box = W.QComboBox()
        for key in options:
            box.addItem(self.t(key), key)
        self.choices.append((box, options))
        return box

    def button(self, key, method):
        button = W.QPushButton(self.t(key), autoDefault=False, objectName="drive_"+key)
        self.captions.append((button, key))

        def invoke():
            try:
                method()
            except Exception as exc:
                self.error(exc)
        button.clicked.connect(invoke)
        return button

    def set_language(self, code):
        self.language = code
        self.setProperty("uiLanguage", code)
        self.setWindowTitle(self.t("title"))
        for widget, name in self.captions:
            widget.setText(self.t(name))
        for combo, keys in self.choices:
            with C.QSignalBlocker(combo):
                for i, key in enumerate(keys):
                    combo.setItemText(i, self.t(key))
        self.form.translate()
        self.results.translate()
        self.readout()
        if self.status_key:
            self.message(self.status_key, **self.status_values)

    def set_theme(self, name):
        self.colors = theme(name)
        self.setProperty("uiTheme", name)
        self.setStyleSheet("""
            QWidget[drivePage="true"] {{background: {background};}}
            QTreeWidget {{alternate-background-color: {background};}}
            QHeaderView {{background: {surface};}}
            QPushButton#drive_run:enabled {{background: {primary}; color: white; font-weight: 600;}}
            QPushButton#drive_stop:enabled {{color: {error}; font-weight: 600;}}
            QLabel#driveWarning {{color: {warning}; font-weight: 600;}}
            QProgressBar {{background: {surface}; border: 1px solid {border};}}
            QProgressBar::chunk {{background: {accent};}}
        """.format(**self.colors))
        self.results.timeline.colors = self.results.fft.colors = self.colors
        self.results.draw(reset=False)
        if self.status.text() and not self.status_key:
            self.error(self.status.text())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        orientation = C.Qt.Vertical if event.size().width() < 815 else C.Qt.Horizontal
        if self.split.orientation() != orientation:
            self.split.setOrientation(orientation)
            self.split.setSizes([365, 385] if orientation == C.Qt.Vertical else [397, 642])

    def error(self, exc):
        self.status_key = None
        self.status.setStyleSheet("color: "+self.colors["error"])
        self.status.setText(str(exc))

    def message(self, key, **values):
        self.status_key, self.status_values = key, values
        self.status.setStyleSheet("")
        self.status.setText(self.t(key, **values))

    def readout(self):
        info = self.form.info
        self.limits.setText(self.t("limits", **info, unit="rad" if info["kind"] == "hinge" else "m") if info else "")
        result = self.results.result
        if result:
            cfg = result["config"]
            self.summary.setText(self.t("summary", axis=cfg["axis"], profile=self.t(cfg["profile"]),
                                        shaper=self.t(cfg["shaper"]), unit="rad" if cfg["kind"] == "hinge" else "m",
                                        error=result["modes"]["nonideal"]["metrics"]["rmse"]))
        else:
            self.summary.setText(self.t("waiting"))

    def update_controls(self):
        self.progress.setVisible(self.busy)
        self.model.setEnabled(not self.busy)
        self.reload.setEnabled(not self.busy)
        self.example.setEnabled(not self.busy)
        for item in (self.axis, self.form, self.run, self.reset, self.load, self.store, self.scan):
            item.setEnabled(not self.busy and bool(self.form.info))
        self.save.setEnabled(not self.busy and bool(self.results.result))
        self.stop.setEnabled(self.busy and self.job[0] == "running" and not self.cancel.is_set())
        self.results.import_csv.setEnabled(not self.busy)
        self.results.update_fit()

    def start(self, title, function, callback, *args, **kwargs):
        if self.busy:
            return
        self.cancel.clear()
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="drive-lab")
        try:
            self.job = (title, pool.submit(function, *args, **kwargs), callback)
        finally:
            pool.shutdown(wait=False)
        self.message(title)
        self.update_controls()
        self.timer.start()

    def tick(self):
        title, future, callback = self.job
        if not future.done():
            return
        self.timer.stop()
        self.job = None
        try:
            if title == "running" and self.cancel.is_set():
                self.message("cancelled")
            else:
                callback(future.result())
        except InterruptedError:
            self.message("cancelled")
        except Exception as exc:
            self.error(exc)
        self.update_controls()

    def stop_run(self):
        if self.busy and self.job[0] == "running":
            self.cancel.set()
            self.message("stopping")
            self.update_controls()

    def reject(self):
        self.stop_run()
        super().reject()

    def closeEvent(self, event):
        self.stop_run()
        super().closeEvent(event)

    def mark_changed(self):
        self.warning.setVisible(self.results.result is not None)

    def use_example(self):
        with C.QSignalBlocker(self.model):
            self.model.setCurrentIndex(self.model.findData("v2"))
        self.read_model(example=True)

    def read_model(self, *_, example=False):
        self.form.info = None
        self.axis.clear()
        self.readout()
        self.mark_changed()
        key = self.model.currentData()
        self.project = {"saved": self.host.project.root, "v2": EXAMPLES/"V2_J1_J2",
                        "xyz": EXAMPLES/"VirtualCartesian"}[key]
        self.model.setToolTip(str(self.project))
        self.start("inspect", lab.inspect, lambda axes: self.set_axes(axes, example), self.project)

    def set_axes(self, axes, example):
        with C.QSignalBlocker(self.axis):
            for info in axes:
                self.axis.addItem(info["name"], info)
        if not axes:
            raise ValueError(self.t("no_axes"))
        self.reset_form()
        if example:
            self.axis.setCurrentText("J1")
            self.form.fill(self.form.info, dict(self.form.config(), profile="step", amplitude=.01, kp=100., kd=0.))
            self.form.setCurrentIndex(0)
            self.message("example_ready")

    def reset_form(self):
        info = self.axis.currentData()
        if info:
            self.form.fill(info, lab.defaults(info))
            self.readout()
            self.message("run_tip")

    def config(self):
        if self.model.currentData() == "saved" and self.project != self.host.project.root:
            raise ValueError(self.t("changed"))
        return self.form.config()

    def scan_config(self):
        self.host.scan_drive_lab(self.project, self.config())

    def compare(self):
        self.start("running", lab.compare, self.display, self.project, self.config(), cancel=self.cancel.is_set)

    def display(self, result):
        self.results.display(result)
        self.warning.hide()
        self.readout()
        self.message("done")

    def import_config(self):
        path, _ = W.QFileDialog.getOpenFileName(self, self.t("load"), "", "JSON (*.json)")
        if path:
            self.start("loading", lab.load_config, lambda cfg: self.apply_config(path, cfg), path)

    def apply_config(self, path, cfg):
        index = self.axis.findText(cfg["axis"])
        info = self.axis.itemData(index) if index >= 0 else None
        if not info or info["kind"] != cfg["kind"]:
            raise ValueError(self.t("mismatch"))
        with C.QSignalBlocker(self.axis):
            self.axis.setCurrentIndex(index)
        self.form.fill(info, cfg)
        self.readout()
        self.message("loaded", file=Path(path).name)

    def export_config(self):
        cfg = self.config()
        path, _ = W.QFileDialog.getSaveFileName(self, self.t("store"), "drive.json", "JSON (*.json)")
        if path:
            self.start("saving", lab.save_config, self.saved, path, cfg)

    def export_result(self):
        folder = W.QFileDialog.getExistingDirectory(self, self.t("save"))
        if folder:
            self.start("saving", lab.save, self.saved, folder, self.results.result)

    def saved(self, path):
        self.message("saved_to", file=str(path))

    def identify(self):
        path, _ = W.QFileDialog.getOpenFileName(self, self.t("identify"), str(EXAMPLES/"drive_lab"), "CSV (*.csv)")
        if path:
            self.start("fitting", lab.identify_csv, lambda fit: self.show_fit(path, fit), path)

    def show_fit(self, path, fit):
        self.results.set_csv(Path(path).name, fit, Path(path).resolve() == EXAMPLES/"drive_lab"/"ringdown.csv")
        self.message("csv_help")
