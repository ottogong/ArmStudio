"""Axis-dependent editor. Keep SI values and provenance together, including on import."""
from PySide6 import QtCore as C, QtWidgets as W

from . import drivelab as lab


GROUPS = {
    "excite": ("profile", "amplitude", "duration", "settle", "start_hz", "end_hz",
               "shaper", "frequency", "damping_ratio", "seed", "note"),
    "mechanics": ("backlash", "play", "stiffness", "damping", "static_friction", "kinetic_friction",
                  "inertia", "quantum", "effort_limit"),
    "control": ("kp", "ki", "kd", "ff_velocity", "ff_acceleration", "noise", "sensor_delay", "zero", "control_delay"),
}


class Settings(W.QTabWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.t = window.t
        self.fields = {}
        self.sources = {}
        self.labels = {}
        self.units = {}
        self.info = None
        self.profile = window.combo(lab.PROFILES)
        self.shaper = window.combo(lab.SHAPERS)
        self.note = W.QPlainTextEdit()
        self.note.setMaximumHeight(68)
        self.seed = W.QLineEdit()
        self.setMinimumHeight(140)
        for group, keys in GROUPS.items():
            pane = W.QScrollArea(widgetResizable=True, frameShape=W.QFrame.NoFrame)
            self.addTab(pane, self.t(group))
            body = W.QWidget()
            body.setProperty("drivePage", True)
            pane.setWidget(body)
            grid = W.QGridLayout(body)
            grid.setColumnStretch(1, 1)
            grid.setVerticalSpacing(6)
            tip = window.label(group+"_tip", wrap=True)
            tip.setObjectName("muted")
            grid.addWidget(tip, 0, 0, 1, 4)
            for i, key in enumerate(keys, 1):
                caption = self.labels[key] = W.QLabel()
                grid.addWidget(caption, i, 0)
                if key in lab.FIELDS:
                    field = W.QLineEdit(alignment=C.Qt.AlignRight)
                    field.setMinimumWidth(74)
                    field.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Fixed)
                    field.textChanged.connect(self.changed)
                    self.fields[key] = field
                    self.units[key] = W.QLabel(objectName="muted")
                    origin = self.sources[key] = window.combo(lab.ORIGINS)
                    origin.currentIndexChanged.connect(self.changed)
                    grid.addWidget(field, i, 1)
                    grid.addWidget(self.units[key], i, 2)
                    grid.addWidget(origin, i, 3)
                else:
                    field = getattr(self, key)
                    grid.addWidget(field, i, 1, 1, 3)
                field.setObjectName("drive_"+key)
                caption.setBuddy(field)
            grid.setRowStretch(len(keys)+1, 1)
        self.seed.textChanged.connect(self.changed)
        self.note.textChanged.connect(self.changed)
        self.profile.currentIndexChanged.connect(self.changed)
        self.shaper.currentIndexChanged.connect(self.changed)
        self.filling = False
        self.setEnabled(False)

    def translate(self):
        for i, group in enumerate(GROUPS):
            self.setTabText(i, self.t(group))
        linear = self.info and self.info["kind"] == "slide"
        aliases = {"inertia": "mass", "effort_limit": "force_limit"} if linear else {}
        for key, caption in self.labels.items():
            name = self.t(aliases.get(key, key))
            caption.setText(name)
            if key in lab.FIELDS:
                lo, hi, angular, length = lab.FIELDS[key]
                unit = length if linear else angular
                self.units[key].setText(unit)
                self.fields[key].setToolTip(f"{name} · {key}   [{lo:g}, {hi:g}] {unit}")
                self.sources[key].setAccessibleName(name+" · "+key)

    def fill(self, info, cfg):
        self.filling = True
        try:
            self.info = info
            for key in lab.FIELDS:
                self.fields[key].setText(str(cfg[key]))
                self.sources[key].setCurrentIndex(self.sources[key].findData(cfg["sources"][key]))
            self.profile.setCurrentIndex(self.profile.findData(cfg["profile"]))
            self.shaper.setCurrentIndex(self.shaper.findData(cfg["shaper"]))
            self.seed.setText(str(cfg["seed"]))
            self.note.setPlainText(cfg["note"])
            self.translate()
            self.setEnabled(True)
        finally:
            self.filling = False
        self.changed()

    def changed(self):
        if self.filling:
            return
        for key, enabled in (("start_hz", self.profile.currentData() == "chirp"),
                             ("end_hz", self.profile.currentData() == "chirp"),
                             ("frequency", self.shaper.currentData() != "none"),
                             ("damping_ratio", self.shaper.currentData() != "none")):
            for controls in (self.labels, self.fields, self.sources, self.units):
                controls[key].setEnabled(enabled)
        self.window.mark_changed()

    def use_fit(self, fit):
        self.setCurrentIndex(0)
        self.shaper.setCurrentIndex(self.shaper.findData("ZVD"))
        for name, field in (("frequency", "frequency_hz"), ("damping_ratio", "damping_ratio")):
            self.fields[name].setText(str(fit[field]))
            origin = self.sources[name]
            origin.setCurrentIndex(origin.findData("estimate"))

    def number(self, key, field, lo, hi, cast=float):
        try:
            value = cast(field.text())
            if lo <= value <= hi:
                return value
        except ValueError:
            pass
        self.setCurrentIndex(next(i for i, group in enumerate(GROUPS.values()) if key in group))
        field.setFocus()
        field.selectAll()
        raise ValueError(self.t("invalid", field=self.labels[key].text(), lo=lo, hi=hi))

    def config(self):
        if not self.info:
            raise ValueError(self.t("no_axes"))
        cfg = dict(axis=self.info["name"], kind=self.info["kind"],
                   profile=self.profile.currentData(), shaper=self.shaper.currentData(),
                   note=self.note.toPlainText(), seed=self.number("seed", self.seed, 0, 2**32-1, int),
                   sources={k: entry.currentData() for k, entry in self.sources.items()})
        for key, field in self.fields.items():
            cfg[key] = self.number(key, field, *lab.FIELDS[key][:2])
        return lab.validate(cfg, self.info)
