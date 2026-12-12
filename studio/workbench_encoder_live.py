"""Read-only encoder monitor for the V2 bare arm and Arm500 R2."""
from datetime import datetime
from math import ceil, degrees
from pathlib import Path

from PySide6 import QtCore as C, QtWidgets as W

from .encoder_live import Comparison, DEMO_AXES, DEMO_ID, DemoReceiver, Observation
from .encoder_live_widgets import CalibrationDialog, CaptureSections, PlanView, PortChoice
from .encoder_pose import AXES, AxisCalibration, profile_data
from .encoder_pose_ui import CaptureReader
from .encoder_recording import RxLog
from .firmware_serial import Reader


_STATUS = {"waiting":"等待 RX", "fresh":"帧有效", "stale":"断流", "partial":"单轴无效",
           "invalid":"两轴无效", "disconnected":"已断开"}


def _label(text=""):
    label = W.QLabel(text)
    label.setTextFormat(C.Qt.TextFormat.PlainText)
    return label


class EncoderLiveWindow(W.QMainWindow):
    def __init__(self, host):
        super().__init__(host)
        self.setWindowTitle("编码器实时对照  ·  只读")
        self.setStyleSheet("""
            QPushButton { background: white; color:#161616; border:1px solid #a8a8a8; padding:5px 10px }
            QPushButton:hover { background:#e5e5e5 }
            QPushButton:focus { border:1px solid #0f62fe }
            QPushButton:pressed { background:#d0e2ff }
            QPushButton:disabled { color:#8d8d8d; background:#f4f4f4; border-color:#e0e0e0 }
            """)
        self.resize(790,535)
        self.host = host
        self.comparison = self.session = self.source = self.reader = self.loader = None
        self.loop = self.sample = self.observation = None
        self.recording = self.last_record = None
        self.recorded_view = None
        self.source_text = self.assembly = ""
        self.axes = {}
        self.sections = []
        self.capture_jobs = set()
        self.close_after_read = False
        self.shared = False
        self.elapsed = C.QElapsedTimer()
        self.timer = C.QTimer(self)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self.refresh)
        self.pulse = C.QTimer(self)
        self.pulse.setInterval(50)
        self.pulse.setTimerType(C.Qt.TimerType.PreciseTimer)
        self.pulse.timeout.connect(self._send_demo)
        self._build()
        self._bind()
        self.timer.start()

    def _build(self):
        box = W.QWidget()
        self.setCentralWidget(box)
        layout = W.QVBoxLayout(box)
        bar = W.QHBoxLayout()
        layout.addLayout(bar)
        def button(key,title,fn):
            b = W.QPushButton(title)
            b.setObjectName(key)
            b.clicked.connect(fn)
            bar.addWidget(b)
            return b
        self.demo_btn = button("encoderLoop","软件回环",self.demo)
        self.demo_btn.setStyleSheet("QPushButton:enabled{color:white;background:#0f62fe;border:1px solid #0f62fe;} "
                                    "QPushButton:hover{background:#0043ce;}")
        self.gap = button("encoderGap","模拟断流",self.toggle_gap)
        self.port = button("encoderPort","串口接收…",self.choose_port)
        self.history = button("encoderHistory","历史 RX…",self.choose_history)
        self.history.setToolTip("重读板帧，用所选标定与当前仿真反馈对照。")
        bar.addStretch()
        self.calibrate_btn = button("encoderCalibrate","角度标定…",self.calibrate)
        self.clear_btn = button("encoderDisconnect","断开",self.disconnect_input)
        self.source_label = _label()
        self.source_label.setWordWrap(True)
        sources = W.QHBoxLayout()
        layout.addLayout(sources)
        sources.addWidget(self.source_label,1)
        self.observation_btn = W.QPushButton("记录当时…")
        self.observation_btn.setObjectName("encoderObservationHistory")
        self.observation_btn.setToolTip("查看录制文件里当时的模拟角、观测角和角差，按主机观察时刻选点。")
        self.observation_btn.clicked.connect(self.show_observations)
        sources.addWidget(self.observation_btn)
        self.legend = W.QHBoxLayout()
        layout.addLayout(self.legend)
        blue = _label("━━  编码器观测")
        blue.setStyleSheet("color:#0f62fe;font-weight:bold")
        self.legend.addWidget(blue)
        self.legend.addWidget(_label(" ┄┄  仿真反馈"))
        self.legend.addStretch()
        self.status = _label()
        self.legend.addWidget(self.status)
        self.view = PlanView()
        layout.addWidget(self.view,1)
        self.transport = W.QWidget()
        row = W.QHBoxLayout(self.transport)
        row.setContentsMargins(0,0,0,0)
        self.segments = W.QComboBox()
        self.section_list = CaptureSections(self.segments)
        self.segments.setModel(self.section_list)
        self.segments.currentIndexChanged.connect(self.segment)
        self.slider = W.QSlider(C.Qt.Orientation.Horizontal)
        self.slider.sliderPressed.connect(self._pause)
        self.slider.valueChanged.connect(self._display)
        self.play = W.QPushButton("播放")
        self.play.clicked.connect(self._play)
        self.cursor = _label()
        for w in (self.segments,self.play,self.slider,self.cursor):
            row.addWidget(w)
        layout.addWidget(self.transport)
        self.transport.hide()
        self.clock = _label()
        self.clock.setWordWrap(True)
        self.clock.setToolTip("帧龄从主机接齐这一行起算。板与主机没有公共时钟，无法推算单向串口传输延时。")
        layout.addWidget(self.clock)
        self.rx_row = W.QWidget()
        rx = W.QHBoxLayout(self.rx_row)
        rx.setContentsMargins(0,0,0,0)
        self.quality = _label()
        self.quality.setWordWrap(True)
        rx.addWidget(self.quality,1)
        self.record = W.QPushButton("录制 RX…")
        self.record.setObjectName("encoderRecord")
        self.record.setToolTip("保存收到的字节与界面观察。结束后点「记录当时」看原录角差。")
        self.record.clicked.connect(self.toggle_record)
        rx.addWidget(self.record)
        layout.addWidget(self.rx_row)
        grid = W.QGridLayout()
        grid.setHorizontalSpacing(18)
        layout.addLayout(grid)
        self.cells = {}
        for i,title in enumerate(("轴","原码","编码器 °","仿真 °","观测 − 仿真 °","有效性")):
            field = _label(title)
            field.setStyleSheet("color:#525252")
            grid.addWidget(field,0,i)
        for i,n in enumerate(AXES,1):
            self.cells[n] = [_label(n)] + [_label("—") for _ in range(5)]
            for j,field in enumerate(self.cells[n]):
                if j==5:
                    field.setWordWrap(True)
                elif j>0:
                    field.setMinimumWidth(field.fontMetrics().horizontalAdvance("−128.888"))
                grid.addWidget(field,i,j)
        for j in range(1,6):
            grid.setColumnStretch(j,2 if j==5 else 1)
        self.notice = _label()
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet("color:#525252")
        layout.addWidget(self.notice)

    def _bind(self):
        self.session = self.host.session
        self.bound_engine = self.session.engine
        self.overlay_status = ("","等待选择数据源")
        self.source_label.setText("尚未选择数据源")
        self.view.bounds = None
        self.view.display(None)
        try:
            self.comparison = Comparison(self.session.engine)
            self.notice.setText("无设备可点「软件回环」试用。角差采用当前仿真反馈，未校正单向传输延时。")
        except ValueError as exc:
            self.comparison = None
            self.notice.setText(str(exc))
        for b in (self.demo_btn,self.port,self.history):
            b.setEnabled(self.comparison is not None)
        self._display()

    def _reset(self):
        """Stop only resources created by this window. The Arduino monitor owns borrowed feeds."""
        self._pause()
        self._finish_record()
        if self.reader:
            self.reader.stop_event.set()
            self.reader.feed.close()
            if not self.reader.wait(1500):
                self.notice.setText("正在关闭串口，请稍后重试。")
                return False
            self.reader.deleteLater()
            self.reader = None
        if self.loader:
            self.loader.cancelled.set()
            self.loader = None
        self.pulse.stop()
        if self.loop:
            self.loop.close()
            self.loop = None
        self.sections = []
        self.section_list.replace(self.sections)
        self.transport.hide()
        self.gap.setText("模拟断流")
        self.source = self.sample = self.observation = None
        self.overlay_status = ("","等待选择数据源")
        self.source_text = self.assembly = ""
        self.axes = {}
        self.shared = False
        return True

    def disconnect_input(self):
        if self._reset():
            self.notice.setText("已停止本窗口的对照。复用的串口连接由串口监视器管理。")
            self._display()

    def toggle_record(self):
        if self.recording:
            self._finish_record()
            return
        feed = self.source
        if self.sections or not feed or not feed.connected:
            return
        name = datetime.now().strftime("encoder-rx-%Y%m%d-%H%M%S.jsonl")
        path,_ = W.QFileDialog.getSaveFileName(self,"录制收到的全部 RX 字节和界面观察（只新建）",
                str(self.session.project.root/name),"串口记录 (*.jsonl)",
                options=W.QFileDialog.Option.DontConfirmOverwrite)
        if not path:
            return
        if feed is not self.source or self.session is not self.host.session or not feed.connected:
            self.notice.setText("连接已变更，未开始录制。")
            return
        dest = Path(path)
        if dest.suffix.lower()!=".jsonl":
            dest = dest.with_name(dest.name+".jsonl")
        try:
            baud = 115200 if self.loop else getattr(feed,"baud",None)
            self.recording = RxLog(dest,feed,self.comparison.calibration.sha256,baud)
        except FileExistsError:
            self.notice.setText("目标已存在，未覆盖。请另选文件名。")
            return
        except (OSError,ValueError) as exc:
            self.notice.setText("未能录制 · "+str(exc))
            return
        self.record.setText("结束录制")
        self.notice.setText("录制中 · 收到的全部 RX 和界面观察将写入 "+dest.name)
        self.notice.setToolTip(str(dest))

    def _finish_record(self,error=None):
        log,self.recording = self.recording,None
        if not log:
            return
        self.record.setText("录制 RX…")
        self.record.setEnabled(False)
        try:
            log.close()
        except (OSError,ValueError) as exc:
            error = error or exc
        if error:
            self.notice.setText(f"录制中断 · {error}。文件可能不完整。")
        else:
            self.last_record = log.path
            self.notice.setText(f"已录制 {log.received} 字节 · {log.path.name}。点「记录当时」回查角差，或用「历史 RX」重读原码。")

    def _record_tick(self):
        if not self.recording:
            return
        try:
            self.recording.drain()
            if self.recording.overflow or not self.recording.feed.connected:
                self._finish_record()
        except (OSError,ValueError) as exc:
            self._finish_record(exc)

    def _send_demo(self):
        if not self.loop:
            return
        try:
            self.loop.sample()
        except (OSError,ValueError) as exc:
            self.disconnect_input()
            self.notice.setText("软件回环失败 · "+str(exc))

    def demo(self):
        if not self.comparison or not self._reset():
            return
        try:
            self.loop = DemoReceiver()
            self.source = self.loop.feed
            self.source_text = "软件回环  ·  loop://"
            profile_data(self.comparison.calibration,self.source,DEMO_ID,DEMO_AXES)
        except (OSError,ValueError) as exc:
            self.disconnect_input()
            self.notice.setText("无法使用软件夹具 · "+str(exc))
            return
        self.assembly,self.axes = DEMO_ID,dict(DEMO_AXES)
        self.notice.setText("本机生成两轴信号，不连接实物。点「模拟断流」待 150 ms，观察蓝色观测臂消失。")
        self.pulse.start()
        self._send_demo()
        self._display()

    def toggle_gap(self):
        if self.loop is None:
            return
        if self.pulse.isActive():
            self.pulse.stop()
            self.gap.setText("恢复发帧")
        else:
            self.pulse.start()
            self._send_demo()
            self.gap.setText("模拟断流")
        self._display()

    def choose_port(self):
        studio = self.host.workbenches.get("arduino")
        reader = getattr(getattr(studio,"monitor",None),"reader",None)
        existing = reader.feed if reader and reader.feed.connected else None
        dlg = PortChoice(existing,self)
        if dlg.exec() == W.QDialog.DialogCode.Accepted and self.session is self.host.session:
            if dlg.port.currentData():
                self.listen(dlg.port.currentData(),int(dlg.baud.currentText()))
            else:
                self.follow(existing)

    def listen(self,port,baud):
        if "://" in port:
            self.notice.setText("请从设备列表中选择串口。软件回环请使用专用按钮。")
            return
        if not self._reset():
            return
        self.reader = Reader(port,baud,self,receive_only=True)
        self.source = self.reader.feed
        self.source_text = f"只读串口  ·  {port}  ·  {baud} baud"
        self.notice.setText("接收 MT6701 输出轴原码。请先核对装配和方向，再应用标定。")
        self.reader.start()
        self._display()

    def follow(self,feed):
        if not feed or not feed.connected:
            self.notice.setText("串口监视器的连接已结束，请重新选择。")
            return
        if not self._reset():
            return
        self.source = feed
        self.shared = True
        self.revision = -1
        self.source_text = ("软件回环" if feed.source=="software_loopback" else "串口")+f"  ·  复用监视器 {feed.port}"
        self.notice.setText("只读复用同一条 RX 流。本窗口单独标定不会改动 F5 或串口监视器。")
        self._display()

    def _shared_axes(self,snapshot):
        if self.revision == snapshot["revision"]:
            return
        self.revision = snapshot["revision"]
        self.assembly,self.axes = "",{}
        info = snapshot["calibration_info"]
        model = self.comparison.calibration
        if not info or model.sha256 != info["model_sha256"]:
            return
        axes = {n:AxisCalibration(cfg["raw_ref"],cfg["joint_ref_deg"],cfg["direction"])
                for n,cfg in info["axes"].items()}
        try:
            profile_data(model,self.source,info["assembly"] or "",axes)
        except ValueError:
            return
        self.assembly,self.axes = info["assembly"],axes

    def choose_history(self):
        path,_ = W.QFileDialog.getOpenFileName(self,"历史串口 RX",str(self.last_record or self.session.project.root),"串口记录 (*.jsonl)")
        if path:
            self.load(Path(path))

    def show_observations(self):
        from .encoder_history_ui import ObservationHistory
        if self.recorded_view is None:
            self.recorded_view = ObservationHistory(self.session.project.root, self)
        view = self.recorded_view
        view.directory = self.session.project.root
        view.show()
        view.raise_()
        candidate = self.path if self.sections else self.last_record
        if candidate and view.path != candidate and view.job is None:
            view.load(candidate)

    def load(self,path):
        if not self._reset():
            return
        self.loader = task = CaptureReader(path,self)
        self.capture_jobs.add(task)
        def done():
            self.capture_jobs.discard(task)
            task.deleteLater()
            if self.close_after_read and not self.capture_jobs:
                self.close()
                return
            if self.loader is not task:
                return
            self.loader = None
            if task.error or not task.sections:
                self.notice.setText(task.error or "记录没有完整的 RX 采样")
                self._display()
                return
            self.path,self.sections = task.path,task.sections
            with C.QSignalBlocker(self.segments):
                self.section_list.replace(self.sections)
                self.segments.setCurrentIndex(0)
            self.transport.show()
            self.segment(0)
        task.finished.connect(done)
        task.start()
        self.notice.setText("读取串口记录中，可点「断开」取消。")
        self._display()

    def segment(self,index):
        if not 0 <= index < len(self.sections):
            return
        self._pause()
        self.source = s = self.sections[index]
        self.axes,self.assembly = {},""
        tag = {"serial_device":"串口","software_loopback":"软件回环"}.get(s.source,"来源未知")
        self.source_text = f"历史 {tag}  ·  {s.port}  ·  {self.path.name}"
        self.notice.setText("按板时钟回看，与当前仿真对照。切段后重新核对标定。若由「软件回环」生成，可在「角度标定」选「演示标定」。"
                            if s.source=="software_loopback" else
                            "按原板时钟播放，与当前仿真对照。切段后需重新核对装配、载入标定。")
        span = round((s.times[-1]-s.times[0])*1000)
        self.quantum = max(1,ceil(span/(2**31-2)))
        with C.QSignalBlocker(self.slider):
            self.slider.setRange(0,ceil(span/self.quantum))
            self.slider.setValue(0)
        self.play.setEnabled(span>0)
        self._display()

    def _pause(self):
        self.elapsed.invalidate()
        self.play.setText("播放")

    def _play(self):
        if self.elapsed.isValid():
            self._pause()
        elif self.sections:
            if self.slider.value()==self.slider.maximum():
                self.slider.setValue(0)
            self.start = self.slider.value()
            self.elapsed.start()
            self.play.setText("暂停")

    def calibrate(self):
        if self.source is None or self.host.session is not self.session:
            return
        self._pause()
        self._display()
        dlg = CalibrationDialog(self,self.observation)
        if (dlg.exec()==W.QDialog.DialogCode.Accepted and dlg.source is self.source
                and self.host.session is self.session and (self.sections or self.source.connected)):
            self.shared = False
            self.axes,self.assembly = dlg.axes,dlg.identifier.text().strip()
            self.notice.setText("标定已应用于本窗口。请另取已知姿态复核正负方向和角度。")
            self._display()

    def _read(self):
        if self.sections:
            t = min(self.source.times[-1],self.source.times[0]+self.slider.value()*self.quantum/1000)
            return Observation.replay(self.source,self.segments.currentIndex()+1,t)
        snapshot = self.source.snapshot()
        if self.shared:
            self._shared_axes(snapshot)
        return Observation.from_snapshot(snapshot)

    def overlay(self):
        """Only publish a complete pose while the same session and source remain valid."""
        self.overlay_status = ("","等待选择数据源")
        if (not self.isVisible() or not self.source or self.session is not self.host.session
                or self.bound_engine is not self.host.session.engine or not self.comparison):
            return None
        reading = self._read()
        angles,reasons = reading.angles(self.axes,self.comparison.calibration.limits)
        software = self.source.source=="software_loopback"
        label = {"software_loopback":"软件回环","serial_device":"只读串口"}.get(self.source.source,"来源未知")
        if self.sections:
            label = "历史 RX · "+label
        why = "" if reading.status=="fresh" else _STATUS.get(reading.status,"等待有效帧")
        if not why and reasons:
            why = "未标定" if not self.axes else "、".join(f"{n} {value}" for n,value in reasons.items())
        self.overlay_status = (label,why)
        if why or len(angles)!=len(AXES):
            return None
        tag = "软件回环" if software else "串口 "+self.source.port
        return angles, ("历史 "+tag if self.sections else tag)

    def refresh(self):
        self._record_tick()
        if self.host.session is not self.session or self.bound_engine is not self.host.session.engine:
            if not self._reset():
                return
            self._bind()
            if self.comparison:
                self.notice.setText("仿真模型已重建，请重新选择来源并核对装配。")
        if self.elapsed.isValid():
            end = self.slider.maximum()
            tick = self.start+self.elapsed.elapsed()//self.quantum
            with C.QSignalBlocker(self.slider):
                self.slider.setValue(min(tick,end))
            if tick>=end:
                self._pause()
        if self.isVisible() and not self.isMinimized() and not self.host.isMinimized():
            self._display()

    def _display(self,*_):
        if self.session is not self.host.session:
            return
        self.gap.setEnabled(self.loop is not None)
        self.clear_btn.setEnabled(bool(self.source or self.loader))
        self.calibrate_btn.setEnabled(bool(self.source and (self.sections or self.source.connected)))
        self.rx_row.setVisible(bool(self.source and not self.sections))
        self.port.setText("重选串口…" if self.reader and not self.reader.isRunning() else "串口接收…")
        if not self.comparison:
            self.status.clear()
            self.clock.clear()
            for fields in self.cells.values():
                for cell in fields[1:]:
                    cell.setText("—")
            return
        if self.source:
            reading = self._read()
        else:
            reading = Observation("idle",None,0,None,{n:(None,"等待数据") for n in AXES})
        self.source_label.setText(self.source_text + (f"   /   标定  {self.assembly}" if self.axes else "   /   未标定")
                                  if self.source else "尚未选择数据源")
        self.observation = reading
        sample = self.sample = self.comparison.sample(reading,self.axes)
        if self.source and not self.sections:
            self._show_rx(reading,sample)
        self.view.display(sample)
        state = _STATUS.get(reading.status,"等待输入")
        if self.reader and not self.source.connected and self.reader.isRunning() and reading.detail=="等待串口连接":
            state = "连接中"
        self.status.setText(state)
        self.status.setToolTip(reading.detail)
        text = f"仿真 {sample['sim_s']:.3f} s"
        if reading.board_ms is not None:
            label = "段内帧龄" if self.sections else "主机帧龄"
            text += f"     板时刻 {reading.board_ms} ms   ·   第 {reading.segment} 段     {label} {reading.age_s*1000:.0f} ms"
        if self.sections:
            self.cursor.setText(f"{min(self.source.times[-1],self.source.times[0]+self.slider.value()*self.quantum/1000):.3f} s")
        if reading.status=="disconnected" and state!="连接中":
            text += "   "+reading.detail+"，请重新选择连接。"
        self.clock.setText(text)
        for n in AXES:
            raw = reading.readings[n][0]
            q = sample["angles"].get(n)
            reason = sample["reasons"].get(n) or "有效"
            if reading.status in ("stale","disconnected","waiting"):
                reason = state
            values = ("—" if raw is None else str(raw),
                      "—" if q is None else f"{degrees(q):.3f}",f"{degrees(sample['simulated'][n]):.3f}",
                      "—" if q is None else f"{sample['delta_deg'][n]:+.3f}",reason)
            for cell,v in zip(self.cells[n][1:],values):
                cell.setText(v)
            self.cells[n][-1].setToolTip(sample["reasons"].get(n,""))

    def _show_rx(self,reading,sample):
        self.record.setEnabled(self.source.connected or bool(self.recording))
        count,frames,bad,repeats = self.source.quality()
        text = f"RX {count} 字节   ·   新帧 {frames}   ·   跳过 {bad} 行   ·   同时刻 {repeats}"
        if reading.status in ("waiting","stale"):
            if bad:
                text += "  请核对端口、波特率和报文格式。"
            elif not count:
                text += "  尚未收到字节。"
            elif not frames:
                text += "  等待换行 LF。"
            elif repeats:
                text += "  同一板时刻不会刷新帧龄。"
        if self.recording:
            text = "录制中   ·   "+text
            try:
                self.recording.observe(reading,sample)
            except (OSError,ValueError) as exc:
                self._finish_record(exc)
        self.quality.setText(text)

    def closeEvent(self,event):
        if self.recorded_view and not self.recorded_view.close():
            event.ignore()
            return
        if not self._reset():
            event.ignore()
            return
        self.timer.stop()
        if self.capture_jobs:
            self.close_after_read = True
            self.notice.setText("正在取消读取，结束后关闭窗口。")
            event.ignore()
            return
        self.close_after_read = False
        event.accept()
