"""在装配发生件树中将不同 STEP 分件映射到工程刚体。"""
from collections import Counter
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .cad_parts import AssemblyPose
from .step_mount import commit, prepare_inputs, read_json, write_json
from .ui_widgets import Viewport

ROOT = Path(__file__).resolve().parents[1]


class StepAssemblyWindow(W.QDialog):
    def __init__(self,host):
        super().__init__(host,C.Qt.WindowType.Window)
        self.host = host
        self.temp = self.job = self.proc = self.pose = self.proposal = None
        self.path = None
        self.nodes,self.items,self.mapping = {},{},{}
        self.mode = "idle"
        self.frame_pending = False
        self.setWindowTitle("从 STEP 装配选择分件")
        self.resize(1010,650)
        outer = W.QVBoxLayout(self)
        top = W.QHBoxLayout()
        self.open_btn = W.QPushButton("打开 STEP 装配…")
        self.open_btn.setObjectName("stepOpen")
        self.open_btn.clicked.connect(self.choose)
        top.addWidget(self.open_btn)
        sample = W.QPushButton("两支架样件")
        sample.setObjectName("stepExample")
        sample.clicked.connect(lambda:self.scan(ROOT/"assets/import/paired_carriers.step"))
        top.addWidget(sample)
        self.source_label = W.QLabel("尚未打开文件")
        self.source_label.setTextFormat(C.Qt.PlainText)
        self.source_label.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Preferred)
        self.source_label.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        top.addWidget(self.source_label,1)
        outer.addLayout(top)
        split = W.QSplitter()
        outer.addWidget(split,1)
        left = W.QWidget()
        l = W.QVBoxLayout(left)
        l.setContentsMargins(0,0,4,0)
        self.filter = W.QLineEdit(placeholderText="筛选零件名、定义或实例路径")
        self.filter.setObjectName("stepFilter")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self.filter_tree)
        filter_row = W.QHBoxLayout()
        filter_row.addWidget(self.filter,1)
        self.mapped = W.QCheckBox("仅已映射")
        self.mapped.setObjectName("stepMappedOnly")
        self.mapped.toggled.connect(self.filter_tree)
        filter_row.addWidget(self.mapped)
        l.addLayout(filter_row)
        self.tree = W.QTreeWidget()
        self.tree.setObjectName("stepTree")
        self.tree.setHeaderLabels(["装配 / 发生件","实例路径","挂载刚体"])
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(W.QAbstractItemView.ExtendedSelection)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0,W.QHeaderView.Stretch)
        self.tree.setColumnWidth(1,75)
        self.tree.setColumnWidth(2,92)
        self.tree.itemSelectionChanged.connect(self.selection)
        l.addWidget(self.tree,1)
        self.detail = W.QLabel("可多选零件，也可选中装配组。")
        self.detail.setWordWrap(True)
        self.detail.setTextFormat(C.Qt.PlainText)
        self.detail.setMinimumHeight(35)
        l.addWidget(self.detail)
        assign = W.QHBoxLayout()
        self.body = W.QComboBox()
        self.body.setObjectName("stepBody")
        self.map_button = W.QPushButton("将所选挂到")
        self.map_button.setObjectName("stepAssign")
        self.map_button.clicked.connect(lambda:self.map_selected(self.body.currentText()))
        self.remove_button = W.QPushButton("移除映射")
        self.remove_button.clicked.connect(lambda:self.map_selected(None))
        assign.addWidget(self.map_button)
        assign.addWidget(self.body,1)
        assign.addWidget(self.remove_button)
        l.addLayout(assign)
        split.addWidget(left)
        right = W.QWidget()
        r = W.QVBoxLayout(right)
        r.setContentsMargins(4,0,0,0)
        form = W.QFormLayout()
        self.origin,self.axis = W.QComboBox(),W.QComboBox()
        self.axis.addItem("CAD 轴与来源坐标轴相同","xyz")
        self.axis.addItem("CAD +Y 向上（X, −Z, Y）","y_up")
        self.origin.setObjectName("stepOrigin")
        self.axis.setObjectName("stepAxis")
        form.addRow("CAD 原点所在系",self.origin)
        form.addRow("CAD 轴向",self.axis)
        line = W.QHBoxLayout()
        self.offset = []
        for key in "XYZ":
            box = W.QDoubleSpinBox(decimals=3,minimum=-1e7,maximum=1e7)
            box.setPrefix(key+" ")
            box.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed)
            box.valueChanged.connect(self.changed)
            self.offset.append(box)
            line.addWidget(box)
        form.addRow("原点偏移 / mm",line)
        self.tolerance = W.QDoubleSpinBox(decimals=2, minimum=.01, maximum=5,value=.15,singleStep=.05)
        self.tolerance.setSuffix(" mm")
        self.tolerance.setToolTip("曲面到三角近似的线偏差。数值越小，网格通常越密。")
        form.addRow("网格线偏差",self.tolerance)
        r.addLayout(form)
        for combo in (self.origin,self.axis):
            combo.currentIndexChanged.connect(self.changed)
        self.tolerance.valueChanged.connect(self.changed)
        self.view = Viewport()
        self.view.setObjectName("stepPreview")
        self.view.tools.button.hide()
        self.view.show_axes = False
        self.view.setMinimumSize(150,90)
        self.view.setToolTip("独立预览 · 左拖旋转，右拖平移，滚轮缩放")
        r.addWidget(self.view,1)
        frames = W.QHBoxLayout()
        self.only = W.QCheckBox("只看新增分件")
        self.only.setChecked(True)
        self.only.toggled.connect(self.fit)
        frames.addWidget(self.only)
        self.fit_btn = W.QPushButton("视角归位")
        self.fit_btn.clicked.connect(self.fit)
        frames.addStretch()
        frames.addWidget(self.fit_btn)
        r.addLayout(frames)
        note = W.QLabel("STEP 导入为外观网格，沿用工程中的碰撞体、质量和惯量。每件采用一种颜色，多种面色会在选件信息中标出。")
        note.setWordWrap(True)
        r.addWidget(note)
        split.addWidget(right)
        split.setSizes([475,465])
        self.status = W.QLabel("打开装配后，选择要导入的发生件并指定其挂载刚体。")
        self.status.setWordWrap(True)
        self.status.setTextFormat(C.Qt.PlainText)
        outer.addWidget(self.status)
        bar = W.QHBoxLayout()
        self.count = W.QLabel()
        self.abort = W.QPushButton("取消任务")
        self.abort.setObjectName("stepAbort")
        self.abort.clicked.connect(self.cancel)
        self.build = W.QPushButton("生成独立预览")
        self.build.setObjectName("stepBuild")
        self.build.clicked.connect(self.prepare)
        self.apply = W.QPushButton("应用所选并复位")
        self.apply.setObjectName("stepApply")
        self.apply.clicked.connect(self.install)
        for b in (self.abort,self.build,self.apply):
            b.setAutoDefault(False)
        bar.addWidget(self.count,1)
        for b in (self.abort,self.build,self.apply):
            bar.addWidget(b)
        outer.addLayout(bar)
        self.timer = C.QTimer(self,interval=50)
        self.timer.timeout.connect(self.draw)
        self.timer.start()
        self.bind_bodies()
        self.controls()

    def bind_bodies(self):
        names = self.host.description["links"]
        old = self.body.currentText() or self.host._link_choice()
        source = self.origin.currentData()
        self.body.clear()
        self.body.addItems(names)
        self.body.setCurrentText(old)
        with C.QSignalBlocker(self.origin):
            self.origin.clear()
            self.origin.addItem("仿真世界 XYZ",None)
            for n in names:
                self.origin.addItem(n,n)
            self.origin.setCurrentIndex(max(0,self.origin.findData(source)))

    def controls(self):
        mapped = len(self.mapping)
        self.count.setText(f"已映射 {mapped} 个发生件")
        self.build.setEnabled(bool(mapped) and self.mode in ("idle","ready"))
        self.apply.setEnabled(self.mode=="ready")
        self.abort.setEnabled(self.proc is not None)
        self.abort.setText("取消预览" if self.mode=="ready" else "取消任务")
        self.only.setEnabled(self.mode=="ready")
        self.fit_btn.setEnabled(self.mode=="ready")
        self.selection()

    def choose(self):
        file,_ = W.QFileDialog.getOpenFileName(self,"选择 STEP 装配",str(self.path.parent if self.path else self.host.project.root),
                                               "STEP 装配 (*.step *.stp);;所有文件 (*)")
        if file:
            self.scan(file)

    def _stop(self):
        proc,self.proc = self.proc,None
        if proc is not None:
            if proc.state()!=C.QProcess.NotRunning:
                proc.kill()
                proc.waitForFinished(2500)
            proc.deleteLater()
        self.mode = "idle"
        self.proposal = self.pose = None
        self.frame_pending = False
        self.view.image = G.QImage()
        self.view.update()
        if self.job:
            self.job.cleanup()
            self.job = None

    def cancel(self):
        self._stop()
        self.status.setText("任务已取消。")
        self.controls()

    def changed(self,*_):
        if self.mode in ("mesh","stage","ready"):
            self.cancel()
        if self.nodes:
            self.status.setText("映射与坐标已更改，生成预览可核对选件和冻结姿态。")

    def _process(self,mode,module,args):
        self.mode = mode
        p = self.proc = C.QProcess(self)
        p.setWorkingDirectory(str(ROOT))
        p.setProcessEnvironment(C.QProcessEnvironment.systemEnvironment())
        self.buffer = b""
        self.stderr = ""
        p.readyReadStandardOutput.connect(lambda:self._stdout(p))
        p.readyReadStandardError.connect(lambda:self._stderr(p))
        p.finished.connect(lambda code,status:self.finished(p,code))
        p.errorOccurred.connect(lambda error:self.failed(p,p.errorString()) if error==C.QProcess.FailedToStart else None)
        p.start(sys.executable,["-u","-m",module,*map(str,args)])
        self.controls()

    def _stderr(self,p):
        data = bytes(p.readAllStandardError())
        if self.proc is p:
            self.stderr = (self.stderr+data.decode("utf8","replace"))[-2000:]

    def _stdout(self,p):
        raw = bytes(p.readAllStandardOutput())
        if self.proc is not p or self.mode not in ("stage","ready"):
            return
        self.buffer += raw
        while b"\n" in self.buffer:
            line,self.buffer = self.buffer.split(b"\n",1)
            if not line.startswith(b"ARMSTUDIO_STEP "):
                continue
            try:
                msg = json.loads(line[len(b"ARMSTUDIO_STEP "):])
                if msg["kind"]=="ready":
                    self.proposal = read_json(self.folder/"proposal.json")
                    self.mode = "ready"
                    self.fit()
                    self.status.setText(f"已核对 {len(self.mapping)} 个外观，冻结于 {self.pose.stamp:.3f} s。可旋转预览，应用后复位。")
                    self.controls()
                elif msg["kind"]=="frame":
                    image = G.QImage(str(self.folder/"view.png"))
                    if image.isNull():
                        raise ValueError("独立预览未生成有效图像")
                    self.view.image = image
                    self.view.update()
                    self.frame_pending = False
                elif msg["kind"]=="error":
                    self.failed(p,msg["message"])
                    return
            except (KeyError,OSError,ValueError) as exc:
                self.failed(p,str(exc))
                return

    def failed(self,p,message):
        if p is not self.proc:
            return
        self._stop()
        self.status.setText("STEP 操作未完成 · "+str(message))
        self.controls()

    def finished(self,p,code):
        if p is not self.proc:
            return
        mode = self.mode
        try:
            if mode not in ("scan","mesh"):
                raise ValueError(self.stderr or "独立预览进程已退出")
            result = read_json(self.scan_result if mode=="scan" else self.folder/"meshes.json")
            if code or not result.get("ok"):
                raise ValueError(result.get("error") or self.stderr or "STEP 子进程未完成")
            self.proc = None
            p.deleteLater()
            if mode=="scan":
                self.catalog = result
                self.make_tree()
                self.mode = "idle"
                n = sum(self.leaf(item) for item in self.nodes.values())
                self.status.setText(f"装配已读取 · {n} 个可网格化发生件。可多选后指定挂载刚体。")
                self.controls()
            else:
                self.status.setText("正在独立编译候选外观，核对装配坐标…")
                self._process("stage","studio.step_mount",[self.folder])
        except (ValueError,OSError,KeyError,TypeError) as exc:
            if self.proc is None:
                self._stop()
                self.status.setText(str(exc))
                self.controls()
            else:
                self.failed(p,str(exc))

    def scan(self,file):
        self._stop()
        if self.temp:
            self.temp.cleanup()
        self.temp = TemporaryDirectory(prefix="armstudio-step-")
        self.scan_result = Path(self.temp.name)/"scan.json"
        self.path = Path(file).resolve()
        self.source_label.setText(self.path.name)
        self.source_label.setToolTip(str(self.path))
        self.nodes,self.items,self.mapping = {},{},{}
        self.tree.clear()
        self.mapped.setChecked(False)
        self.filter.clear()
        self.bind_bodies()
        self.status.setText("正在后台读取 STEP 层级与重复实例…")
        self._process("scan","studio.step_worker",["scan",self.path,self.scan_result])

    @staticmethod
    def leaf(node):
        return node["kind"]=="part" and node.get("selectable",True)

    def make_tree(self):
        self.nodes = {row["id"]:row for row in self.catalog["nodes"]}
        self.def_counts = Counter(row["definition"] for row in self.nodes.values() if self.leaf(row))
        self.tree.setUpdatesEnabled(False)
        try:
            for key,node in self.nodes.items():
                parent = self.items.get(node["parent"],self.tree)
                name = node["name"] or node["part_name"] or key
                item = W.QTreeWidgetItem(parent,[name,key,""])
                item.setData(0,C.Qt.UserRole,key)
                item.setToolTip(0,f"{node['part_name']}\n定义 {node['definition']} · 发生件 {key}")
                if not node.get("selectable",True):
                    item.setForeground(0,G.QBrush(G.QColor("#697b80")))
                self.items[key] = item
            self.tree.expandToDepth(1)
        finally:
            self.tree.setUpdatesEnabled(True)
        self.filter_tree()

    def filter_tree(self,*_):
        needle = self.filter.text().strip().casefold()
        match = set()
        for key,node in self.nodes.items():
            values = (key,node["name"],node["part_name"],node["definition"])
            direct = any(needle in str(v).casefold() for v in values)
            # 文件顶层常与待找的零件同名。仅内部装配组可把匹配扩展到整棵子树。
            include_group = node["parent"] is not None or self.leaf(node) or needle==str(node["name"]).casefold()
            if not needle or (direct and include_group) or node["parent"] in match:
                match.add(key)
        visible = set(match)
        if self.mapped.isChecked():
            visible.intersection_update(self.mapping)
        for key in reversed(self.nodes):
            if key in visible:
                visible.add(self.nodes[key]["parent"])
        for key,item in self.items.items():
            item.setHidden(key not in visible)
            if (needle or self.mapped.isChecked()) and key in visible and item.childCount():
                item.setExpanded(True)
        self.selection()

    def selected_ids(self):
        selected = {i.data(0,C.Qt.UserRole) for i in self.tree.selectedItems() if not i.isHidden()}
        ids = []
        for key,node in self.nodes.items():
            if node["parent"] in selected and not self.items[key].isHidden():
                selected.add(key)
            if key in selected and self.leaf(node):
                ids.append(key)
        return ids

    def selection(self):
        ids = self.selected_ids()
        current = self.tree.currentItem()
        node = self.nodes.get(current.data(0,C.Qt.UserRole),{}) if current is not None else {}
        self.map_button.setEnabled(bool(ids) and self.body.count()>0)
        self.remove_button.setEnabled(any(k in self.mapping for k in ids))
        if len(ids)==1:
            n = self.nodes[ids[0]]
            colors = len(n.get("face_colors",[]))
            color_note = f"{colors} 种面色，预览采用单色" if colors > 1 else (
                "已读取 STEP 色" if n.get("rgba") else "使用默认外观色")
            self.detail.setText(f"{n['part_name']} · 定义共 {self.def_counts[n['definition']]} 个实例 · "
                                f"{n.get('solids',0)} 个实体 · {n.get('faces',0)} 个面 · {color_note}")
        elif ids:
            self.detail.setText(f"选中 {len(ids)} 个可见发生件。整组映射包含其中全部可见叶件。")
        elif node.get("selectable") is False:
            self.detail.setText("此项没有可三角化的面。基准线和点可用于查看装配层级。")
        else:
            self.detail.setText("可多选零件，也可选中装配组。")

    def map_selected(self,target):
        ids = self.selected_ids()
        if not ids:
            return
        self.changed()
        for key in ids:
            if target:
                self.mapping[key] = target
            else:
                self.mapping.pop(key,None)
            self.items[key].setText(2,target or "")
        self.filter_tree()
        self.controls()

    def prepare(self):
        if not self.mapping or self.temp is None:
            return
        self._stop()
        try:
            self.pose = AssemblyPose(self.host.session)
            if any(t not in self.pose.frames for t in self.mapping.values()):
                raise ValueError("活动模型的刚体列表已改变，请重新打开装配并映射")
            self.job = TemporaryDirectory(prefix="preview-",dir=self.temp.name)
            self.folder = Path(self.job.name)
            (self.folder/"meshes").mkdir()
            parts = {key:dict(name=self.nodes[key]["name"],part_name=self.nodes[key]["part_name"],
                              definition=self.nodes[key]["definition"],cad_transform=self.nodes[key]["transform"],
                              color_source=self.nodes[key].get("color_source"),body=link)
                     for key,link in self.mapping.items()}
            options = dict(sha256=self.catalog["sha256"],linear_mm=self.tolerance.value(),angular_rad=.35)
            prepare_inputs(self.folder,self.pose,dict(options,parts=parts,filename=self.path.name,
                           source=self.origin.currentData(),axis=self.axis.currentData(),offset=[f.value() for f in self.offset]))
            request = self.folder/"request.json"
            write_json(request,dict(options,ids=list(parts)))
            self.status.setText(f"正在从 STEP 网格化 {len(parts)} 个发生件…")
            self._process("mesh","studio.step_worker",["tessellate",self.path,self.folder/"meshes.json",
                                                      "--request",request,"--out",self.folder/"meshes"])
        except (ValueError,OSError,KeyError) as exc:
            self._stop()
            self.status.setText(str(exc))
            self.controls()

    def fit(self,*_):
        if self.proposal:
            bounds = self.proposal["bounds" if self.only.isChecked() else "assembly_bounds"]
            self.view.home([],bounds)
            self.view.dirty = True

    def draw(self):
        if self.mode!="ready" or self.frame_pending or not self.view.dirty or self.proc is None:
            return
        w,h = self.view.width(),self.view.height()
        factor = min(1,800/max(1,w,h))
        shot = dict(width=max(48,round(w*factor)),height=max(48,round(h*factor)),az=self.view.azimuth,el=self.view.elevation,
                    distance=self.view.distance,center=list(self.view.center),only=self.only.isChecked())
        self.view.dirty = False
        self.frame_pending = True
        self.proc.write((json.dumps(shot)+"\n").encode("utf8"))

    def install(self):
        if self.mode!="ready":
            return
        try:
            commit(self.host,self.pose,self.folder,self.proposal)
        except (ValueError,OSError,RuntimeError,KeyError) as exc:
            self.status.setText(str(exc))
            return
        n = len(self.mapping)
        self._stop()
        for key in self.mapping:
            self.items[key].setText(2,"")
        self.mapping.clear()
        self.mapped.setChecked(False)
        self.bind_bodies()
        self.controls()
        self.status.setText(f"已保存 {n} 个 STEP 外观并复位。要撤销本批，使用模型菜单中的批量挂载窗口。")

    def release(self):
        self.timer.stop()
        self._stop()
        if self.temp:
            self.temp.cleanup()
            self.temp = None

    def reject(self):
        self.release()
        super().reject()

    def closeEvent(self,event):
        self.release()
        super().closeEvent(event)
