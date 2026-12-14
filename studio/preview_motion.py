"""在仿真副本中试走，Qt 主线程只读取完成后的结果。"""
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from math import degrees
from threading import Event
from time import monotonic

from PySide6 import QtCore as C, QtWidgets as W

from .arm_guidance import BLUE, COLORS


def _compute(shadow, points, limits, stop):
    with shadow:
        from .motion_trial import trial
        return trial(shadow,points,limits=limits,cancelled=stop.is_set)


class TrialPanel(W.QFrame):
    def __init__(self, tip):
        super().__init__()
        self.tip = tip
        self.host = tip.host
        self.setObjectName("motionTrial")
        self.setStyleSheet("QFrame#motionTrial { background: #f3f4f5; border-top: 1px solid #c2c7ce; }"
                           "QFrame#motionTrial QToolButton { padding: 2px 5px; }")
        self.pool = ThreadPoolExecutor(max_workers=1,thread_name_prefix="ArmStudio preview")
        self.future = self.stop = None
        self.result = None
        self.owner = None
        self.sample = None
        self.failed = False
        self.rejections = []
        self.pinned = self.take = self.comparison = None
        self.timer = C.QTimer(self,interval=32)
        self.timer.timeout.connect(self.tick)
        self.play_origin = None
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(5,3,5,4)
        layout.setSpacing(2)
        row = W.QHBoxLayout()
        row.setSpacing(4)
        layout.addLayout(row)
        self.play = W.QToolButton()
        self.play.setObjectName("playTrial")
        self.play.setToolTip("播放或暂停仿真副本的试走结果")
        self.play.clicked.connect(self.toggle_play)
        row.addWidget(self.play)
        self.slider = W.QSlider(C.Qt.Orientation.Horizontal)
        self.slider.setObjectName("trialCursor")
        self.slider.setAccessibleName("预演时间轴")
        self.slider.valueChanged.connect(self.seek)
        self.slider.sliderPressed.connect(self.pause)
        self.slider.actionTriggered.connect(self.pause)
        row.addWidget(self.slider,1)
        self.clock = W.QLabel()
        self.clock.setStyleSheet("font-family: 'Consolas';")
        row.addWidget(self.clock)
        self.event_button = W.QToolButton()
        self.event_button.setObjectName("trialEvent")
        self.event_button.clicked.connect(self.jump)
        row.addWidget(self.event_button)
        self.compare_btn = W.QToolButton()
        self.compare_btn.setText("对照")
        self.compare_btn.setObjectName("trialCompare")
        self.compare_btn.setPopupMode(W.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.compare_menu = W.QMenu(self.compare_btn)
        self.compare_btn.setMenu(self.compare_menu)
        self.pin_action = self.compare_menu.addAction("记为基准试走",self.pin)
        self.show_comparison = self.compare_menu.addAction("和基准比较…",self.compare)
        self.forget_pin = self.compare_menu.addAction("清除基准",self.forget_reference)
        row.addWidget(self.compare_btn)
        self.leave = close = W.QToolButton()
        close.setText("收起")
        close.setObjectName("leaveTrial")
        close.clicked.connect(self.leave_trial)
        row.addWidget(close)
        self.summary = W.QLabel()
        self.summary.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Preferred)
        layout.addWidget(self.summary)
        self.hide()

    def pin(self):
        if self.take and self.take.result.complete:
            self.pinned = self.take
            self._compare_state()
            self.host.statusBar().showMessage("已记为基准 · "+self.pinned.label+"。改变用时或负载，再次试走即可对照。",6500)

    def compare(self):
        if not self.take or not self.pinned or self.pinned is self.take or not self.pinned.compatible(self.take):
            return
        from .trial_comparison import Comparison
        if self.comparison is None:
            self.comparison = dialog = Comparison(self,self.pinned,self.take)
            dialog.finished.connect(lambda *_: setattr(self,"comparison",None))
        self.comparison.show()
        self.comparison.raise_()
        self.comparison.activateWindow()

    def forget_reference(self):
        if self.comparison:
            self.comparison.close()
        self.pinned = None
        self._compare_state()

    def _compare_state(self):
        ready = bool(self.take and self.take.result.complete)
        self.compare_btn.setEnabled(ready or self.pinned is not None)
        self.pin_action.setEnabled(ready and self.take is not self.pinned)
        self.pin_action.setText("替换基准试走" if self.pinned else "记为基准试走")
        self.show_comparison.setEnabled(bool(ready and self.pinned and self.take is not self.pinned))
        self.forget_pin.setEnabled(self.pinned is not None)
        self.compare_btn.setToolTip("基准 · "+self.pinned.label if self.pinned else "记下本次试走，再比较另一次")

    @property
    def active(self):
        return self.owner is not None

    @property
    def blocked(self):
        return (self.active and (self.future is not None or self.failed or
                                (self.result is not None and not self.result.ok)))

    def _origin(self):
        scene = self.host.session
        return (id(scene.engine),scene.command_timestamp,scene.clock,scene.engine.dead_zone)

    def rejection(self, points, limits=None):
        """A collapsed timeline must not silently re-enable a known bad motion."""
        for origin, plan, message in self.rejections:
            if origin == self._origin() and plan == (points,limits or {}):
                return message
        return ""

    def start(self, points, limits=None, *, owner):
        host = self.host
        if reason := self.tip.busy():
            raise ValueError(reason)
        if not points:
            raise ValueError("请先添加路点")
        if self.active:
            self.clear()
        scene = host.session
        # Pause the live simulation at the exact initial state of the fork.
        # No queued commands are resumed implicitly on completion or close.
        if scene.status == "running":
            host._transport("pause")
        shadow = scene.fork()
        try:
            self.stop = Event()
            self.future = self.pool.submit(_compute,shadow,deepcopy(points),deepcopy(limits),self.stop)
        except BaseException:
            shadow.close()
            raise
        self.origin = self._origin()
        self.plan = deepcopy((points,limits or {}))
        self.owner = owner
        self.leave.setText("回路点表" if owner=="waypoints" else "收起")
        self.failed = False
        self.pause()
        self._compare_state()
        self.slider.setEnabled(False)
        self.play.setEnabled(False)
        self.event_button.hide()
        self.clock.setText("计算中")
        self._message("正在副本中试走，原仿真暂停。可随时收起。")
        self.show()
        self.timer.start()
        self.tip._feedback()
        self.host.viewport.dirty = True

    def leave_trial(self):
        return_to_table = self.owner == "waypoints"
        note = "已取消试走" if self.future else self.summary.toolTip()
        self.clear()
        if return_to_table:
            table = self.host.show_tool("waypoints")
            table.status.setText(note)

    def clear(self):
        if not self.active:
            return
        if self.stop:
            self.stop.set()
        self.future = self.stop = self.result = self.sample = None
        if self.comparison:
            self.comparison.close()
        self.take = None
        self.actual = self.planned = self.times = None
        self.owner = self.origin = self.plan = None
        self.timer.stop()
        self.pause()
        self.hide()
        self.tip._feedback()

    def shutdown(self):
        self.clear()
        self.pool.shutdown(wait=False)

    def interrupted(self):
        s = self.host.session
        return (s.status in ("running","error") or self.tip.busy() or
                self._origin() != self.origin)

    def tick(self):
        if not self.active:
            return
        if self.interrupted():
            self.clear()
            return
        if self.future is not None and self.future.done():
            task,self.future = self.future,None
            try:
                r = task.result()
                if r.code in ("cancelled","error") or not r.samples:
                    raise ValueError(r.message)
                self._bind(r)
            except Exception as e:
                self.result = self.sample = None
                self.failed = True
                self.clock.setText("未完成")
                self._message(f"预演失败 · {e}", "#a3201b")
                self.host.log("预演失败 · "+str(e))
            self.tip._feedback()
        if self.play_origin is not None and self.result:
            if self.host.isMinimized() or not self.tip.view.isVisible():
                self.pause()
                return
            seconds = monotonic()-self.play_origin
            i = min(len(self.times)-1,bisect_left(self.times,seconds))
            self.slider.setValue(i)
            if i==len(self.times)-1:
                self.pause()

    def _bind(self, result):
        from .trial_comparison import Take
        self.take = Take.capture(self,result)
        if self.pinned and not self.pinned.compatible(self.take):
            self.pinned = None
        self._compare_state()
        self.result = result
        self.times = [s.time for s in result.samples]
        self.actual = [s.tip for s in result.samples]
        self.planned = [s.target_tip for s in result.samples]
        self.slider.setRange(0,len(self.times)-1)
        self.slider.setEnabled(True)
        self.play.setEnabled(True)
        self.event_button.show()
        if result.first_hit:
            hit = result.first_hit
            self.at = hit["time"]
            self.event_button.setText("首碰")
            title = f"试走碰撞 {self.at:.3f} s  ·  " + " / ".join(hit["pair"])
        elif result.first_limit:
            event = result.first_limit
            self.at = event["time"]
            self.event_button.setText("越限")
            delta = abs(event["excess"])
            hinge = self.host.session.joints()[event["joint"]]["kind"]=="hinge"
            amount = f"{degrees(delta):.3f}°" if hinge else f"{delta*1000:.3f} mm"
            title = f"{event['joint']} 实际越限 {amount}  ·  {self.at:.3f} s"
        else:
            self.at = max(result.samples,key=lambda s:s.tip_error).time
            self.event_button.setText("峰值")
            title = "试走完成" if result.complete else "试走未完成"
        if not result.complete:
            title += "  ·  "+result.message
        self.event_button.setToolTip(f"定位到 {self.at:.3f} s")
        self.rejections = [record for record in self.rejections
                           if record[0] == self.origin and record[1] != self.plan][-7:]
        if result.first_hit or result.first_limit:
            self.rejections.append((self.origin,self.plan,title))
        final = "未走完" if result.end_error is None else f"末帧 {result.end_error*1000:.2f} mm"
        details = (f"峰值偏差 {result.peak_tip_error*1000:.2f} mm   "
                   f"{final}   峰速 {result.peak_speed*1000:.1f} mm/s")
        if result.lag_s is not None:
            details += f"   半程时差 {result.lag_s*1000:.0f} ms"
        self._message(title+"   "+details, "#a3201b" if result.first_hit else
                      "#815000" if self.blocked else "#154a78")
        self.host.log("动力学试走 · " + self.summary.toolTip())
        if result.first_hit or result.first_limit:
            self.jump()
        else:
            self.slider.setValue(len(self.times)-1)
        self.seek()

    def _message(self, text, color="#32363b"):
        self.summary.setToolTip(text)
        self.summary.setStyleSheet(f"color: {color};")
        self.fit_label()

    def fit_label(self):
        text = self.summary.toolTip()
        self.summary.setText(self.summary.fontMetrics().elidedText(
            text,C.Qt.TextElideMode.ElideRight,max(1,self.width()-12)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_label()

    def jump(self):
        self.pause()
        self.slider.setValue(min(len(self.times)-1,bisect_left(self.times,self.at)))

    def pause(self):
        self.play_origin = None
        self.play.setIcon(self.style().standardIcon(W.QStyle.StandardPixmap.SP_MediaPlay))

    def toggle_play(self):
        if self.play_origin is not None:
            self.pause()
        elif self.result:
            if self.slider.value()==self.slider.maximum():
                self.slider.setValue(0)
            self.play_origin = monotonic()-self.times[self.slider.value()]
            self.play.setIcon(self.style().standardIcon(W.QStyle.StandardPixmap.SP_MediaPause))

    def seek(self):
        if not self.result:
            return
        self.sample = self.result.samples[self.slider.value()]
        self.clock.setText(f"{self.sample.time:.3f} / {self.times[-1]:.3f} s")
        self.host.viewport.dirty = True

    def color(self):
        return (COLORS["blocked"] if self.result.first_hit else
                COLORS["near"] if not self.result.ok else BLUE)

    def draw(self, o):
        if not self.sample:
            return
        color = self.color()
        o.curve(self.planned,"#ffffff",1.4,dotted=True)
        o.curve(self.actual,color,2.1)
        o.marker(self.sample.target_tip,"#ffffff","target",6)
        o.marker(self.sample.tip,color,"grab",5)
        if self.result.first_hit:
            o.marker(self.result.first_hit["pos"],COLORS["blocked"],"reject",9)
        o.label(f"试走  {self.sample.time:.3f} s   偏差 {self.sample.tip_error*1000:.2f} mm",color)
        o.label("虚线为指令   实线为仿真反馈",color)
        if self.sample.time > self.result.duration:
            o.label(f"指令结束后  {(self.sample.time-self.result.duration)*1000:.0f} ms",color)
