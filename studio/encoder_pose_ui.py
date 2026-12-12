"""已保存的 V2 / R2 串口 RX 帧与仿真参考快照的只读三维比较。"""
from math import ceil, degrees
from pathlib import Path
from threading import Event

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .encoder_pose import (AXES, AxisCalibration, PoseModel, load_profile, profile_data,
                           profile_path, raw_reading, read_capture, save_profile)

EXAMPLE = Path(__file__).resolve().parents[1]/"assets/telemetry"
EXAMPLE_ASSEMBLY = "软件回环教学夹具"


class CaptureReader(C.QThread):
    def __init__(self,path,parent):
        super().__init__(parent)
        self.path = Path(path)
        self.cancelled = Event()
        self.sections = []
        self.error = ""

    def run(self):
        try:
            self.sections = read_capture(self.path,self.cancelled)
        except (OSError,ValueError,TypeError,OverflowError,RecursionError) as exc:
            self.error = str(exc)


class EncoderPoseWindow(W.QMainWindow):
    def __init__(self, project, live, parent):
        super().__init__(parent)
        self.setWindowFlag(C.Qt.WindowType.Window, True)
        self.setAttribute(C.Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("输出轴编码器姿态 · "+project.data["name"])
        self.resize(960,690)
        self.project = project
        self.model = PoseModel(project,live)
        self.sections, self.axes = [], {}
        self.closing = False
        self.reader = self.section = self.last_state = self.last_calibration = None
        self.timer = C.QTimer(self)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self._tick)
        self.elapsed = C.QElapsedTimer()
        self._build()
        self._reference_image = None

    def _build(self):
        box = W.QWidget()
        self.setCentralWidget(box)
        layout = W.QVBoxLayout(box)
        top = W.QHBoxLayout()
        layout.addLayout(top)
        for title,fn in (("打开串口日志…",self.choose),("软件回环样例",self.example)):
            button = W.QPushButton(title)
            button.clicked.connect(fn)
            top.addWidget(button)
        self.segment = W.QComboBox()
        self.segment.currentIndexChanged.connect(self.set_segment)
        top.addWidget(self.segment,1)
        self.source = W.QLabel("打开 Arduino 串口监视器保存的 JSONL")
        self.source.setTextFormat(C.Qt.TextFormat.PlainText)
        self.source.setWordWrap(True)
        layout.addWidget(self.source)
        images = W.QHBoxLayout()
        layout.addLayout(images,1)
        self.views = []
        for title in ("编码器映射姿态", "参考 · "+self.model.reference_name):
            column = W.QVBoxLayout()
            images.addLayout(column,1)
            column.addWidget(W.QLabel(title))
            label = W.QLabel()
            label.setAlignment(C.Qt.AlignmentFlag.AlignCenter)
            label.setMinimumSize(130,100)
            label.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Expanding)
            label.setStyleSheet("background:#1e3039")
            column.addWidget(label,1)
            self.views.append(label)
        line = W.QHBoxLayout()
        layout.addLayout(line)
        self.play = W.QPushButton("播放")
        self.play.clicked.connect(self.toggle)
        line.addWidget(self.play)
        self.slider = W.QSlider(C.Qt.Orientation.Horizontal)
        self.slider.valueChanged.connect(self.draw)
        line.addWidget(self.slider,1)
        self.clock = W.QLabel("— s")
        line.addWidget(self.clock)
        self.readout = W.QLabel("J1 / J2 尚无样本。其他关节和场景物体沿用右侧快照。")
        self.readout.setWordWrap(True)
        layout.addWidget(self.readout)
        group = W.QGroupBox("输出轴标定 · 每圈 16384 码，编码器与关节 1∶1")
        grid = W.QGridLayout(group)
        layout.addWidget(group)
        self.assembly = W.QLineEdit()
        self.assembly.setPlaceholderText("填写可识别同一装配与两只传感器的标识")
        self.assembly.textChanged.connect(self.clear_mapping)
        grid.addWidget(W.QLabel("装配标识"),0,0)
        grid.addWidget(self.assembly,0,1,1,4)
        self.fields = {}
        for j,title in enumerate(("采用该轴","已知姿态原码","该姿态模型角 °","码增大时的方向")):
            grid.addWidget(W.QLabel(title),1,j)
        for i,name in enumerate(AXES,2):
            enabled = W.QCheckBox(name)
            raw = W.QSpinBox()
            raw.setRange(0,16383)
            angle = W.QDoubleSpinBox()
            angle.setDecimals(4)
            lo,hi = self.model.limits[name]
            angle.setRange(round(lo,4),round(hi,4))
            angle.setValue(degrees(self.model.reference[self.model.engine._joints[name].q]))
            direction = W.QComboBox()
            direction.addItem("请选择",None)
            direction.addItem("正向 +1",1)
            direction.addItem("反向 −1",-1)
            grab = W.QPushButton("取此帧原码")
            grab.clicked.connect(lambda checked=False, axis=name:self.capture_raw(axis))
            enabled.toggled.connect(self.clear_mapping)
            raw.valueChanged.connect(self.clear_mapping)
            angle.valueChanged.connect(self.clear_mapping)
            direction.currentIndexChanged.connect(self.clear_mapping)
            self.fields[name] = enabled,raw,angle,direction
            for c,w in enumerate((enabled,raw,angle,direction,grab)):
                grid.addWidget(w,i,c)
        actions = W.QHBoxLayout()
        layout.addLayout(actions)
        for title,fn in (("应用本次标定",self.apply),("复核已知角度…",self.verify_pose),
                         ("保存工程标定",self.save),("读取工程标定",self.restore)):
            button = W.QPushButton(title)
            button.clicked.connect(lambda checked=False,f=fn:self.safe(f))
            actions.addWidget(button)
        self.status = W.QLabel()
        self.status.setTextFormat(C.Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def safe(self, fn):
        try:
            fn()
        except (ValueError,OSError,KeyError,TypeError) as exc:
            self.status.setText(str(exc))

    def clear_mapping(self,*_):
        if self.axes:
            self.axes = {}
            self.status.setText("标定字段有改动，请重新应用")
            self.draw()

    def choose(self):
        path,_ = W.QFileDialog.getOpenFileName(self,"读取串口会话",
                   str(self.project.root/"firmware/logs"),"串口会话 (*.jsonl)")
        if path:
            self.load(path)

    def example(self):
        self.load(EXAMPLE/"r2-loopback.jsonl",demo=True)

    def load(self,path,demo=False):
        if self.reader:
            self.status.setText("正在读取上一份日志")
            return
        self.pause()
        self.reader = reader = CaptureReader(path,self)
        self.status.setText("正在读取 RX 记录…")
        def done():
            self.reader = None
            reader.deleteLater()
            if self.closing:
                return
            if reader.error or not reader.sections:
                self.status.setText(reader.error or "没有有效段")
                return
            self.sections = reader.sections
            self.path = reader.path
            self.segment.blockSignals(True)
            self.segment.clear()
            for i,s in enumerate(self.sections):
                self.segment.addItem(f"段 {i+1} · {s.times[0]:.3f}–{s.times[-1]:.3f} s")
            self.segment.blockSignals(False)
            self.set_segment(0)
            if demo:
                self.assembly.setText(EXAMPLE_ASSEMBLY)
                if set(self.model.engine._joints) == set(AXES):
                    self.safe(self.bare_example)
                else:
                    self.safe(lambda:self.read_from(EXAMPLE/"r2-loopback-calibration.json"))
        reader.finished.connect(done)
        reader.start()

    def set_segment(self,index):
        if not 0 <= index < len(self.sections):
            return
        self.pause()
        self.section = s = self.sections[index]
        self.axes = {}
        self.assembly.clear()
        for enabled,raw,angle,direction in self.fields.values():
            enabled.setChecked(False)
            raw.setValue(0)
            direction.setCurrentIndex(0)
        span_ms = round((s.times[-1]-s.times[0])*1000)
        self.slider_quantum = max(1,ceil(span_ms/(2**31-2)))
        self.slider.setRange(0,ceil(span_ms/self.slider_quantum))
        self.slider.setValue(0)
        tag = {"software_loopback":"软件回环","serial_device":"串口设备"}.get(s.source,"来源待核对")
        self.source.setText(f"{self.path.name}  ·  {tag} {s.port}  ·  {len(s.times)} 条 RX 观测  ·  {s.reason}")
        self.status.setText("选定装配标识和标定；未测轴沿用参考快照")
        self.draw()

    def stamp(self):
        return min(self.section.times[-1],self.section.times[0]+self.slider.value()*self.slider_quantum/1000)

    def capture_raw(self,name):
        if not self.section:
            return
        self.pause()
        row,_ = self.section.at(self.stamp())
        raw,reason = raw_reading(row,name)
        if raw is None:
            self.status.setText(reason)
        else:
            self.fields[name][1].setValue(raw)

    def draft(self):
        if self.section is None:
            raise ValueError("请先选择串口记录")
        axes = {n:AxisCalibration(raw.value(),angle.value(),direction.currentData())
                for n,(use,raw,angle,direction) in self.fields.items() if use.isChecked()}
        profile_data(self.model,self.section,self.assembly.text(),axes)
        return axes

    def apply(self):
        self.axes = self.draft()
        self.status.setText("已应用本次标定 · "+"、".join(self.axes))
        self.draw()

    def verify_pose(self):
        if not self.section or not self.axes:
            raise ValueError("请在有已标定轴的有效观测帧上复核")
        self.pause()
        _,obs,_ = self.model.resolve(self.section,self.stamp(),self.axes)
        dialog = W.QDialog(self)
        dialog.setWindowTitle("复核独立量得的关节角")
        form = W.QFormLayout(dialog)
        form.addRow(W.QLabel("输入此姿态独立量得的模型角，结果为编码器解算值减去量得值。"))
        fields = {}
        for n,p in obs.items():
            if p["angle"] is not None:
                field = W.QLineEdit()
                field.setPlaceholderText("独立量得角度 °")
                form.addRow(n,field)
                fields[n] = field
        if not fields:
            raise ValueError("此帧没有有效的已标定角度")
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Ok|W.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() == W.QDialog.DialogCode.Accepted:
            differences = []
            for n,field in fields.items():
                if field.text().strip():
                    observed = float(field.text().strip())
                    lo,hi = self.model.limits[n]
                    if not lo-1e-8 <= observed <= hi+1e-8:
                        raise ValueError(f"{n} 独立量得值需在模型角范围内")
                    differences.append(f"{n} {obs[n]['angle']-observed:+.3f}°")
            if not differences:
                raise ValueError("请至少填写一轴的独立角度")
            self.status.setText(f"{self.stamp():.3f} s 独立复核误差 · "+"，".join(differences))

    def profile(self):
        if self.section is None or not self.assembly.text().strip():
            raise ValueError("请先选择会话并填写装配标识")
        return profile_path(self.project.root,self.model,self.section,self.assembly.text())

    def save(self):
        axes = self.draft()
        path = self.profile()
        save_profile(path,self.model,self.section,self.assembly.text(),axes)
        self.axes, self.last_calibration = axes,path
        self.status.setText("已保存 · "+str(path))
        self.draw()

    def restore(self):
        self.read_from(self.profile())

    def read_from(self,path):
        axes = load_profile(path,self.model,self.section,self.assembly.text())
        self._set_values(axes)
        self.status.setText("已载入 · "+str(path))

    def bare_example(self):
        # Only for this built-in fixture. Never bypass a user profile's model fingerprint.
        from .encoder_live import DEMO_AXES
        if self.section.source != "software_loopback" or self.section.port != "loop://":
            raise ValueError("软件夹具的来源不匹配")
        profile_data(self.model,self.section,self.assembly.text(),DEMO_AXES)
        self._set_values(dict(DEMO_AXES))
        self.status.setText("V2 软件回环夹具 · 原码 16380、8000 对应模型角 30°、95°")

    def _set_values(self,axes):
        self.axes = {}
        for n,(enabled,raw,angle,direction) in self.fields.items():
            enabled.setChecked(n in axes)
            if n in axes:
                cfg = axes[n]
                raw.setValue(cfg.raw)
                angle.setValue(cfg.joint_deg)
                direction.setCurrentIndex(direction.findData(cfg.direction))
        self.axes = axes
        self.draw()

    def pause(self):
        self.timer.stop()
        self.play.setText("播放")

    def toggle(self):
        if self.timer.isActive():
            self.pause()
        elif self.section:
            if self.slider.value() == self.slider.maximum():
                self.slider.setValue(0)
            self.start_ms = self.slider.value()
            self.elapsed.start()
            self.play.setText("暂停")
            self.timer.start()

    def _tick(self):
        t = self.start_ms+self.elapsed.elapsed()//self.slider_quantum
        self.slider.setValue(min(t,self.slider.maximum()))
        if t >= self.slider.maximum():
            self.pause()

    def _pixmap(self,q,w,h):
        rgb = self.model.render(q,w,h)
        image = G.QImage(rgb.data,w,h,rgb.strides[0],G.QImage.Format.Format_RGB888)
        return G.QPixmap.fromImage(image.copy())

    def draw(self,*_):
        if self.section is None:
            return
        t = self.stamp()
        q,obs,status = self.model.resolve(self.section,t,self.axes)
        self.last_state = q,obs,status
        self.clock.setText(f"{t:.3f} s · {status}")
        lines = []
        for n,p in obs.items():
            reading = f"{p['angle']:.3f}° · 差 {p['delta']:+.3f}°" if p['angle'] is not None else p['reason']+" · 用参考"
            lines.append(f"{n}  原码 {p['raw'] if p['raw'] is not None else '—'}   {reading}    参考 {p['reference']:.3f}°")
        self.readout.setText("\n".join(lines)+"\n其他关节及场景物体沿用右侧参考快照。")
        w = min(700,max(100,self.views[0].width()))
        h = min(480,max(80,self.views[0].height()))
        if self._reference_image is None or self._reference_image.size() != C.QSize(w,h):
            self._reference_image = self._pixmap(self.model.reference,w,h)
        for view,pix in zip(self.views,(self._pixmap(q,w,h),self._reference_image)):
            view.setPixmap(pix.scaled(view.size(),C.Qt.AspectRatioMode.KeepAspectRatio,
                                      C.Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if getattr(self,"section",None):
            C.QTimer.singleShot(0,self.draw)

    def closeEvent(self,event):
        self.pause()
        self.closing = True
        if self.reader:
            self.reader.cancelled.set()
            if not self.reader.wait(1500):
                self.status.setText("正在停止日志读取")
                self.closing = False
                event.ignore()
                return
        self.section = None
        self.model.close()
        event.accept()
