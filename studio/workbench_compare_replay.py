"""用独立归档同步显示两次实验；左、右各有自己的采样时钟。"""
from bisect import bisect_left
from statistics import median
from time import monotonic

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .motion_replay import MotionReplay
from .ui_widgets import Viewport


class PairLoader(C.QThread):
    def __init__(self, runs, parent):
        super().__init__(parent)
        self.inputs = runs
        self.pair = []
        self.error = ""

    def run(self):
        try:
            for run in self.inputs:
                replay = MotionReplay(run.path, cancelled=self.isInterruptionRequested)
                self.pair.append(replay)
                if not run.unchanged() or replay.info.get("sha256") != run.model_sha256:
                    raise ValueError("运行或模型已变更，请重新选择这份记录并生成对照")
        except Exception as exc:
            self.error = str(exc)
            for replay in self.pair:
                replay.close()
            self.pair.clear()


def fit_bounds(bounds):
    lo = [min(c[j]-d[j]/2 for c,d in bounds) for j in range(3)]
    hi = [max(c[j]+d[j]/2 for c,d in bounds) for j in range(3)]
    return ([(a+b)/2 for a,b in zip(lo,hi)], [b-a for a,b in zip(lo,hi)])


def locate(times, target, gap, smooth):
    """返回应当显示的原始秒与是否插值。过长空档返回 None。"""
    i = bisect_left(times,target)
    near = min({max(0,i-1),min(i,len(times)-1)}, key=lambda j:abs(times[j]-target))
    if abs(times[near]-target)<=1e-10:
        return times[near],False
    if not 0<i<len(times) or times[i]-times[i-1]>gap+1e-12:
        return None
    return (target,True) if smooth else (times[i-1],False)


class PoseViewport(Viewport):
    def __init__(self):
        super().__init__()
        self.cover = "正在读取模型归档…"
        self.tools.button.hide()
        self.setMinimumSize(130,130)

    def paintEvent(self,event):
        if not self.cover:
            return super().paintEvent(event)
        p = G.QPainter(self)
        p.fillRect(self.rect(),G.QColor("#192b34"))
        p.setPen(G.QColor("#dae7e6"))
        p.drawText(self.rect().adjusted(10,10,-10,-10),C.Qt.AlignmentFlag.AlignCenter|C.Qt.TextFlag.TextWordWrap,self.cover)


