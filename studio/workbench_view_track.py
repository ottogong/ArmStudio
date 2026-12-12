"""在归档回放中采集镜头视角，并在同一条仿真时间轴上预览。"""
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .motion_export import ExportView


class ShotTimeline(W.QSlider):
    jump = C.Signal(float)

    def __init__(self):
        super().__init__(C.Qt.Orientation.Horizontal)
        self.keys = []
        self.bounds = (0.,0.)
        self.setMinimumHeight(23)

    def mark(self, keys, lo=0., hi=0.):
        self.keys,self.bounds = keys,(lo,hi)
        self.update()

    def markers(self):
        start,end = self.bounds
        if end<=start:
            return []
        opt = W.QStyleOptionSlider()
        self.initStyleOption(opt)
        style = self.style()
        control = W.QStyle.ComplexControl.CC_Slider
        groove = style.subControlRect(control,opt,W.QStyle.SubControl.SC_SliderGroove,self)
        handle = style.subControlRect(control,opt,W.QStyle.SubControl.SC_SliderHandle,self)
        width = max(1,groove.width()-handle.width())
        offset = groove.x()+handle.width()/2
        return [(offset+width*(t-start)/(end-start),t) for t in self.keys]

    def paintEvent(self,event):
        super().paintEvent(event)
        if self.keys:
            p=G.QPainter(self)
            p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
            p.setPen(G.QColor("#976731"))
            p.setBrush(G.QColor("#f1b85e"))
            for x,_ in self.markers():
                p.drawPolygon(G.QPolygonF([C.QPointF(x,0),C.QPointF(x+3.8,3.8),C.QPointF(x,7.6),C.QPointF(x-3.8,3.8)]))

    def mouseDoubleClickEvent(self,event):
        px=event.position().x()
        nearest=min(self.markers(),key=lambda item:abs(px-item[0]),default=None)
        if nearest is not None and abs(px-nearest[0])<10:
            self.jump.emit(nearest[1])
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class CameraTrackPanel(W.QWidget):
    def __init__(self,window):
        super().__init__()
        self.window=window
        self.track=self.file=None
        self.identity=None
        self.enabled=False
        layout=W.QVBoxLayout(self)
        layout.setContentsMargins(5,5,5,3)
        self.preview=W.QCheckBox("按关键帧播放镜头")
        self.preview.setObjectName("trackPreview")
        self.preview.toggled.connect(self._preview)
        layout.addWidget(self.preview)
        self.list=W.QListWidget()
        self.list.setObjectName("cameraKeyframes")
        self.list.setSelectionMode(W.QAbstractItemView.SelectionMode.SingleSelection)
        self.list.itemActivated.connect(self._visit)
        self.list.itemClicked.connect(self._visit)
        self.list.setToolTip("点选关键帧可定位到其视角和时间")
        layout.addWidget(self.list,1)
        form=W.QFormLayout()
        self.follow=W.QComboBox()
        self.follow.setMinimumContentsLength(6)
        self.follow.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.transition=W.QComboBox()
        self.transition.addItem("平滑移动","smooth")
        self.transition.addItem("切到此镜头","cut")
        target_row=W.QHBoxLayout()
        target_row.addWidget(self.follow,1)
        self.center=W.QPushButton("对准")
        self.center.setToolTip("把视图旋转中心移到所选连杆、物体或末端")
        self.center.clicked.connect(self.focus_target)
        target_row.addWidget(self.center)
        form.addRow("视角跟随",target_row)
        form.addRow("进入此帧",self.transition)
        layout.addLayout(form)
        actions=W.QHBoxLayout()
        self.record=W.QPushButton("记下当前视角")
        self.record.setObjectName("recordCameraKey")
        self.record.clicked.connect(self.put)
        self.remove=W.QPushButton("删除该帧")
        self.remove.clicked.connect(self.delete)
        actions.addWidget(self.record,1)
        actions.addWidget(self.remove)
        layout.addLayout(actions)
        files=W.QHBoxLayout()
        self.demo=W.QPushButton("夹运镜头样例")
        self.demo.clicked.connect(self.example)
        self.open=W.QPushButton("载入…")
        self.open.clicked.connect(self.choose)
        self.save=W.QPushButton("另存…")
        self.save.clicked.connect(self.save_as)
        for b in (self.open,self.save,self.demo):
            files.addWidget(b)
        layout.addLayout(files)
        self.info=W.QLabel()
        self.info.setTextFormat(C.Qt.TextFormat.PlainText)
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.setEnabled(False)

    def _base(self):
        w=self.window
        v=w.viewport
        return ExportView(v.azimuth,v.elevation,v.distance,tuple(v.center),w.collision.isChecked(),
                          w.axes.isChecked(),w.trail.isChecked())

    def reset(self):
        self.identity=self.track=self.file=None
        self.enabled=False
        self.preview.setChecked(False)
        self.list.clear()
        self.setEnabled(False)
        self.window.slider.mark([])

    def bind(self):
        from .view_track import ViewTrack,follow_targets
        w=self.window
        identity=(w.path,w.replay.info["sha256"],w.segment)
        if identity==self.identity:
            return
        self.reset()
        self.identity=identity
        # Use a project-local file even when the original recording or a built-in demo is read-only.
        self.file=w.project.root/"runs"/"camera-tracks"/f"{w.path.stem}-{identity[1][:12]}-s{w.segment+1}.json"
        self.track=ViewTrack.create(w.replay,w.segment)
        self.follow.clear()
        self.targets=follow_targets(w.replay)
        for key,title in self.targets.items():
            self.follow.addItem(title,key)
        self.setEnabled(True)
        self.info.setText("调整视角，选定仿真时刻后记下关键帧。修改会保存到本工程。")
        if self.file.exists():
            try:
                self.track=ViewTrack.load(self.file,w.replay,w.segment)
                self.info.setText("已载入此运行段上次保存的镜头。")
            except (ValueError,OSError,KeyError,TypeError) as exc:
                self.info.setText(f"上次保存的镜头无法载入 · {exc}")
        demo=Path(__file__).resolve().parents[1]/"assets/motion/r2-grip"
        self.demo.setVisible(w.path==demo/"vision-transfer.jsonl" and w.segment==1)
        self.refresh()

    def refresh(self, selected=-1):
        w=self.window
        self.list.clear()
        for key in self.track.keyframes:
            target=self.targets.get(key.follow,key.follow)
            transition="切换" if key.transition=="cut" else "平滑"
            self.list.addItem(f"{key.time:.3f} s   ·   {target}   ·   {transition}")
        self.list.setCurrentRow(selected)
        has=bool(self.track.keyframes)
        self.remove.setEnabled(has)
        self.save.setEnabled(has)
        self.preview.setEnabled(has)
        if not has:
            self.preview.setChecked(False)
        w.slider.mark([k.time for k in self.track.keyframes],w.times[0],w.times[-1])

    def apply(self,stamp,force=False):
        if self.track is None or not self.track.keyframes or not (self.enabled or force):
            return
        w=self.window
        try:
            pose=self.track.evaluate(w.replay,stamp,self._base())
        except (ValueError,KeyError,IndexError) as exc:
            self.preview.setChecked(False)
            self.info.setText(f"镜头未应用 · {exc}")
            return
        v=w.viewport
        v.tools.phase.stop()
        v.azimuth,v.elevation,v.distance=pose.azimuth,pose.elevation,pose.distance
        v.center=list(pose.center)
        v.dirty=True

    def manual(self):
        if self.enabled:
            self.preview.setChecked(False)

    def _preview(self,flag):
        self.enabled=flag
        if flag:
            self.apply(self.window.time_s)

    def _persist(self):
        if self.track.keyframes:
            self.track.save(self.file)
            self.info.setText(f"已保存 {len(self.track.keyframes)} 个镜头关键帧。")
        else:
            self.file.unlink(missing_ok=True)
            self.info.setText("此段已清空镜头关键帧。")

    def focus_target(self):
        from .view_track import follow_center
        w=self.window
        w.pause()
        tools=w.viewport.tools
        center=follow_center(w.replay,self.follow.currentData())
        tools.move([*tools.snapshot()[:3],*map(float,center)])

    def put(self):
        w=self.window
        w.pause()
        try:
            index=self.track.put(w.replay,w.time_s,self._base(),follow=self.follow.currentData(),
                                 transition=self.transition.currentData())
            self.refresh(index)
            self._persist()
        except (OSError,ValueError,KeyError) as exc:
            self.info.setText(str(exc))

    def delete(self):
        index=self.list.currentRow()
        if index<0:
            return
        try:
            self.track.remove(index)
            self.refresh(min(index,len(self.track.keyframes)-1))
            self._persist()
        except (OSError,ValueError,IndexError) as exc:
            self.info.setText(str(exc))

    def _visit(self,item):
        index=self.list.row(item)
        if index<0:
            return
        key=self.track.keyframes[index]
        self.follow.setCurrentIndex(self.follow.findData(key.follow))
        self.transition.setCurrentIndex(self.transition.findData(key.transition))
        self.window.seek_time(key.time)
        self.apply(key.time,True)

    def load(self,path):
        from .view_track import ViewTrack
        try:
            track=ViewTrack.load(path,self.window.replay,self.window.segment)
            self.track=track
            self.refresh()
            self._persist()
            self.preview.setChecked(bool(track.keyframes))
            self.apply(self.window.time_s)
        except (KeyError,TypeError,OSError,ValueError) as exc:
            self.info.setText(f"无法载入镜头 · {exc}")

    def choose(self):
        path,_=W.QFileDialog.getOpenFileName(self,"载入镜头",str(self.file.parent),"镜头轨道 (*.json)")
        if path:
            self.load(path)

    def example(self):
        self.load(self.window.path.with_name("vision-camera.json"))

    def save_as(self):
        dest,_=W.QFileDialog.getSaveFileName(self,"另存镜头",str(self.file.with_stem(self.file.stem+"-copy")),
                                            "镜头轨道 (*.json)")
        if dest:
            try:
                self.track.save(Path(dest))
                self.info.setText(f"已另存为 {Path(dest).name}")
            except (OSError,ValueError) as exc:
                self.info.setText(str(exc))
