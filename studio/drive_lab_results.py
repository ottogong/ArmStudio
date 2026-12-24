"""Presentation of a completed run. Never reinterpret a result using edited settings."""
from PySide6 import QtCore as C, QtWidgets as W

from . import drivelab as lab
from .drivelab.identification import identification_message
from .drive_lab_plot import Plot


CHANNELS = ("position", "velocity", "error", "drive", "effort", "command")
METRICS = ("rmse", "raw_rmse", "peak_error", "final_error", "residual_rms", "vibration_rms", "settling_s",
           "peak_effort", "saturation",
           "peak_hz", "frequency_hz", "damping_ratio", "r2")


class Results(W.QTabWidget):
    def __init__(self, window):
        super().__init__()
        self.window, self.t = window, window.t
        self.result = self.external = None
        self.timeline, self.fft = Plot(), Plot()
        self.channel = window.combo(CHANNELS)
        self.channel.currentIndexChanged.connect(self.draw)
        self.page("trajectory", self.channel, self.timeline, window.label("trace_help", wrap=True))
        self.page("spectrum", self.fft, window.label("spectrum_help", wrap=True))
        self.table = W.QTreeWidget(rootIsDecorated=False, alternatingRowColors=True)
        self.table.setMinimumHeight(122)
        self.table.setColumnCount(4)
        self.table.header().setStretchLastSection(False)
        self.table.header().setMinimumSectionSize(100)
        self.table.header().setSectionResizeMode(W.QHeaderView.Stretch)
        self.table.header().setSectionResizeMode(0, W.QHeaderView.ResizeToContents)
        self.table.setSortingEnabled(False)
        self.fit = W.QLabel(wordWrap=True, textFormat=C.Qt.PlainText)
        self.fit.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        self.fit_source = window.combo(("nonideal", "dynamic"))
        self.synthetic = False
        self.fit_source.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.fit_source.currentIndexChanged.connect(self.update_fit)
        self.use = window.button("use_fit", self.use_fit)
        self.import_csv = window.button("identify", window.identify)
        self.page("metrics", self.table, window.label("fit"), self.fit_source, self.fit,
                  (self.import_csv, self.use), window.label("csv_help", wrap=True))
        self.setMinimumWidth(345)
        self.setMinimumHeight(320)

    def page(self, name, *items):
        page = W.QWidget()
        page.setProperty("drivePage", True)
        page.setAttribute(C.Qt.WA_StyledBackground, True)
        box = W.QVBoxLayout(page)
        for item in items:
            if isinstance(item, tuple):
                row = W.QHBoxLayout()
                for widget in item:
                    row.addWidget(widget)
                box.addLayout(row)
            else:
                box.addWidget(item, int(isinstance(item, (Plot, W.QTreeWidget))))
        self.addTab(page, self.t(name))

    def translate(self):
        for i, key in enumerate(("trajectory", "spectrum", "metrics")):
            self.setTabText(i, self.t(key))
        self.timeline.empty = self.t("empty")
        self.fft.empty = self.t("no_spectrum" if self.result else "empty")
        self.table.setHeaderLabels([self.t(k) for k in ("metric", *lab.MODES)])
        if self.synthetic:
            self.fit_source.setItemText(self.fit_source.findData("csv"), self.t("synthetic"))
        self.draw(reset=False)
        self.metrics()
        self.update_fit()

    def display(self, result):
        self.result = result
        self.fit_source.setCurrentIndex(0)
        self.channel.setEnabled(True)
        self.fft.empty = self.t("no_spectrum")
        self.draw()
        self.metrics()
        self.update_fit()

    def draw(self, *_, reset=True):
        if not self.result:
            self.timeline.update()
            self.fft.update()
            return
        modes, ref = self.result["modes"], self.result["reference"]
        unit = "rad" if self.result["config"]["kind"] == "hinge" else "m"
        traces = [modes[key]["trace"] for key in lab.MODES]
        _, dynamics, drive = traces
        channel = self.channel.currentData()
        if channel in ("position", "velocity"):
            curves = [(mode, trace[channel]) for mode, trace in zip(lab.MODES, traces)]
            if channel == "velocity":
                unit += "/s"
        elif channel == "error":
            curves = [(mode, [p-t for p, t in zip(trace["position"], ref["target"])])
                      for mode, trace in zip(lab.MODES, traces)]
        elif channel == "drive":
            curves = [("motor", drive["motor"]), ("encoder", drive["measured"]), ("load_axis", drive["position"])]
        elif channel == "effort":
            curves = [("dynamic", dynamics["effort"]), ("motor", drive["effort"]), ("load_axis", drive["transmitted"])]
            unit = "N·m" if unit == "rad" else "N"
        else:
            curves = [("raw", ref["raw"]), ("target", ref["target"]), ("pulse", drive["command"])]
        colors = self.timeline.colors
        palette = (colors["feedback"]["target"], colors["chart"]["反馈"], colors["chart"]["目标"])
        series = [(self.t(k), data, color) for (k, data), color in zip(curves, palette)]
        self.timeline.set_data(ref["t"], unit, series, marker=ref["motion_end"], reset=reset)
        spectrum = modes["nonideal"]["spectrum"]
        series = [(self.t(k), modes[k]["spectrum"]["amplitude"], c) for k, c in zip(lab.MODES, palette)]
        self.fft.set_data(spectrum["hz"], "rad" if self.result["config"]["kind"] == "hinge" else "m",
                           series, spectrum=True, reset=reset)

    def metrics(self):
        self.table.clear()
        if self.result is None:
            return
        unit = "rad" if self.result["config"]["kind"] == "hinge" else "m"
        units = {"settling_s": "s", "peak_hz": "Hz", "frequency_hz": "Hz", "saturation": "%",
                 "peak_effort": "N·m" if unit == "rad" else "N", "r2": "", "damping_ratio": ""}
        for key in METRICS:
            suffix = units.get(key, unit)
            row = [f"{self.t(key)}  {suffix}"]
            for name in lab.MODES:
                mode = self.result["modes"][name]
                value = mode["metrics"].get(key, mode["identification"].get(key))
                if key == "peak_hz":
                    value = mode["spectrum"][key]
                if key == "saturation":
                    saturated = mode["trace"]["saturation"]
                    value = 100*sum(saturated)/max(len(saturated)-1, 1)
                if key in ("saturation", "peak_effort") and name == "kinematic":
                    value = None
                if key == "settling_s" and value == -1:
                    row.append(self.t("unstable"))
                else:
                    row.append(f"{value:.5g}" if value is not None else "—")
            item = W.QTreeWidgetItem(row)
            for j in range(1, 4):
                item.setTextAlignment(j, C.Qt.AlignRight | C.Qt.AlignVCenter)
            self.table.addTopLevelItem(item)

    def set_csv(self, filename, fit, synthetic):
        self.external = fit
        self.synthetic = synthetic
        if synthetic:
            filename = self.t("synthetic")
        index = self.fit_source.findData("csv")
        if index < 0:
            self.fit_source.addItem(filename, "csv")
        else:
            self.fit_source.setItemText(index, filename)
        self.fit_source.setCurrentIndex(self.fit_source.findData("csv"))
        self.update_fit()

    def identification(self):
        mode = self.fit_source.currentData()
        if mode == "csv":
            return self.external
        if self.result:
            return self.result["modes"][mode]["identification"]

    def update_fit(self):
        fit = self.identification()
        self.use.setEnabled(bool(fit and fit["ok"] and not self.window.busy and self.window.form.info))
        if not fit:
            self.fit.setText("—")
        elif fit["ok"]:
            self.fit.setText(self.t("fit_result", **fit))
        else:
            self.fit.setText(identification_message(fit["reason_code"], self.window.language))

    def use_fit(self):
        self.window.form.use_fit(self.identification())
        self.window.message("fit_ready")
