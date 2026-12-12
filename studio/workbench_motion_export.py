"""三维回放窗口的动画导出。编码和 OpenGL 渲染由专用子进程持有。"""
from multiprocessing import get_context
from os import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6 import QtCore as C, QtWidgets as W

from .motion_export import Animation, ExportView, export_worker, render_animation
from .experiment_movie import channel_title, ExperimentLayout


class VideoExportDialog(W.QDialog):
    renderer = staticmethod(render_animation)
    default_name = "motion.mp4"

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.setMinimumWidth(430)
        self.proc = self.pipe = self.temp = self.cancel = None
        self.deadline = None
        self.close_after = False
        self.published = None

    def build_controls(self,layout):
        self.progress = W.QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)
        self.message = W.QLabel("输出采用所选镜头与当前轨迹、姿态插值设置。")
        self.message.setWordWrap(True)
        self.message.setTextFormat(C.Qt.TextFormat.PlainText)
        layout.addWidget(self.message)
        actions = W.QHBoxLayout()
        actions.addStretch()
        self.export = W.QPushButton("选择文件并导出…")
        self.export.setObjectName("motionExportStart")
        self.export.clicked.connect(self.choose)
        self.dismiss = W.QPushButton("关闭")
        self.dismiss.clicked.connect(self.reject)
        actions.addWidget(self.export)
        actions.addWidget(self.dismiss)
        layout.addLayout(actions)
        self.timer = C.QTimer(self,interval=45)
        self.timer.timeout.connect(self.poll)

    def job_source(self):
        return str(self.window.path)

    def choose(self):
        path, chosen = W.QFileDialog.getSaveFileName(self,self.windowTitle(),str(self.window.project.root/"runs"/self.default_name),
                                                  "MPEG-4 视频 (*.mp4);;MJPEG 视频 (*.avi)")
        if path:
            dest = Path(path)
            if not dest.suffix:
                dest = dest.with_suffix(".avi" if "*.avi" in chosen else ".mp4")
            self.begin(dest)

    def begin(self,dest):
        if self.proc is not None:
            return
        self.published = None
        self.destination = Path(dest).resolve()
        child = None
        try:
            settings = self.options()
            total = settings.frames()
            self.destination.parent.mkdir(exist_ok=True,parents=True)
            self.temp = TemporaryDirectory(prefix=".armstudio-video-",dir=self.destination.parent)
            self.staged = Path(self.temp.name)/("frames"+self.destination.suffix.lower())
            ctx = get_context("spawn")
            self.cancel = ctx.Event()
            self.pipe, child = ctx.Pipe(duplex=False)
            self.proc = ctx.Process(target=export_worker, daemon=True,
                                    args=(self.job_source(),self.staged,settings,self.cancel,child,self.renderer))
            self.proc.start()
        except Exception as exc:
            self.finish("无法开始导出 · "+str(exc))
            return
        finally:
            if child is not None:
                child.close()
        self.form.setEnabled(False)
        self.export.setEnabled(False)
        self.progress.setRange(0,total)
        self.progress.setValue(0)
        self.progress.show()
        self.dismiss.setText("取消导出")
        self.message.setText(f"正在读取归档模型，将输出 {total} 帧…")
        self.timer.start()

    def poll(self):
        try:
            while self.pipe.poll():
                kind,*fields = self.pipe.recv()
                if kind == "progress":
                    self.progress.setValue(fields[0])
                    self.message.setText(f"渲染中 · {fields[0]} / {fields[1]} 帧")
                elif kind == "done" and not self.cancel.is_set():
                    replace(self.staged,self.destination)
                    self.published = self.destination
                    self.finish(f"已导出 {fields[0]} 帧 · {self.destination}")
                    return
                else:
                    self.finish("导出失败 · "+fields[0] if kind=="error" else "已取消导出")
                    return
            if not self.proc.is_alive():
                self.finish("导出进程提前退出")
            elif self.deadline is not None and monotonic()>=self.deadline:
                self.finish("已取消导出")
        except (OSError,EOFError,ValueError) as exc:
            self.finish(f"导出未完成 · {exc}")

    def finish(self,message):
        self.timer.stop()
        if self.proc is not None and self.proc.pid is not None:
            self.proc.join(.15)
            if self.proc.is_alive():
                self.proc.terminate()
                self.proc.join(2)
            if not self.proc.is_alive():
                self.proc.close()
        self.proc = None
        if self.pipe is not None:
            self.pipe.close()
            self.pipe = None
        if self.temp is not None:
            self.temp.cleanup()
            self.temp = None
        self.deadline = None
        self.form.setEnabled(True)
        self.export.setEnabled(True)
        self.dismiss.setEnabled(True)
        self.dismiss.setText("关闭")
        self.message.setText(message)
        self.message.setToolTip(message)
        if self.close_after:
            super().reject()

    def _request_cancel(self):
        self.cancel.set()
        if self.deadline is None:
            self.deadline = monotonic()+3
        self.dismiss.setEnabled(False)
        self.message.setText("正在取消导出…")

    def reject(self):
        if self.proc is not None:
            self._request_cancel()
        else:
            super().reject()

    def closeEvent(self,event):
        if self.proc is not None:
            self.close_after = True
            self._request_cancel()
            event.ignore()
        else:
            super().closeEvent(event)


