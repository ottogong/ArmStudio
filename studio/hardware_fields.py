"""Common controls for declarative device and trajectory fields."""
from PySide6 import QtWidgets as W


def make_field(name, spec, text):
    if "choices" in spec:
        field = W.QComboBox()
        for value in spec["choices"]:
            field.addItem(text(str(value)), value)
        field.setCurrentIndex(field.findData(spec["default"]))
    else:
        field = W.QSpinBox() if spec["type"] == "int" else W.QDoubleSpinBox()
        if isinstance(field, W.QDoubleSpinBox):
            field.setDecimals(spec["digits"])
        field.setRange(spec["minimum"], spec["maximum"])
        field.setValue(spec["default"])
        field.setKeyboardTracking(False)
        field.setAccelerated(True)
        if spec.get("unit"):
            field.setSuffix(" " + spec["unit"])
        field.setToolTip(f'{spec["minimum"]:g} – {spec["maximum"]:g} {spec["unit"]}')
    field.setObjectName("param_" + name)
    return field


def read_field(field):
    return field.currentData() if isinstance(field, W.QComboBox) else field.value()
