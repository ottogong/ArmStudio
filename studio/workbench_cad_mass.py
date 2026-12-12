"""Project tool for an explicit STEP mass budget. Writes models only to new copies."""
import xml.etree.ElementTree as ET

from PySide6 import QtCore as C, QtWidgets as W

from . import cad_mass as mass
from .project import local_file


def values(numbers, scale=1., digits=5):
    return "  ".join(f"{v*scale:.{digits}g}" for v in numbers)


class CadMassWindow(W.QDialog):
    def __init__(self, host):
        super().__init__(host, C.Qt.Window)
        self.host = host
        self.project = host.project
        self.catalog, self.inputs = None, {}
        self.dirty = False
        self.setWindowTitle("STEP 分件质量与连杆惯量")
        self.resize(1000, 708)
        outer = W.QVBoxLayout(self)
        self.info = W.QLabel()
        self.info.setWordWrap(True)
        outer.addWidget(self.info)
        self.controls = W.QWidget()
        outer.addWidget(self.controls, 1)
        panel = W.QVBoxLayout(self.controls)
        panel.setContentsMargins(0, 0, 0, 0)
        top = W.QHBoxLayout()
        panel.addLayout(top)
        top.addWidget(W.QLabel("机器人连杆"))
        self.body = W.QComboBox()
        top.addWidget(self.body)
        self.filter = W.QLineEdit(placeholderText="按编号、装配组或零件名筛选")
        top.addWidget(self.filter, 1)
        self.all_visible = W.QPushButton("选中可见分件")
        top.addWidget(self.all_visible)
        self.table = W.QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["编号", "STEP 零件", "装配组", "体积 cm³", "质量输入", "依据"])
        self.table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(W.QAbstractItemView.ExtendedSelection)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(1, W.QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(5, W.QHeaderView.Stretch)
        self.table.setColumnWidth(0, 77)
        self.table.setColumnWidth(2, 153)
        self.table.setColumnWidth(3, 92)
        self.table.setColumnWidth(4, 117)
        panel.addWidget(self.table, 1)
        self.detail = W.QLabel()
        self.detail.setWordWrap(True)
        panel.addWidget(self.detail)
        apply_row = W.QHBoxLayout()
        panel.addLayout(apply_row)
        self.mode = W.QComboBox()
        for label, key in (("假设均匀密度 kg/m³","density_kg_m3"),("单件质量 g","mass_g"),
                           ("选件合计 g（按体积分摊）","group_mass_g"),
                           ("排除分件并注明原因","excluded"),("撤销所选输入","clear")):
            self.mode.addItem(label, key)
        apply_row.addWidget(self.mode)
        self.value = W.QDoubleSpinBox(decimals=6, minimum=0, maximum=1e9)
        self.value.setSpecialValueText("未输入")
        apply_row.addWidget(self.value)
        self.note = W.QLineEdit(placeholderText="必填依据，例如称重日期或假设密度的来源")
        apply_row.addWidget(self.note, 1)
        self.assign = W.QPushButton("写入所选行")
        apply_row.addWidget(self.assign)
        self.summary = W.QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        panel.addWidget(self.summary)
        buttons = W.QHBoxLayout()
        panel.addLayout(buttons)
        self.load = W.QPushButton("打开称重表…")
        self.save = W.QPushButton("另存称重表…")
        self.apply = W.QPushButton("选择完整连杆，另存个人工程…")
        buttons.addWidget(self.load)
        buttons.addWidget(self.save)
        buttons.addStretch()
        buttons.addWidget(self.apply)
        self.status = W.QLabel()
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        self.body.currentIndexChanged.connect(self.refresh)
        self.filter.textChanged.connect(self.refresh)
        self.all_visible.clicked.connect(self.table.selectAll)
        self.table.itemSelectionChanged.connect(self.show_detail)
        self.mode.currentIndexChanged.connect(self.edit_mode)
        self.assign.clicked.connect(self.assign_rows)
        self.save.clicked.connect(self.export_table)
        self.load.clicked.connect(self.import_table)
        self.apply.clicked.connect(self.apply_version)
        try:
            self.catalog = mass.load_catalog(self.project)
            self.original = ET.parse(local_file(self.project.root,self.project.data["robot"])).getroot()
            path = self.project.root/mass.INPUTS
            if path.exists():
                self.inputs = mass.read_inputs(path, self.catalog)
            self.info.setText(f'{self.catalog["source"]}  ·  {len(self.catalog["parts"])} 个 STEP 发生件\n'
                              '每件内按均匀分布估算质心与惯量。舵机内部、实际材质及装配重叠需要用户核实。')
            self.body.addItems(list(mass.results(self.catalog, self.inputs)))
            self.refresh()
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self.info.setText("当前工程需要与装配一致的 engineering/step-solids.json。随附的一代 B125 已包含清单。")
            self.status.setText(str(exc))
            self.controls.setDisabled(True)

    def edit_mode(self):
        kind = self.mode.currentData()
        self.value.setEnabled(kind in ("density_kg_m3", "mass_g", "group_mass_g"))
        self.note.setEnabled(kind != "clear")

    def refresh(self):
        if not self.catalog or not self.body.currentText():
            return
        body = self.body.currentText()
        query = self.filter.text().strip().casefold()
        self.visible = [p for p in self.catalog["parts"] if p["body"] == body and
                        query in " ".join(p[k] for k in ("name","group","id")).casefold()]
        self.table.clearSelection()
        self.table.setRowCount(len(self.visible))
        for i, p in enumerate(self.visible):
            e = self.inputs.get(p["id"], {})
            kind = e.get("kind")
            spec = {"mass_g":f'{e.get("value")} g', "density_kg_m3":f'{e.get("value")} kg/m³',
                    "excluded":"已排除"}.get(kind,"待填写")
            volume = p.get("volume_m3")
            texts = [p["id"], p["name"], p["group"], f"{volume*1e6:.5g}" if volume else "缺失", spec, e.get("note","")]
            for col, t in enumerate(texts):
                cell = W.QTableWidgetItem(t)
                cell.setToolTip(t)
                self.table.setItem(i,col,cell)
        self.reports = mass.results(self.catalog, self.inputs)
        r = self.reports[body]
        old = next(b for b in self.original.iter("body") if b.get("name")==body).find("inertial")
        baseline = (f'工程原质量 {old.get("mass")} kg' if old is not None else "工程原模型由几何推导惯量")
        coverage = f'{baseline}。已计 {r["included"]}/{r["total"]} 件，排除 {len(r["excluded"])} 件，待补 {len(r["missing"])} 件。'
        if r["included"]:
            state = "连杆估算" if r["complete"] else "已覆盖分件的小计"
            coverage += (f'\n{state}  {r["mass_kg"]:.6g} kg　质心 XYZ（连杆 mm）  {values(r["center_m"],1000)}'
                         f'\n质心惯量（kg·m²，xx yy zz xy xz yz）  {values(r["inertia_kg_m2"])}')
        self.summary.setText(coverage)
        self.apply.setEnabled(any(r["complete"] for r in self.reports.values()))
        self.show_detail()

    def selected(self):
        return [self.visible[i.row()] for i in self.table.selectionModel().selectedRows()]

    def show_detail(self):
        selected = self.selected() if hasattr(self, "visible") else []
        if len(selected) == 1:
            p = selected[0]
            self.detail.setText(p.get("problem") or f'分件 {p["id"]}　几何质心（连杆 mm）  {values(p["center_m"],1000)}\n'
                                f'单位密度中心张量（m⁵，xx yy zz xy xz yz）  {values(p["unit_inertia_m5"])}')
        else:
            self.detail.setText(f"已选 {len(selected)} 件。可按 Ctrl 或 Shift 多选，用同一假设密度填写一组。")

    def assign_rows(self):
        try:
            selected = self.selected()
            if not selected:
                raise ValueError("请先选中表格里的分件。")
            kind = self.mode.currentData()
            if kind == "mass_g" and len(selected) != 1:
                raise ValueError("单件质量请只选择一行，防止把整组称重重复分配给每件。")
            proposal = self.inputs.copy()
            if kind == "group_mass_g":
                proposal.update(mass.distribute_group_mass(selected, self.value.value(), self.note.text()))
            elif kind == "clear":
                for p in selected:
                    proposal.pop(p["id"], None)
            else:
                value = mass.entry(kind, self.value.value(), self.note.text())
                proposal.update({p["id"]: value for p in selected})
            mass.results(self.catalog, proposal)
            self.inputs = proposal
            self.dirty = True
            self.status.setText(f"已更新内存中的 {len(selected)} 个分件。")
            self.refresh()
        except ValueError as exc:
            self.status.setText(str(exc))

    def export_table(self):
        filename, _ = W.QFileDialog.getSaveFileName(self, "另存称重表", str(self.project.root/"分件称重.mass.json"), "称重表 (*.mass.json)")
        if filename:
            try:
                if not filename.lower().endswith(".mass.json"):
                    raise ValueError("请选择 .mass.json 文件名。")
                mass.save_inputs(filename, self.catalog, self.inputs)
                self.dirty = False
                self.status.setText(f"称重表已保存至 {filename}")
            except (OSError, ValueError) as exc:
                self.status.setText(str(exc))

    def discard(self):
        return not self.dirty or W.QMessageBox.question(
            self, "称重表有修改", "放弃尚未另存的称重表修改？",
            W.QMessageBox.Discard|W.QMessageBox.Cancel, W.QMessageBox.Cancel) == W.QMessageBox.Discard

    def import_table(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "打开称重表", str(self.project.root), "称重表 (*.json)")
        if path:
            try:
                new = mass.read_inputs(path, self.catalog)
                if self.discard():
                    self.inputs, self.dirty = new, False
                    self.refresh()
                    self.status.setText(f"已读取 {path}")
            except (KeyError, ValueError, TypeError, OSError) as exc:
                self.status.setText(str(exc))

    def choose_bodies(self):
        dialog = W.QDialog(self)
        dialog.setWindowTitle("选择写入副本的连杆")
        layout = W.QVBoxLayout(dialog)
        checks = []
        for body, report in self.reports.items():
            check = W.QCheckBox(f'{body}　{report["mass_kg"]:.6g} kg　待补 {len(report["missing"])} 件')
            check.setChecked(body == self.body.currentText() and report["complete"])
            check.setEnabled(report["complete"])
            layout.addWidget(check)
            checks.append((body,check))
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Ok|W.QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        return [b for b,c in checks if c.isChecked()] if dialog.exec() else []

    def apply_version(self):
        bodies = self.choose_bodies()
        if not bodies:
            return
        folder = W.QFileDialog.getExistingDirectory(self, "个人工程的新空目录", str(self.project.root.parent))
        if not folder:
            return
        message = (f"在 {folder} 生成个人工程版本？\n将把 {', '.join(bodies)} 的质量、质心和惯量换为本表估算，"
                   "并附上称重依据。原工程保持原参数。")
        if W.QMessageBox.question(self, "确认输出估算模型", message, W.QMessageBox.Yes|W.QMessageBox.Cancel,
                                  W.QMessageBox.Cancel) != W.QMessageBox.Yes:
            return
        try:
            clone = mass.save_version(self.host.project, self.catalog, self.inputs, bodies, folder)
            self.dirty = False
            self.status.setText(f"个人版本已生成。可用“打开工程”选择 {clone.root/'project.json'}")
        except (KeyError, ValueError, OSError, RuntimeError) as exc:
            self.status.setText(str(exc))

    def closeEvent(self, event):
        if self.discard():
            event.accept()
        else:
            event.ignore()