class MotionExportDialog(VideoExportDialog):
    def __init__(self, window):
        super().__init__(window)
        self.setWindowTitle("导出三维动画")
        layout = W.QVBoxLayout(self)
        self.form = W.QWidget()
        form = W.QFormLayout(self.form)
        form.setContentsMargins(0,0,0,0)
        self.layout_mode = W.QComboBox()
        self.layout_mode.addItem("纯三维")
        self.layout_mode.addItem("实验记录影片")
        form.addRow("影片版式",self.layout_mode)
        self.signal = W.QComboBox()
        for signal in window.replay.recorded_channels(window.segment):
            self.signal.addItem(channel_title(signal),signal)
        self.signal_label = W.QLabel("原始记录曲线")
        form.addRow(self.signal_label,self.signal)
        self.observations = W.QCheckBox("显示已归档的彩色、深度、测量和事件")
        has_observations = bool(window.observations and window.observations["segment"] == window.segment)
        self.observations.setEnabled(has_observations)
        self.observations.setChecked(has_observations)
        self.observations.setToolTip("使用回放中选定的录像，有深度时显示深度层" if has_observations else "本段没有归档相机观测")
        self.obs_label = W.QLabel("相机图层")
        form.addRow(self.obs_label,self.observations)
        self.layout_mode.model().item(1).setEnabled(self.signal.count()>0)
        if not self.signal.count():
            self.layout_mode.setToolTip("本段没有已记录的关节目标/反馈或法向与切向力")
        self.start_time, self.end_time = W.QDoubleSpinBox(), W.QDoubleSpinBox()
        for field,t in ((self.start_time,window.times[0]),(self.end_time,window.times[-1])):
            field.setDecimals(6)
            field.setRange(window.times[0],window.times[-1])
            field.setSingleStep(.1)
            field.setValue(t)
            field.setSuffix(" s")
        form.addRow("起始仿真时间",self.start_time)
        form.addRow("结束仿真时间",self.end_time)
        self.speed = W.QComboBox()
        for speed in (.25,.5,1.,2.,4.):
            self.speed.addItem(f"{speed:g}×",speed)
        self.speed.setCurrentIndex(self.speed.findData(window.rate.currentData()))
        form.addRow("播放速度",self.speed)
        self.fps = W.QSpinBox(minimum=1,maximum=60,value=24)
        self.fps.setSuffix(" fps")
        form.addRow("输出帧率",self.fps)
        self.size = W.QComboBox()
        ratio = window.viewport.width()/max(1,window.viewport.height())
        self.pure_sizes = []
        for side in (480,720,960):
            width = side if ratio>=1 else max(2,round(side*ratio/2)*2)
            height = side if ratio<1 else max(2,round(side/ratio/2)*2)
            self.pure_sizes.append((width,height))
        form.addRow("渲染尺寸",self.size)
        self.camera_track = W.QCheckBox("使用此段的镜头关键帧")
        self.camera_track.setObjectName("exportCameraTrack")
        track = window.shots.track
        self.camera_track.setEnabled(bool(track and track.keyframes))
        self.camera_track.setChecked(bool(self.camera_track.isEnabled() and window.shots.enabled))
        form.addRow("镜头动画",self.camera_track)
        layout.addWidget(self.form)
        self.build_controls(layout)
        self.layout_mode.currentIndexChanged.connect(self.change_layout)
        self.change_layout()

    def change_layout(self):
        report = self.layout_mode.currentIndex() == 1
        for widget in (self.signal_label, self.signal, self.obs_label, self.observations):
            widget.setVisible(report)
        self.size.clear()
        for w,h in (((960,540),(1280,720)) if report else self.pure_sizes):
            self.size.addItem(f"{w} × {h}",(w,h))
        self.size.setCurrentIndex(1)
        if report:
            self.message.setText("曲线取自当前复位段的原始记录。相机图层保留上次观测并标明采集时间。")
        else:
            self.message.setText("输出采用所选镜头与当前轨迹、姿态插值设置。")
        layer = self.window.replay.force_overlay
        if layer is not None:
            self.message.setText(f"{layer.target} 逐点世界受力 · {layer.mm_per_n:g} mm/N。"
                                 "片内同时标注播放时钟与力、姿态的共同采样时刻。" +
                                 ("曲线和相机仍使用原始记录。" if report else ""))

    def options(self):
        w = self.window
        vp = w.viewport
        view = ExportView(vp.azimuth,vp.elevation,vp.distance,tuple(vp.center),
                          w.collision.isChecked(),w.axes.isChecked(),w.trail.isChecked())
        # Preserve endpoints from the original clock, including sub-display precision.
        start = max(w.times[0],self.start_time.value())
        end = min(w.times[-1],self.end_time.value())
        if self.end_time.value()==self.end_time.maximum():
            end=w.times[-1]
        if self.start_time.value()==self.start_time.minimum():
            start=w.times[0]
        record_id = (w.observations or {}).get("recording_id","legacy")
        experiment = (ExperimentLayout(tuple(self.signal.currentData()), self.observations.isChecked(), record_id)
                      if self.layout_mode.currentIndex() == 1 else None)
        return Animation(w.segment,start,end,self.fps.value(),self.speed.currentData(),
                         *self.size.currentData(),w.interpolate.isChecked(),view,
                         w.shots.track if self.camera_track.isChecked() else None, experiment,
                         w.replay.force_overlay)


def export_dialog(window):
    if not window.times:
        return
    window.pause()
    dialog = MotionExportDialog(window)
    dialog.exec()
    dialog.deleteLater()
