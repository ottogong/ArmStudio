"""模型菜单中的连杆碰撞体编辑。变更先留在对话框，保存后切换模型修订。"""
import numpy as np
import mujoco as mj
from PySide6 import QtWidgets as W

from .colliders import CollisionDraft, DIMENSIONS, mesh_box


TITLES = {"box":"长方体", "sphere":"球体", "capsule":"胶囊", "cylinder":"圆柱"}
FIELDS = {"box":("X 全长", "Y 全长", "Z 全长"), "sphere":("半径",),
          "capsule":("半径", "两端球心距"), "cylinder":("半径", "轴向全长")}


def vector(row, layout):
    values = []
    for label in row:
        text = W.QLabel(label)
        spin = W.QDoubleSpinBox(decimals=6, minimum=-1e9, maximum=1e9)
        layout.addWidget(text)
        layout.addWidget(spin, 1)
        values.append((text, spin))
    return values


def set_values(fields, values):
    for (_, field), value in zip(fields, values):
        field.setValue(float(value))


def values(fields):
    return np.array([field.value() for _,field in fields])


class ShapeDialog(W.QDialog):
    def __init__(self, manager, geom):
        super().__init__(manager)
        self.manager = manager
        self.geom = geom
        link = manager.link.currentText()
        self.setWindowTitle("碰撞体 · " + link)
        outer = W.QVBoxLayout(self)
        form = W.QFormLayout()
        outer.addLayout(form)
        self.name = W.QLineEdit(geom.getAttribute("name") if geom else manager.draft.unique_name(link))
        form.addRow("几何名称", self.name)
        self.kind = W.QComboBox()
        for k, label in TITLES.items():
            self.kind.addItem(label, k)
        form.addRow("形状", self.kind)
        widgets = []
        for title in ("中心 · mm", "局部旋转 · °", "尺寸 · mm"):
            line = W.QHBoxLayout()
            form.addRow(title, line)
            widgets.append(vector(("X","Y","Z"), line))
        self.pos, self.euler, self.size = widgets
        for _, field in self.size:
            field.setMinimum(0)
            field.setValue(10)
        self.kind.currentIndexChanged.connect(self.labels)
        if geom is not None:
            kind = geom.getAttribute("type")
            self.kind.setCurrentIndex(self.kind.findData(kind))
            set_values(self.pos, np.fromstring(geom.getAttribute("pos"), sep=" ")*1000)
            set_values(self.euler, np.rad2deg(np.fromstring(geom.getAttribute("euler"), sep=" ")))
            set_values(self.size, np.fromstring(geom.getAttribute("size"), sep=" ")*DIMENSIONS[kind]*1000)
        self.labels()
        self.mesh = W.QComboBox()
        model = manager.host.session.engine.model
        body = model.body(link)
        for g in range(int(body.geomadr[0]), int(body.geomadr[0])+int(body.geomnum[0])):
            if model.geom_type[g] == mj.mjtGeom.mjGEOM_MESH:
                self.mesh.addItem(model.geom(g).name or f"网格 #{g}", g)
        if self.mesh.count():
            self.fit_button = W.QPushButton("按网格填入外框")
            self.fit_button.clicked.connect(self.fit)
            line = W.QHBoxLayout()
            line.addWidget(self.mesh, 1)
            line.addWidget(self.fit_button)
            form.addRow("连杆局部包围盒", line)
        self.message = W.QLabel()
        self.message.setWordWrap(True)
        outer.addWidget(self.message)
        self.buttons = W.QDialogButtonBox(W.QDialogButtonBox.Ok | W.QDialogButtonBox.Cancel)
        self.buttons.accepted.connect(self.apply)
        self.buttons.rejected.connect(self.reject)
        outer.addWidget(self.buttons)

    def labels(self):
        labels = FIELDS[self.kind.currentData()]
        for i, (label, spin) in enumerate(self.size):
            label.setVisible(i < len(labels))
            spin.setVisible(i < len(labels))
            if i < len(labels):
                label.setText(labels[i])

    def fit(self):
        pos, size = mesh_box(self.manager.host.session.engine.model, self.manager.link.currentText(), self.mesh.currentData())
        self.kind.setCurrentIndex(self.kind.findData("box"))
        set_values(self.pos, pos*1000)
        set_values(self.euler, [0,0,0])
        set_values(self.size, size*1000)
        self.message.setText("已填入连杆局部轴对齐外框。指间空隙、凹槽可拆成多个较小的碰撞体。")

    def apply(self):
        kind = self.kind.currentData()
        try:
            self.manager.draft.put(self.manager.link.currentText(), self.name.text(), kind, values(self.pos)/1000,
                                   np.deg2rad(values(self.euler)), values(self.size)[:len(DIMENSIONS[kind])]/1000,
                                   original=self.geom.getAttribute("name") if self.geom is not None else None)
        except ValueError as exc:
            self.message.setText(str(exc))
            return
        self.accept()


