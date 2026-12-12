"""Controls for a read-only, two-axis live comparison."""
from math import ceil, floor, hypot
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from serial.tools.list_ports import comports

from .encoder_live import DEMO_AXES, DEMO_ID
from .encoder_pose import AXES, AxisCalibration, load_profile, profile_data, profile_path, save_profile

BLUE = "#0f62fe"
INK = "#161616"
GRAY = "#525252"


class CaptureSections(C.QAbstractListModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.sections = []

    def replace(self, sections):
        self.beginResetModel()
        self.sections = sections
        self.endResetModel()

    def rowCount(self, parent=C.QModelIndex()):
        return 0 if parent.isValid() else len(self.sections)

    def data(self, index, role=C.Qt.DisplayRole):
        if index.isValid() and role == C.Qt.DisplayRole:
            return f"段 {index.row()+1}   {len(self.sections[index.row()].times)} 帧"


class PlanView(W.QWidget):
    """Top view from the compiled joint anchors. Never fill in a missing limb."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(280,175)
        self.sample = None
        self.bounds = None
        self.setAccessibleName("俯视图，蓝色实线为标定观测，灰色虚线为仿真反馈")

    def display(self, sample):
        self.sample = sample
        self.update()

    def paintEvent(self,event):
        p = G.QPainter(self)
        p.fillRect(self.rect(),G.QColor("white"))
        if not self.sample:
            return
        sim, obs = self.sample["sim_xyz"], self.sample["observed_xyz"]
        all_points = sim + (obs or [])
        # Expand when necessary but avoid zooming on every new measurement.
        x0,y0 = sim[0][:2]
        if self.bounds is None:
            reach = sum(hypot(a[0]-b[0],a[1]-b[1]) for a,b in zip(sim,sim[1:]))
            self.bounds = (x0-.45*reach,x0+.85*reach,y0-.07*reach,y0+.89*reach)
        left,right,bottom,top = self.bounds
        for x,y,_ in all_points:
            left,right,bottom,top = min(left,x),max(right,x),min(bottom,y),max(top,y)
        self.bounds = left,right,bottom,top
        w,h = self.width(),self.height()
        pad = 23
        scale = min((w-pad*2)/max(.1,right-left),(h-pad*2)/max(.1,top-bottom))
        ox,oy = w/2-(left+right)*scale/2,h/2+(bottom+top)*scale/2
        def screen(pos):
            return C.QPointF(ox+pos[0]*scale,oy-pos[1]*scale)
        pitch = .1 if scale >= 250 else .2
        pixels = pitch*scale
        p.setPen(G.QColor("#ededed"))
        for k in range(floor(-ox/pixels),ceil((w-ox)/pixels)):
            x = round(ox+pixels*k)
            p.drawLine(x,0,x,h)
        for k in range(floor(-oy/pixels),ceil((h-oy)/pixels)):
            y = round(oy+pixels*k)
            p.drawLine(0,y,w,y)
        p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        for lines,color,width in ((sim,GRAY,7),(obs,BLUE,3)):
            if not lines:
                continue
            pen = G.QPen(G.QColor(color),width)
            if lines is sim:
                pen.setDashPattern([2.5,1.25])
            p.setPen(pen)
            points = [screen(pt) for pt in lines]
            p.drawPolyline(G.QPolygonF(points))
            p.setPen(G.QPen(G.QColor(color),2))
            p.setBrush(G.QColor("white" if lines is sim else color))
            radius = 7 if lines is sim else 4
            for pt in points:
                p.drawEllipse(pt,radius,radius)
        p.setPen(G.QColor(INK))
        p.drawText(screen(sim[0])+C.QPointF(11,5),"J1")
        p.drawText(screen(sim[1])+C.QPointF(10,-6),"J2")
        p.drawText(12,20,"世界 XY    ↑ +Y    → +X")
        p.drawLine(12,h-12,12+round(pixels),h-12)
        p.drawText(12,h-18,f"{round(1000*pitch)} mm")
        if obs:
            delta = hypot(sim[-1][0]-obs[-1][0],sim[-1][1]-obs[-1][1])*1000
            text = f"末点平面距离  {delta:.1f} mm"
            p.setPen(G.QColor(BLUE))
        else:
            text = "两轴均有效后显示观测臂"
            p.setPen(G.QColor(GRAY))
        p.drawText(w-p.fontMetrics().horizontalAdvance(text)-12,h-12,text)


class PortChoice(W.QDialog):
    def __init__(self, existing, parent):
        super().__init__(parent)
        self.setWindowTitle("只读接收 · MT6701")
        form = W.QFormLayout(self)
        self.port = W.QComboBox()
        self.baud = W.QComboBox()
        self.existing = existing
        self.previous = parent.reader
        self.baud.addItems(["9600","19200","38400","57600","115200","230400","460800","921600"])
        self.baud.setCurrentText(str(self.previous.baud) if self.previous else "115200")
        picker = W.QHBoxLayout()
        picker.addWidget(self.port,1)
        self.refresh_btn = W.QPushButton("刷新")
        self.refresh_btn.clicked.connect(self.refresh)
        picker.addWidget(self.refresh_btn)
        form.addRow("来源",picker)
        form.addRow("波特率",self.baud)
        self.message = W.QLabel()
        self.message.setTextFormat(C.Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        form.addRow(self.message)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Ok|W.QDialogButtonBox.StandardButton.Cancel)
        self.confirm = buttons.button(W.QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.port.currentIndexChanged.connect(self.sync)
        self.refresh()

    def refresh(self):
        prev = self.port.currentData() or (self.previous.port if self.previous else "")
        self.port.clear()
        self.message.setText("只读 RX。端口号可能被复用，请核对设备。打开串口可能使板卡复位。")
        if self.existing and self.existing.connected:
            self.port.addItem("复用串口监视器 · "+self.existing.port,None)
        try:
            for info in sorted(comports()):
                if not self.existing or not self.existing.connected or self.existing.port != info.device:
                    self.port.addItem(info.device+" · "+info.description,info.device)
        except Exception as exc:
            self.message.setText("无法枚举端口 · "+str(exc))
        if self.port.count() == 0:
            self.port.setPlaceholderText("未发现串口，请连接后刷新")
        elif prev:
            self.port.setPlaceholderText(f"原端口 {prev} 不可用，请重新选择")
            self.port.setCurrentIndex(self.port.findData(prev))
        self.sync()

    def sync(self,*_):
        self.baud.setEnabled(bool(self.port.currentData()))
        self.confirm.setEnabled(self.port.currentIndex()>=0)


class CalibrationDialog(W.QDialog):
    """Capture the two counts from exactly one snapshot on opening the dialog."""
    def __init__(self, owner, observation):
        super().__init__(owner)
        self.owner = owner
        self.segment = observation.segment
        self.setWindowTitle("输出轴角度标定")
        self.root,self.model = owner.session.project.root,owner.comparison.calibration
        self.source = owner.source
        self.axes = {}
        self.fields = {}
        layout = W.QVBoxLayout(self)
        info = W.QLabel(f"{owner.source_text}  ·  板时刻 {observation.board_ms if observation.board_ms is not None else '—'} ms\n"
                        "采用打开本窗口时的原码或手动填写。输入独立量得的关节角，J2 相对大臂。\n"
                        "仅适用输出轴每转一圈、传感器一圈的装配。请另取已知姿态复核方向。")
        info.setTextFormat(C.Qt.TextFormat.PlainText)
        info.setWordWrap(True)
        layout.addWidget(info)
        self.identifier = W.QLineEdit(owner.assembly)
        self.identifier.setPlaceholderText("装配标识（区分不同设备和磁钢装配）")
        layout.addWidget(self.identifier)
        grid = W.QGridLayout()
        layout.addLayout(grid)
        for col,title in enumerate(("采用","参考原码","已知角度 °","码增大时","快照原码")):
            grid.addWidget(W.QLabel(title),0,col)
        for row,name in enumerate(AXES,1):
            use = W.QCheckBox(name)
            raw = W.QSpinBox()
            raw.setRange(-1,16383)
            raw.setSpecialValueText("未填写")
            now,reason = observation.readings[name]
            raw.setValue(-1 if now is None else now)
            angle = W.QLineEdit()
            angle.setMaximumWidth(128)
            lo,hi = self.model.limits[name]
            angle.setPlaceholderText(f"{lo:g} 至 {hi:g}")
            direction = W.QComboBox()
            for label,sign in (("请选择",None),("正向 +1",1),("反向 −1",-1)):
                direction.addItem(label,sign)
            capture = W.QPushButton("取 "+str(now) if now is not None else "无效")
            capture.setToolTip(reason)
            capture.setEnabled(now is not None)
            capture.clicked.connect(lambda checked=False,r=raw,v=now:r.setValue(v))
            self.fields[name] = use,raw,angle,direction
            for col,item in enumerate((use,raw,angle,direction,capture)):
                grid.addWidget(item,row,col)
        self.set_values(owner.axes)
        self.status = W.QLabel("装配、端口、来源和编译模型都须与标定一致。")
        self.status.setTextFormat(C.Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = W.QHBoxLayout()
        layout.addLayout(actions)
        if self.source.source=="software_loopback" and self.source.port=="loop://":
            self.demo = W.QPushButton("演示标定")
            self.demo.setToolTip("仅适用于本窗口软件回环生成的示例信号")
            self.demo.setAutoDefault(False)
            self.demo.clicked.connect(self.load_demo)
            actions.addWidget(self.demo)
        for title,func in (("读取标定…",self.load),("取消",self.reject),("仅应用",self.apply),("保存并应用…",self.save)):
            btn = W.QPushButton(title)
            btn.clicked.connect(lambda checked=False,fn=func:self.safe(fn))
            btn.setAutoDefault(False)
            actions.addWidget(btn)
        self.resize(520,self.sizeHint().height())

    def load_demo(self):
        self.identifier.setText(DEMO_ID)
        self.set_values(DEMO_AXES)
        self.status.setText("仅用于「软件回环」按钮生成的信号。请确认来源后点「仅应用」。")

    def set_values(self, axes):
        for name,(use,raw,angle,direction) in self.fields.items():
            use.setChecked(name in axes)
            if name in axes:
                cfg = axes[name]
                raw.setValue(cfg.raw)
                angle.setText(str(cfg.joint_deg))
                direction.setCurrentIndex(direction.findData(cfg.direction))

    def safe(self,fn):
        try:
            fn()
        except (ValueError, OSError, OverflowError) as exc:
            self.status.setText(str(exc))

    def draft(self):
        self.check_source()
        axes = {}
        for n,(use,raw,angle,direction) in self.fields.items():
            if use.isChecked():
                try:
                    value = float(angle.text())
                except ValueError:
                    raise ValueError(f"请填写 {n} 的已知角度") from None
                axes[n] = AxisCalibration(raw.value(),value,direction.currentData())
        profile_data(self.model,self.source,self.identifier.text(),axes)
        return axes

    def check_source(self):
        if (self.owner.source is not self.source or self.owner.host.session is not self.owner.session
                or not self.owner.sections and (not self.source.connected or self.source.segment != self.segment)):
            raise ValueError("连接、板时段或模型已变更。请关闭标定窗口，重新核对来源和原码。")

    def load(self):
        folder = self.root/"firmware"/"calibration"
        path,_ = W.QFileDialog.getOpenFileName(self,"读取标定",str(folder if folder.exists() else self.root),"标定 (*.json)")
        if path:
            axes = load_profile(Path(path),self.model,self.source,self.identifier.text())
            self.set_values(axes)
            self.status.setText("已核对，请检查方向与参考角后应用。")

    def save(self):
        axes = self.draft()
        dest = profile_path(self.root,self.model,self.source,self.identifier.text())
        dest.parent.mkdir(parents=True,exist_ok=True)
        chosen,_ = W.QFileDialog.getSaveFileName(self,"保存标定",str(dest),"标定 (*.json)")
        if chosen:
            self.check_source()
            save_profile(chosen,self.model,self.source,self.identifier.text(),axes)
            self.axes = axes
            self.accept()

    def apply(self):
        self.axes = self.draft()
        self.accept()
