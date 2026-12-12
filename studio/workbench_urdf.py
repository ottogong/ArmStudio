from math import radians

from PySide6 import QtWidgets as W

from .urdf import ImportOptions, inspect_source


def choose_options(parent, source):
    info = inspect_source(source)
    dialog = W.QDialog(parent)
    dialog.setWindowTitle("URDF 导入设置")
    form = W.QFormLayout(dialog)
    form.setFieldGrowthPolicy(W.QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
    tip = W.QComboBox()
    tip.setObjectName("urdfTip")
    tip.addItems(info["links"])
    tip.setCurrentText(info["tip"])
    form.addRow("末端参考连杆", tip)

    def number(initial, low, high, suffix):
        box = W.QDoubleSpinBox()
        box.setDecimals(3)
        box.setRange(low, high)
        box.setValue(initial)
        box.setSuffix(suffix)
        return box

    controlled = {j.get("type") for j in source.findall("joint") if j.find("mimic") is None}
    hinge = number(18, .001, 1e7, " N·m/rad")
    slide = number(450, .001, 1e7, " N/m")
    if controlled & {"continuous","revolute"}:
        form.addRow("旋转轴仿真增益", hinge)
    if "prismatic" in controlled:
        form.addRow("移动轴仿真增益", slide)
    bounds = {}
    if info["continuous"]:
        explanation = W.QLabel("为连续旋转轴选择这次仿真的工作范围。零度与 URDF 关节零位一致。")
        explanation.setWordWrap(True)
        form.addRow(explanation)
    for name in info["continuous"]:
        lo = number(-180, -36000, 36000, " °")
        hi = number(180, -36000, 36000, " °")
        bounds[name] = lo, hi
        row = W.QHBoxLayout()
        row.addWidget(lo)
        row.addWidget(W.QLabel("至"))
        row.addWidget(hi)
        form.addRow(name, row)
    buttons = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Ok | W.QDialogButtonBox.StandardButton.Cancel)
    ok = buttons.button(W.QDialogButtonBox.StandardButton.Ok)
    ok.setText("导入模型")
    for span in bounds.values():
        for box in span:
            box.valueChanged.connect(lambda _: ok.setEnabled(all(a.value()<b.value() for a,b in bounds.values())))
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)
    dialog.setMinimumWidth(440)
    if dialog.exec() != W.QDialog.DialogCode.Accepted:
        return None
    return ImportOptions(tip.currentText(), {key:(radians(a.value()),radians(b.value()))
                         for key,(a,b) in bounds.items()}, hinge.value(), slide.value())