class ColliderDialog(W.QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.host, self.draft = host, CollisionDraft(host.project)
        self.setWindowTitle("连杆碰撞体")
        self.resize(680, 440)
        outer = W.QVBoxLayout(self)
        form = W.QFormLayout()
        outer.addLayout(form)
        self.link = W.QComboBox()
        self.link.addItems(self.draft.bodies)
        self.link.setCurrentText(host._link_choice())
        form.addRow("目标连杆", self.link)
        self.table = W.QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["几何名称", "形状", "来源"])
        self.table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(W.QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(0, W.QHeaderView.Stretch)
        outer.addWidget(self.table, 1)
        self.detail = W.QPlainTextEdit(readOnly=True)
        self.detail.setMaximumHeight(65)
        outer.addWidget(self.detail)
        row = W.QHBoxLayout()
        outer.addLayout(row)
        self.add = W.QPushButton("添加…")
        self.edit = W.QPushButton("编辑…")
        self.delete = W.QPushButton("移除")
        for button in (self.add, self.edit, self.delete):
            row.addWidget(button)
        row.addStretch()
        self.message = W.QLabel("选中几何可查看原始 MJCF（米、弧度）。保存会载入新模型的初态，并显示碰撞层。")
        self.message.setWordWrap(True)
        outer.addWidget(self.message)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Save | W.QDialogButtonBox.Cancel)
        self.save = buttons.button(W.QDialogButtonBox.Save)
        self.save.setEnabled(False)
        buttons.accepted.connect(self.apply)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        self.add.clicked.connect(lambda:self.form(None))
        self.edit.clicked.connect(lambda:self.form(self.selected()))
        self.delete.clicked.connect(self.remove)
        self.table.itemSelectionChanged.connect(self.refresh_selected)
        self.link.currentTextChanged.connect(lambda _: self.refresh())
        self.refresh()

    def selected(self):
        index = self.table.currentRow()
        return self.draft.geoms(self.link.currentText())[index] if index >= 0 else None

    def refresh_selected(self):
        geom = self.selected()
        editable = geom is not None and self.draft.editable(self.link.currentText(), geom.getAttribute("name"))
        self.edit.setEnabled(editable)
        self.delete.setEnabled(editable)
        self.detail.setPlainText(geom.toxml() if geom is not None else "")

    def refresh(self, select=None):
        self.table.blockSignals(True)
        self.table.clearSelection()
        self.table.setRowCount(0)
        link = self.link.currentText()
        row = 0
        for i, geom in enumerate(self.draft.geoms(link)):
            name = geom.getAttribute("name")
            if name == select:
                row = i
            kind = geom.getAttribute("type") or ("mesh" if geom.hasAttribute("mesh") else "sphere")
            owner = "原模型 · 只读"
            if name in self.draft.owned:
                owner = "本工具" if self.draft.editable(link, name) else "已从 XML 修改 · 只读"
            self.table.insertRow(i)
            for j, text in enumerate((name or "（未命名）", TITLES.get(kind,kind), owner)):
                self.table.setItem(i, j, W.QTableWidgetItem(text))
        if self.table.rowCount():
            self.table.selectRow(row)
        self.table.blockSignals(False)
        self.refresh_selected()

    def form(self, geom):
        form = ShapeDialog(self, geom)
        if form.exec():
            self.save.setEnabled(True)
            self.refresh(form.name.text().strip())

    def remove(self):
        self.draft.remove(self.link.currentText(), self.selected().getAttribute("name"))
        self.save.setEnabled(True)
        self.refresh()

    def apply(self):
        try:
            self.host._change(self.draft.apply, ("link", self.link.currentText()))
        except (ValueError, RuntimeError, OSError) as exc:
            self.message.setText(f"保存失败，原工程仍可用。{exc}")
            return
        self.host.overlays[0].setChecked(True)
        self.accept()