class PairedReplay(W.QMainWindow):
    def __init__(self, project, runs, segments, comparison, current_t, parent):
        super().__init__(parent)
        self.setWindowTitle("同步三维对照 · ArmStudio")
        self.resize(1020,480)
        self.setAttribute(C.Qt.WidgetAttribute.WA_DeleteOnClose)
        self.project = project
        self.comparison = comparison
        self.film_title = comparison.signal
        self.film_alignment = comparison.alignment
        self.film_field = "feedback"
        self.pending_export = False
        self.inputs, self.segments = tuple(runs), tuple(segments)
        self.origins, self.span = comparison.anchors,comparison.overlap
        self.times = []
        self.gaps = []
        self.pair = []
        self.views, self.readouts = [], []
        self.source = 0
        self.time_s = current_t
        self.playing = False
        self.wall = self.base_time = 0.
        self.timer = C.QTimer(self)
        self.timer.setInterval(32)
        self.timer.timeout.connect(self.tick)

        body = W.QWidget()
        self.setCentralWidget(body)
        layout = W.QVBoxLayout(body)
        self.splitter = W.QSplitter(C.Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        layout.addWidget(self.splitter,1)
        for i,run in enumerate(runs):
            panel = W.QWidget()
            column = W.QVBoxLayout(panel)
            column.setContentsMargins(0,0,0,0)
            title = W.QLabel(f"{('A','B')[i]}    {run.path.name}")
            title.setTextFormat(C.Qt.TextFormat.PlainText)
            title.setToolTip(str(run.path))
            column.addWidget(title)
            view = PoseViewport()
            view.tools.bind(project.root)
            view.navigated.connect(lambda side=i:self.choose_camera(side))
            self.views.append(view)
            column.addWidget(view,1)
            label=W.QLabel()
            self.readouts.append(label)
            column.addWidget(label)
            self.splitter.addWidget(panel)
        transport=W.QHBoxLayout()
        self.play=W.QPushButton("播放")
        self.play.clicked.connect(self.toggle)
        transport.addWidget(self.play)
        self.rate=W.QComboBox()
        for value in (.25,.5,1.,2.):
            self.rate.addItem(f"{value:g}×",value)
        self.rate.setCurrentIndex(2)
        self.rate.currentIndexChanged.connect(self.reset_clock)
        transport.addWidget(self.rate)
        self.slider=W.QSlider(C.Qt.Orientation.Horizontal)
        self.slider.setAccessibleName("共同区间内的相对时间")
        self.slider.setRange(0,10000)
        self.slider.valueChanged.connect(self.scrub)
        self.slider.sliderPressed.connect(self.pause)
        transport.addWidget(self.slider,1)
        self.clock=W.QLabel()
        transport.addWidget(self.clock)
        layout.addLayout(transport)
        row=W.QHBoxLayout()
        self.link=W.QCheckBox("同步视角")
        self.link.setChecked(runs[0].manifest.get("base")==runs[1].manifest.get("base"))
        self.link.toggled.connect(self.link_changed)
        self.smooth=W.QCheckBox("在相邻姿态间插值")
        self.smooth.setChecked(True)
        self.smooth.toggled.connect(lambda:self.seek(self.time_s))
        row.addWidget(self.link)
        row.addWidget(self.smooth)
        self.zero=W.QPushButton("跳到对齐点")
        self.zero.clicked.connect(lambda:self.go_to(0.))
        row.addWidget(self.zero)
        self.film = W.QPushButton("导出对照影片…")
        self.film.setObjectName("pairExportMovie")
        self.film.clicked.connect(self.export_movie)
        self.film.setEnabled(False)
        row.addWidget(self.film)
        row.addStretch()
        row.addWidget(W.QLabel(f"基准    A {self.origins[0]:.5g} s   /   B {self.origins[1]:.5g} s"))
        layout.addLayout(row)
        self.play.setEnabled(False)
        self.slider.setEnabled(False)
        self.zero.setEnabled(False)
        self.loader = PairLoader(self.inputs,self)
        self.loader.finished.connect(self.loaded)
        self.loader.start()

    def loaded(self):
        task = self.loader
        if task is None:
            return
        self.loader = None
        self.pair, task.pair = task.pair,[]
        task.deleteLater()
        if not self.pair:
            self.fail(task.error or "读取已取消")
            return
        try:
            self.times = [replay.times(j) for replay,j in zip(self.pair,self.segments)]
            self.gaps = [3*median(b-a for a,b in zip(times,times[1:])) if len(times)>1 else 0.
                         for times in self.times]
            bounds = [replay.framing() for replay in self.pair]
            for i,v in enumerate(self.views):
                v.home([],fit_bounds(bounds) if self.link.isChecked() else bounds[i])
            self.slider.setEnabled(self.span[1]>self.span[0])
            self.play.setEnabled(self.slider.isEnabled())
            self.film.setEnabled(self.play.isEnabled())
            self.zero.setEnabled(self.span[0]<=0<=self.span[1])
            self.seek(self.time_s)
            self.tick()
            if self.pending_export and self.film.isEnabled():
                self.pending_export = False
                C.QTimer.singleShot(0,self,self.export_movie)
        except (ValueError,IndexError,RuntimeError) as exc:
            self.fail(str(exc))

    def choose_camera(self, side):
        self.source = side
        if self.link.isChecked():
            self.views[1-side].tools.phase.stop()

    def export_movie(self):
        if not self.film.isEnabled():
            return
        from .workbench_compare_export import CompareExportDialog
        self.pause()
        self.sync_camera()
        dlg = CompareExportDialog(self)
        dlg.exec()
        dlg.deleteLater()

    def link_changed(self, state):
        if state:
            self.choose_camera(self.source)
            self.sync_camera()

    def sync_camera(self):
        if not self.link.isChecked():
            return
        a,b = self.views[self.source],self.views[1-self.source]
        values = a.tools.snapshot()
        if values != b.tools.snapshot():
            b.azimuth,b.elevation,b.distance = values[:3]
            b.center = list(values[3:])
            b.dirty = True

    def seek(self,t):
        if not self.pair:
            return
        self.time_s = min(self.span[1],max(self.span[0],t))
        self.clock.setText(f"{self.time_s:+.3f} s")
        span = self.span[1]-self.span[0]
        with C.QSignalBlocker(self.slider):
            self.slider.setValue(round(10000*(self.time_s-self.span[0])/span) if span else 0)
        try:
            for i,(v,replay) in enumerate(zip(self.views,self.pair)):
                target = self.time_s+self.origins[i]
                pos = locate(self.times[i],target,self.gaps[i],self.smooth.isChecked())
                if pos is None:
                    v.cover="此时刻处于采样缺口"
                    v.tools.button.hide()
                    self.readouts[i].setText(f"{target:.5f} s    缺少姿态")
                    v.update()
                    continue
                v.cover=""
                v.tools.button.show()
                stamp,inter = pos
                cursor = replay.seek(self.segments[i],stamp,interpolate=inter)
                tip = replay.state().get("tip",{}).get("pos")
                # Only the recorded sample has a measured TCP. Hide it during pose interpolation.
                actual = "    TCP ("+", ".join(f"{a*1000:.1f}" for a in tip)+") mm" if tip and not inter else ""
                self.readouts[i].setText(f"{stamp:.5f} s    "+("姿态插值" if inter else f"采样 {cursor['sample_index']+1}")+actual)
                v.dirty = True
        except (ValueError,RuntimeError,IndexError) as exc:
            self.fail(str(exc))

    def go_to(self,t):
        self.pause()
        self.seek(t)

    def scrub(self,value):
        self.go_to(self.span[0]+(self.span[1]-self.span[0])*value/10000)

    def reset_clock(self,*_):
        self.base_time,self.wall=self.time_s,monotonic()

    def pause(self):
        self.playing=False
        self.play.setText("播放")

    def toggle(self):
        if self.playing:
            self.pause()
        elif self.pair:
            if self.time_s>=self.span[1]:
                self.seek(self.span[0])
            self.reset_clock()
            self.playing=True
            self.play.setText("暂停")

    def tick(self):
        if not self.pair:
            return
        if self.playing:
            self.seek(self.base_time+(monotonic()-self.wall)*self.rate.currentData())
            if self.time_s>=self.span[1]:
                self.pause()
        self.sync_camera()
        try:
            for v,replay in zip(self.views,self.pair):
                if v.dirty and not v.cover:
                    v.draw_scene(replay,False,True,False)
        except Exception as exc:
            self.fail(str(exc))

    def fail(self,reason):
        self.pause()
        self.release()
        for v in self.views:
            v.cover="无法显示 · "+reason
            v.tools.button.hide()
            v.update()
        for widget in (self.slider,self.play,self.zero,self.film):
            widget.setEnabled(False)

    def release(self):
        for replay in self.pair:
            replay.close()
        self.pair.clear()

    def showEvent(self,event):
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self,event):
        self.pause()
        self.timer.stop()
        super().hideEvent(event)

    def closeEvent(self,event):
        if self.loader is not None:
            task=self.loader
            task.requestInterruption()
            if not task.wait(1200):
                self.statusBar().showMessage("正在结束模型读取。")
                event.ignore()
                return
            for replay in task.pair:
                replay.close()
            task.pair.clear()
            self.loader=None
            task.deleteLater()
        self.release()
        super().closeEvent(event)
