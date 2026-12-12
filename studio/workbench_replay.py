"""Desktop motion replay with its own archived model and simulation-time transport."""
from bisect import bisect_left, bisect_right
from math import degrees
from pathlib import Path
from time import monotonic

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .replay_observations import ObservationPixels, camera_tracks, event_groups, latest, measurement_text
from .ui_widgets import Viewport
from .workbench_view_track import CameraTrackPanel, ShotTimeline
from .workbench_replay_forces import ReplayForcePanel


class ObservationImage(W.QWidget):
    pixelSelected = C.Signal(int, int)

    def __init__(self):
        super().__init__()
        self.image=G.QImage()
        self.setMinimumSize(70,55)
        self.setSizePolicy(W.QSizePolicy.Policy.Expanding,W.QSizePolicy.Policy.Expanding)

    def image_area(self):
        area=C.QRect(C.QPoint(),self.image.size().scaled(self.size(),C.Qt.AspectRatioMode.KeepAspectRatio))
        area.moveCenter(self.rect().center())
        return area

    def mousePressEvent(self,event):
        if event.button() == C.Qt.MouseButton.LeftButton and not self.image.isNull():
            area = self.image_area()
            point = event.position().toPoint()
            if area.contains(point):
                x = (point.x()-area.left()) * self.image.width() // area.width()
                y = (point.y()-area.top()) * self.image.height() // area.height()
                self.pixelSelected.emit(x,y)
                return
        super().mousePressEvent(event)

    def paintEvent(self,event):
        p=G.QPainter(self)
        p.fillRect(self.rect(),G.QColor("#202931"))
        if self.image.isNull():
            p.setPen(G.QColor("#d7e0e5"))
            p.drawText(self.rect(),C.Qt.AlignmentFlag.AlignCenter,"等待首次观测")
            return
        p.setRenderHint(G.QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(self.image_area(),self.image)


class ObservationFrames(C.QAbstractListModel):
    def __init__(self,parent):
        super().__init__(parent)
        self.frames = []

    def set_frames(self,frames):
        self.beginResetModel()
        self.frames = frames
        self.endResetModel()

    def rowCount(self,parent=C.QModelIndex()):
        return 0 if parent.isValid() else len(self.frames)

    def data(self,index,role):
        if index.isValid() and role == C.Qt.ItemDataRole.DisplayRole:
            frame = self.frames[index.row()]
            return f"{frame['time']:.3f} s · {frame['label']}"


class ReplayLoader(C.QThread):
    """Construct only CPU model/data here. GL is created on the window thread."""
    def __init__(self,path,parent):
        super().__init__(parent)
        self.path = Path(path)
        self.result = None
        self.error = ""
        self.superseded = False
        self.tracks = []
        self.observation_error = ""

    def run(self):
        try:
            from .motion_replay import MotionReplay
            self.result = MotionReplay(self.path,cancelled=self.isInterruptionRequested)
            try:
                self.tracks, errors = camera_tracks(self.path,self.result,self.isInterruptionRequested)
                self.observation_error = "\n".join(errors)
            except (OSError,ValueError,KeyError,TypeError) as exc:
                self.observation_error = str(exc)
        except InterruptedError:
            pass
        except Exception as exc:
            self.error = str(exc)


class MotionReplayWindow(W.QMainWindow):
    def __init__(self,project,parent=None):
        super().__init__(parent)
        self.project = project
        self.setWindowTitle("三维回放 · ArmStudio")
        self.resize(1090,680)
        self.replay = None
        self.loader = None
        self.path = None
        self.loaded_stamp = None
        self.pending_seek = None
        self.next_path = None
        self.seek_retried = False
        self.segment = self.index = 0
        self.time_s = 0.
        self.times = ()
        self.playing = False
        self.close_when_ready = False
        self.last_readout = None
        self.observations = None
        self.tracks = []
        self.pixels = None
        self.last_frame = self.last_event = None
        self._build()
        self.timer = C.QTimer(self,interval=32)
        self.timer.setTimerType(C.Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.refresh()

    def _button(self,text,name,callback):
        button=W.QPushButton(text)
        button.setObjectName(name)
        button.clicked.connect(callback)
        return button

    def _build(self):
        body=W.QWidget()
        self.setCentralWidget(body)
        layout=W.QVBoxLayout(body)
        sources=W.QHBoxLayout()
        sources.addWidget(W.QLabel("运行记录"))
        self.logs=W.QComboBox()
        self.logs.setObjectName("replayLogs")
        self.logs.setMinimumContentsLength(10)
        self.logs.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.logs.activated.connect(lambda _:self.load(self.logs.currentData()))
        sources.addWidget(self.logs,1)
        self.refresh_btn=self._button("刷新","replayRefresh",self.refresh)
        self.browse=self._button("打开记录…","replayBrowse",self.choose)
        self.example=self._button("R2 夹运样例","replayExample",lambda:self.load(
            Path(__file__).resolve().parents[1]/"assets/motion/r2-grip/transfer.jsonl"))
        self.vision_example=self._button("视觉夹运样例","replayVisionExample",lambda:self.load(
            Path(__file__).resolve().parents[1]/"assets/motion/r2-grip/vision-transfer.jsonl"))
        sources.addWidget(self.refresh_btn)
        sources.addWidget(self.browse)
        sources.addWidget(self.example)
        sources.addWidget(self.vision_example)
        layout.addLayout(sources)

        self.source_info=W.QLabel()
        self.source_info.setObjectName("replaySource")
        self.source_info.setWordWrap(True)
        self.source_info.setTextFormat(C.Qt.TextFormat.PlainText)
        layout.addWidget(self.source_info)

        split=W.QSplitter(C.Qt.Orientation.Horizontal)
        viewbox=W.QWidget()
        v=W.QVBoxLayout(viewbox)
        v.setContentsMargins(0,0,0,0)
        view_tools=W.QHBoxLayout()
        view_tools.addWidget(W.QLabel("归档场景"))
        view_tools.addStretch()
        self.axes=W.QCheckBox("轴")
        self.axes.setChecked(True)
        self.collision=W.QCheckBox("碰撞")
        self.collision.setToolTip("显示当前画面姿态的碰撞几何。右栏显示记录采样中实际发生的接触。")
        self.trail=W.QCheckBox("末端轨迹")
        self.trail.setChecked(True)
        self.home_button=self._button("视角归位","replayCameraHome",self.home)
        for chk in (self.axes,self.trail,self.collision):
            chk.toggled.connect(self._view_changed)
            view_tools.addWidget(chk)
        view_tools.addWidget(self.home_button)
        v.addLayout(view_tools)
        self.viewport=Viewport()
        self.viewport.tools.bind(self.project.root)
        self.viewport.setToolTip("左拖旋转，右拖平移，滚轮缩放")
        self.viewport.setObjectName("replayViewport")
        v.addWidget(self.viewport,1)
        split.addWidget(viewbox)

        info=W.QWidget()
        info_layout=W.QVBoxLayout(info)
        info_layout.setContentsMargins(5,0,0,0)
        self.sample_stamp=W.QLabel("关节采样")
        self.sample_stamp.setObjectName("replaySampleTime")
        info_layout.addWidget(self.sample_stamp)
        self.joints=W.QTableWidget(0,3)
        self.joints.setObjectName("replayJoints")
        self.joints.setHorizontalHeaderLabels(["关节","目标","反馈"])
        self.joints.verticalHeader().hide()
        self.joints.setAlternatingRowColors(True)
        self.joints.setSelectionMode(W.QAbstractItemView.SelectionMode.NoSelection)
        self.joints.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.joints.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Stretch)
        info_layout.addWidget(self.joints,2)
        info_layout.addWidget(W.QLabel("采样接触"))
        self.contacts=W.QPlainTextEdit()
        self.contacts.setObjectName("replayContacts")
        self.contacts.setReadOnly(True)
        self.contacts.setPlaceholderText("当前采样没有接触")
        info_layout.addWidget(self.contacts,1)
        self.tip=W.QLabel()
        self.tip.setWordWrap(True)
        info_layout.addWidget(self.tip)
        self.info_tabs=W.QTabWidget()
        self.info_tabs.setTabBarAutoHide(True)
        self.info_tabs.addTab(info,"关节与接触")
        self.forces=ReplayForcePanel(self)
        self.info_tabs.addTab(self.forces,"力矢量")
        from .replay_cspace import ReplayConfiguration
        self.cspace=ReplayConfiguration(self)
        self.info_tabs.addTab(self.cspace,"构型空间")
        self.info_tabs.currentChanged.connect(self._info_changed)
        self.shots=CameraTrackPanel(self)
        self.info_tabs.addTab(self.shots,"镜头")
        self.viewport.navigated.connect(self.shots.manual)
        self.camera_tab=W.QWidget()
        camera_layout=W.QVBoxLayout(self.camera_tab)
        self.track_box=W.QComboBox()
        self.track_box.setAccessibleName("相机录像段")
        self.track_box.activated.connect(self._jump_track)
        camera_layout.addWidget(self.track_box)
        self.frame_box=W.QComboBox()
        self.frame_box.setObjectName("observationTimes")
        self.frame_box.setPlaceholderText("跳到相机观测…")
        self.frame_model=ObservationFrames(self.frame_box)
        self.frame_box.setModel(self.frame_model)
        self.frame_box.activated.connect(self.jump_observation)
        frame_row=W.QHBoxLayout()
        frame_row.addWidget(self.frame_box,1)
        self.cloud_button=self._button("点云…","replayPointCloud",self.show_cloud)
        self.cloud_button.setEnabled(False)
        frame_row.addWidget(self.cloud_button)
        camera_layout.addLayout(frame_row)
        self.camera_image=ObservationImage()
        self.camera_image.pixelSelected.connect(self._inspect_pixel)
        self.camera_image.setToolTip("点击原图可读取该像素的归档深度与世界坐标")
        camera_layout.addWidget(self.camera_image,2)
        self.frame_text=W.QLabel()
        self.frame_text.setWordWrap(True)
        self.frame_text.setTextFormat(C.Qt.TextFormat.PlainText)
        camera_layout.addWidget(self.frame_text)
        self.pixel_text=W.QLabel()
        self.pixel_text.setWordWrap(True)
        self.pixel_text.hide()
        camera_layout.addWidget(self.pixel_text)
        self.event_text=W.QPlainTextEdit()
        self.event_text.setObjectName("observationOutput")
        self.event_text.setReadOnly(True)
        self.event_text.setMinimumHeight(45)
        camera_layout.addWidget(self.event_text,1)
        split.addWidget(self.info_tabs)
        split.setChildrenCollapsible(False)
        split.setSizes([780,280])
        layout.addWidget(split,1)

        self.slider=ShotTimeline()
        self.slider.setObjectName("replayTimeline")
        self.slider.sliderPressed.connect(self.pause)
        self.slider.jump.connect(self.seek_time)
        self.slider.valueChanged.connect(self._scrub)
        layout.addWidget(self.slider)
        bar=W.QHBoxLayout()
        self.segment_box=W.QComboBox()
        self.segment_box.setObjectName("replaySegment")
        self.segment_box.currentIndexChanged.connect(self.select_segment)
        bar.addWidget(self.segment_box)
        self.start_button=self._button("起点","replayStart",lambda:self._jump(0))
        self.prev_button=self._button("上一采样","replayPrevious",lambda:self.step_sample(-1))
        self.play=self._button("播放","replayPlay",self.toggle_play)
        self.next_button=self._button("下一采样","replayNext",lambda:self.step_sample(1))
        for button in (self.start_button,self.prev_button,self.play,self.next_button):
            bar.addWidget(button)
        self.rate=W.QComboBox()
        self.rate.setObjectName("replayRate")
        for speed in (.25,.5,1.,2.,4.):
            self.rate.addItem(f"{speed:g}×",speed)
        self.rate.setCurrentIndex(2)
        self.rate.currentIndexChanged.connect(self._speed_changed)
        bar.addWidget(self.rate)
        self.interpolate=W.QCheckBox("姿态插值")
        self.interpolate.setObjectName("replayInterpolate")
        self.interpolate.setToolTip("在相邻采样之间平滑显示姿态。右侧保留上一条真实采样的读数。")
        self.interpolate.setChecked(True)
        self.interpolate.toggled.connect(self._interpolation_changed)
        bar.addWidget(self.interpolate)
        bar.addStretch()
        self.clock=W.QLabel()
        self.clock.setObjectName("replayTime")
        bar.addWidget(self.clock)
        self.export=self._button("导出动画…","replayExport",self._export)
        bar.addWidget(self.export)
        layout.addLayout(bar)
        self.message=W.QLabel()
        self.message.setObjectName("replayStatus")
        self.message.setWordWrap(True)
        self.message.setTextFormat(C.Qt.TextFormat.PlainText)
        layout.addWidget(self.message)
        self._controls()

    def _controls(self):
        ready=bool(self.times)
        self.slider.setEnabled(ready and len(self.times)>1)
        self.segment_box.setEnabled(ready and self.segment_box.count()>1)
        self.start_button.setEnabled(ready and self.time_s>self.times[0])
        self.prev_button.setEnabled(self.start_button.isEnabled())
        self.next_button.setEnabled(ready and self.time_s<self.times[-1])
        self.play.setEnabled(ready and len(self.times)>1)
        self.play.setText("暂停" if self.playing else "播放")
        self.rate.setEnabled(ready)
        self.interpolate.setEnabled(bool(ready and self.replay and self.replay.force_overlay is None))
        self.home_button.setEnabled(ready)
        self.export.setEnabled(ready)

    def _export(self):
        from .workbench_motion_export import export_dialog
        export_dialog(self)

    def _busy(self,flag):
        self.refresh_btn.setEnabled(not flag)

    def refresh(self):
        if self.loader is not None:
            return
        paths=sorted((self.project.root/"runs").glob("*.jsonl"),key=lambda p:p.stat().st_mtime_ns,reverse=True)
        self.logs.clear()
        for path in paths:
            self.logs.addItem(path.name,str(path))
        if paths:
            self.load(paths[0])
        else:
            self._clear()
            self.source_info.setText(f"当前工程 · {self.project.data.get('name',self.project.root.name)}")
            self.message.setText("尚无运行记录。在主窗口运行脚本后刷新，或打开其他工程中带模型归档的运行记录。")

    def choose(self):
        path,_=W.QFileDialog.getOpenFileName(self,"打开带模型归档的运行记录",str(self.project.root/"runs"),
                                             "运行记录 (*.jsonl)")
        if path:
            self.load(path)

    def _clear(self):
        self.pause()
        self.cspace.clear()
        self.cloud_button.setEnabled(False)
        if getattr(self,"point_cloud",None) is not None:
            self.point_cloud.close()
        self.shots.reset()
        if self.replay is not None:
            self.replay.close()
        self.replay=None
        self.forces.bind()
        self.observations=None
        self.tracks=[]
        self.track_box.clear()
        if self.pixels is not None:
            self.pixels.close()
            self.pixels=None
        if self.info_tabs.indexOf(self.camera_tab)>=0:
            self.info_tabs.removeTab(self.info_tabs.indexOf(self.camera_tab))
        self.frame_model.set_frames([])
        self.pixel_text.hide()
        self.camera_image.image=G.QImage()
        self.last_frame=self.last_event=None
        self.times=()
        self.last_readout=None
        self.time_s=0.
        self.index=self.segment=0
        self.viewport.image=G.QImage()
        self.viewport.tools.reset()
        self.viewport.update()
        self.segment_box.clear()
        self.joints.setRowCount(0)
        self.contacts.clear()
        self.clock.clear()
        self.tip.clear()
        self.sample_stamp.setText("关节采样")
        self._controls()

    @staticmethod
    def _stamp(path):
        try:
            s=path.stat()
            return s.st_size,s.st_mtime_ns
        except OSError:
            return None

    def open_at(self,path,segment,time_s):
        """Show the exact recorded sample, including its reset section."""
        path=Path(path).resolve()
        self.pending_seek=(path,segment,time_s)
        self.seek_retried=False
        if self.loader is not None:
            self._request_load(path)
            return
        if self.path==path and self.replay is not None and self.loaded_stamp==self._stamp(path):
            self._apply_seek()
        else:
            self._begin_load(path)

    def _apply_seek(self):
        _,section,stamp=self.pending_seek
        self.pause()
        if 0<=section<len(self.replay.segments):
            times=self.times if section==self.segment else self.replay.times(section)
            i=bisect_left(times,stamp)
            if i<len(times) and times[i]==stamp:
                self.pending_seek=None
                if self.segment!=section:
                    self.select_segment(section)
                self.seek_time(times[i])
                return
        if not self.seek_retried and self._stamp(self.path)!=self.loaded_stamp:
            # A live run may have appended the requested sample during the initial index pass.
            self.seek_retried=True
            self._begin_load(self.path)
            return
        self.pending_seek=None
        self.message.setText("找不到分析中选定的原始采样，请重新载入运行分析记录。")

    def load(self,path):
        if not path:
            return
        self.pending_seek=None
        self._request_load(Path(path).resolve())

    def _request_load(self,path):
        if self.loader is None:
            self._begin_load(path)
        elif self.loader.path!=path or self.loader.superseded:
            self.next_path=path
            self.loader.superseded=True
            self.loader.requestInterruption()
            self.message.setText("正在切换到 "+path.name)

    def _begin_load(self,path):
        self._clear()
        self.path=path
        self.loaded_stamp=self._stamp(path)
        idx=self.logs.findData(str(self.path))
        if idx<0:
            self.logs.addItem(self.path.name,str(self.path))
            idx=self.logs.count()-1
        self.logs.setCurrentIndex(idx)
        self.logs.setToolTip(str(self.path))
        self.source_info.setText(self.path.name)
        self.message.setText("正在读取记录并重建归档模型…")
        self._busy(True)
        self.loader=ReplayLoader(self.path,self)
        self.loader.finished.connect(self._loaded)
        self.loader.start()

    def _loaded(self):
        task=self.loader
        if task is None:
            return
        self.loader=None
        self._busy(False)
        self.replay=task.result
        task.result=None
        task.deleteLater()
        if self.close_when_ready:
            self.close()
            return
        if self.next_path is not None:
            path,self.next_path=self.next_path,None
            self._begin_load(path)
            return
        if self.replay is None:
            self.pending_seek=None
            self.message.setText("无法回放 · "+(task.error or "读取已取消"))
            return
        try:
            meta=self.replay.info
            self.source_info.setText(f"归档工程 · {meta.get('project_name','')}     脚本 · {meta.get('script','')}")
            self.source_info.setToolTip(f"{self.path}\n模型 SHA-256 · {meta.get('sha256','')}")
            self.tracks=task.tracks
            if self.tracks:
                for i,track in enumerate(self.tracks):
                    self.track_box.addItem(f"第 {track['segment']+1} 段 · {track.get('label',track.get('camera','相机'))} · {track['frames'][0]['time']:.3f} s")
                self.track_box.setVisible(len(self.tracks)>1)
                self.info_tabs.addTab(self.camera_tab,"相机观测")
                self.info_tabs.setCurrentWidget(self.camera_tab)
            if task.observation_error:
                self.source_info.setText(self.source_info.text()+" · 相机索引不可用")
                self.source_info.setToolTip(self.source_info.toolTip()+"\n"+task.observation_error)
            self.segment_box.blockSignals(True)
            self.segment_box.clear()
            for i,seg in enumerate(self.replay.segments):
                self.segment_box.addItem(f"第 {i+1} 段 · {seg['count']} 帧")
            # Scripts often reset after startup. Start with the longest continuous section.
            chosen=max(range(len(self.replay.segments)),key=lambda i:
                       self.replay.segments[i]["end"]-self.replay.segments[i]["start"])
            self.segment_box.setCurrentIndex(chosen)
            self.segment_box.blockSignals(False)
            self.select_segment(chosen)
            self.home()
            if self.pending_seek:
                self._apply_seek()
        except Exception as exc:
            self._failed(exc)

    def home(self):
        if self.replay:
            self.shots.manual()
            self.viewport.home([],self.replay.framing())

    def _view_changed(self,*_):
        self.viewport.dirty=True

    def _interpolation_changed(self,*_):
        if self.times:
            self._present(self.time_s)

    def select_segment(self,number):
        if self.replay is None or not 0<=number<len(self.replay.segments):
            return
        self.pause()
        self.segment=number
        if self.tracks and (self.observations is None or self.observations["segment"] != number):
            pick = next((i for i,t in enumerate(self.tracks) if t["segment"]==number),
                        max(0,self.track_box.currentIndex()))
            self._set_track(pick)
        self.times=self.replay.times(number)
        if self.info_tabs.currentWidget() is self.cspace:
            self.cspace.show_source()
        self.forces.bind()
        self.last_readout=None
        if self.segment_box.currentIndex()!=number:
            self.segment_box.blockSignals(True)
            self.segment_box.setCurrentIndex(number)
            self.segment_box.blockSignals(False)
        self.slider.blockSignals(True)
        self.slider.setRange(0,min(2**31-1,max(1,round((self.times[-1]-self.times[0])*1000))))
        self.slider.blockSignals(False)
        self.shots.bind()
        self._present(self.times[0])

    def _scrub(self,value):
        if self.times:
            self.seek_time(self.times[0]+(self.times[-1]-self.times[0])*value/self.slider.maximum())

    def seek_time(self,stamp):
        self.pause()
        self._present(stamp)

    def jump_observation(self,number):
        if self.observations and 0<=number<len(self.frame_times):
            self.select_segment(self.observations["segment"])
            self.seek_time(self.frame_times[number])

    def _set_track(self,i):
        track = self.tracks[i]
        if self.observations is track:
            return
        if self.pixels is not None:
            self.pixels.close()
        self.pixels = None
        self.observations = track
        self.track_box.setCurrentIndex(i)
        self.frame_times = tuple(f["time"] for f in track["frames"])
        self.event_times, self.event_lines = event_groups(track)
        self.frame_model.set_frames(track["frames"])
        self.last_frame = self.last_event = None

    def _jump_track(self,i):
        if 0 <= i < len(self.tracks):
            self._set_track(i)
            self.select_segment(self.observations["segment"])
            self.seek_time(self.frame_times[0])

    def _inspect_pixel(self,x,y):
        if self.observations is None or self.last_frame is None or self.last_frame < 0:
            return
        from math import isfinite
        from .vision import deproject
        frame = self.observations["frames"][self.last_frame]
        text = f"像素 ({x}, {y})"
        try:
            if self.pixels is None:
                self.pixels = ObservationPixels(self.observations)
            depth = self.pixels.depth(frame)
            if depth is None:
                text += " · 本帧未录深度"
            else:
                z = float(depth[y,x])
                if isfinite(z) and z > 0:
                    text += f" · 光轴深度 {z*1000:.2f} mm"
                    if frame.get("K") and frame.get("T_world_camera"):
                        xyz = deproject(frame,[(x,y)],[z])[0]*1000
                        text += "\n世界 XYZ  " + "  ".join(f"{v:.2f}" for v in xyz) + " mm"
                else:
                    text += " · 此像素无有效深度"
        except (OSError,ValueError,KeyError,IndexError) as exc:
            text += f" · 深度读取失败 · {exc}"
        self.pixel_text.setText(text)
        self.pixel_text.show()

    def _show_observation(self):
        if self.observations is None:
            return
        valid=self.segment==self.observations["segment"]
        index=latest(self.frame_times,self.time_s) if valid else -1
        if index!=self.last_frame:
            self.last_frame=index
            self.cloud_button.setEnabled(False)
            self.cloud_button.setText("点云…")
            self.pixel_text.hide()
            self.frame_box.setCurrentIndex(index)
            if index>=0:
                frame=self.observations["frames"][index]
                has_depth=bool(frame.get("depth_file") or frame.get("depth_key") is not None)
                self.cloud_button.setEnabled(has_depth)
                self.cloud_button.setText("点云…" if has_depth else "未录深度")
                try:
                    if "path" in frame:
                        image = G.QImage(str(frame["path"]))
                        if image.isNull():
                            raise ValueError("无法打开相机原图")
                    else:
                        if self.pixels is None:
                            self.pixels = ObservationPixels(self.observations)
                        bgr = self.pixels.color(frame)
                        h,w = bgr.shape[:2]
                        image = G.QImage(bgr.data,w,h,bgr.strides[0],G.QImage.Format.Format_BGR888).copy()
                    self.camera_image.image=image
                    problem = ""
                except (OSError,ValueError,KeyError) as exc:
                    self.camera_image.image=G.QImage()
                    problem=f" · {exc}"
                center,error=measurement_text(frame)
                text = " · ".join(filter(None,(f"采帧 {frame['time']:.2f} s",center)))
                self.frame_text.setText(text+("\n视觉目标"+error if error else "")+problem)
            else:
                self.camera_image.image=G.QImage()
                self.frame_text.setText("选择上方时刻可跳到相机观测。")
            self.camera_image.update()
        ei=latest(self.event_times,self.time_s) if valid else -1
        if ei!=self.last_event:
            self.last_event=ei
            if ei>=0:
                t=self.event_times[ei]
                self.event_text.setPlainText(f"脚本输出 · {t:.2f} s\n"+"\n".join(self.event_lines[t]))
            else:
                self.event_text.clear()

    def show_cloud(self):
        from .workbench_point_cloud import open_cloud
        if self.observations is None or self.last_frame is None or self.last_frame < 0:
            return
        try:
            row=self.observations["frames"][self.last_frame]
            if self.pixels is None:
                self.pixels=ObservationPixels(self.observations)
            frame=dict(row, name=self.observations.get("camera") or self.observations.get("label",""),
                       bgr=self.pixels.color(row), depth=self.pixels.depth(row))
            return open_cloud(self, frame, f"运动回放 · 第 {self.last_frame+1} 帧")
        except (TypeError,ValueError,OSError,KeyError) as exc:
            self.pixel_text.setText(f"点云无法打开 · {exc}")
            self.pixel_text.show()

    def _jump(self,index):
        if self.times:
            self.seek_time(self.times[max(0,min(len(self.times)-1,index))])

    def step_sample(self,direction):
        if not self.times:
            return
        if direction<0:
            index=bisect_left(self.times,self.time_s-1e-10)-1
        else:
            index=bisect_right(self.times,self.time_s+1e-10)
        self._jump(index)

    def _present(self,stamp):
        if self.replay is None or not self.times:
            return
        self.time_s=min(self.times[-1],max(self.times[0],float(stamp)))
        try:
            cursor=self.replay.seek(self.segment,self.time_s,interpolate=self.interpolate.isChecked())
            self.shots.apply(self.time_s)
            self.index=cursor["sample_index"]
            if self.info_tabs.currentWidget() is self.cspace:
                self.cspace.present()
            self.viewport.dirty=True
            span=self.times[-1]-self.times[0]
            self.slider.blockSignals(True)
            self.slider.setValue(round(self.slider.maximum()*(self.time_s-self.times[0])/span) if span else 0)
            self.slider.blockSignals(False)
            self.clock.setText(f"{self.time_s:.3f} / {self.times[-1]:.3f} s")
            self._show_observation()
            if self.last_readout!=(self.segment,self.index):
                state=self.replay.state()
                self._read_sample(state)
                self.last_readout=(self.segment,self.index)
            if self.replay.force_overlay:
                self.message.setText(f"力与姿态共同取自 {self.times[self.index]:.3f} s 的记录 · "
                                     f"播放时钟 {self.time_s:.3f} s")
            else:
                self.message.setText("姿态插值 · 关节与接触为上一采样的记录" if cursor["interpolated"]
                                     else f"记录姿态 · 采样 {self.index+1} / {len(self.times)}")
            self._controls()
        except Exception as exc:
            self._failed(exc)

    def _info_changed(self,*_):
        if self.info_tabs.currentWidget() is self.cspace:
            self.cspace.show_source()
            self.cspace.present()
        if self.replay and self.times and self.info_tabs.currentWidget() is self.forces:
            self.forces.read(self.replay.state())

    def _read_sample(self,state):
        if self.info_tabs.currentWidget() is self.forces:
            self.forces.read(state)
        self.sample_stamp.setText(f"关节采样 · {state['time']:.3f} s")
        rows=state.get("joints",{})
        self.joints.setRowCount(len(rows))
        for i,(name,data) in enumerate(rows.items()):
            hinge=data.get("kind")=="hinge"
            def display(v):
                if v is None:
                    return "—"
                return f"{degrees(v):.2f}°" if hinge else f"{1000*v:.2f} mm"
            for j,value in enumerate((name,display(data.get("target")),display(data.get("value")))):
                cell=self.joints.item(i,j)
                if cell is None:
                    cell=W.QTableWidgetItem()
                    self.joints.setItem(i,j,cell)
                cell.setText(value)
                cell.setToolTip(value)
        contacts={}
        for c in state.get("contacts") or ():
            pair=tuple(sorted((c["a"],c["b"])))
            contacts.setdefault(pair,[]).append(c.get("distance"))
        lines=[]
        for pair,points in sorted(contacts.items()):
            gaps=[v for v in points if v is not None]
            detail=f" · 最小间距 {min(gaps)*1000:.3f} mm" if gaps else ""
            lines.append(f"{' ↔ '.join(pair)}\n{len(points)} 点{detail}")
        self.contacts.setPlainText("\n\n".join(lines))
        tip=state.get("tip",{}).get("pos")
        self.tip.setText(("末端 XYZ / mm\n"+"     ".join(f"{v*1000:.2f}" for v in tip)) if tip else "")

    def _speed_changed(self,*_):
        if self.playing:
            self._anchor_clock=self.time_s
            self._anchor_wall=monotonic()

    def pause(self):
        self.playing=False
        self._controls()

    def toggle_play(self):
        if self.playing:
            self.pause()
        elif len(self.times)>1:
            if self.time_s>=self.times[-1]:
                self._present(self.times[0])
            self.playing=True
            self._speed_changed()
            self._controls()

    def _failed(self,exc):
        self._clear()
        self.message.setText("无法显示回放 · "+str(exc))

    def _tick(self):
        if not self.replay or not self.times:
            return
        if self.playing:
            target=self._anchor_clock+(monotonic()-self._anchor_wall)*self.rate.currentData()
            self._present(target)
            if not self.times:
                return
            if target>=self.times[-1]:
                self.pause()
        if self.viewport.dirty:
            try:
                self.viewport.draw_scene(self.replay,self.collision.isChecked(),self.axes.isChecked(),self.trail.isChecked())
            except Exception as exc:
                self._failed(exc)

    def showEvent(self,event):
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self,event):
        self.forces.close_movie()
        if getattr(self,"point_cloud",None) is not None:
            self.point_cloud.close()
        self.pause()
        self.timer.stop()
        super().hideEvent(event)

    def closeEvent(self,event):
        self.pending_seek=None
        self.next_path=None
        self.pause()
        self.timer.stop()
        if self.loader is not None and self.loader.isRunning():
            self.loader.requestInterruption()
            if not self.loader.wait(500):
                self.close_when_ready=True
                self.message.setText("正在释放归档加载任务…")
                event.ignore()
                return
        # A worker can finish just before closeEvent and still have a queued finished signal.
        if self.loader is not None:
            task=self.loader
            self.loader=None
            if task.result is not None:
                task.result.close()
                task.result=None
            task.deleteLater()
        self._clear()
        super().closeEvent(event)
        self.cspace.shutdown()
