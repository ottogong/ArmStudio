"""A recorded C-space cursor tied to the archive's existing replay clock."""
from concurrent.futures import ThreadPoolExecutor
from math import degrees
from pathlib import Path
from threading import Event

import numpy as np
from PySide6 import QtCore as C,QtWidgets as W
from .cspace_view import ConfigSpaceView
from .recorded_cspace import RecordedInputs


class ReplayConfiguration(W.QWidget):
    def __init__(self,host):
        super().__init__()
        self.host=host
        self.source=self.job=self.stop=self.trace=None
        self.pool=None
        self.timer=C.QTimer(self,interval=35)
        self.timer.timeout.connect(self.poll)
        box=W.QVBoxLayout(self)
        box.setContentsMargins(2,2,2,2)
        self.view=ConfigSpaceView()
        self.view.set_recorded([])
        self.view.picked.connect(self.picked)
        box.addWidget(self.view,1)
        self.zoom=W.QCheckBox("放大本段运动范围")
        self.zoom.setChecked(True)
        self.zoom.toggled.connect(self.draw_trace)
        box.addWidget(self.zoom)
        self.readout=W.QLabel()
        self.readout.setWordWrap(True)
        box.addWidget(self.readout)
        self.save=W.QPushButton("导出本段关节与端面 CSV…")
        self.save.clicked.connect(self.export)
        box.addWidget(self.save)
        self.clear()

    def clear(self):
        if self.stop:
            self.stop.set()
        if self.job:
            self.job.cancel()
        self.stop=self.job=self.source=self.trace=None
        self.timer.stop()
        self.view.setEnabled(False)
        self.view.set_plan([])
        self.view.set_recorded([])
        self.view.set_live(None)
        self.view.set_preview(None)
        self.save.setEnabled(False)
        self.readout.setText("打开带关节采样的运行或示教记录，选择一段后可按姿态查找时刻。")

    def show_source(self):
        h=self.host
        if not h.replay or not h.times:
            return
        key=(h.replay,h.segment)
        if self.source==key:
            return
        self.clear()
        self.source=key
        try:
            src=RecordedInputs.capture(*key)
        except ValueError as exc:
            self.readout.setText(str(exc))
            return
        self.view.configure(src.names,src.limits)
        if self.pool is None:
            self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix="ArmStudio recorded joints")
        self.stop=Event()
        self.job=self.pool.submit(src.read,self.stop)
        self.timer.start()
        self.readout.setText("正在读取本段采样的原始关节反馈和目标…")

    def poll(self):
        if self.job is None or not self.job.done():
            return
        future,self.job=self.job,None
        self.timer.stop()
        try:
            self.trace=future.result()
            self.draw_trace()
            self.view.setEnabled(True)
            self.save.setEnabled(True)
            self.present()
        except (ValueError,OSError,TypeError) as exc:
            self.readout.setText("记录无法读取 · "+str(exc))

    def draw_trace(self):
        tr=self.trace
        if tr is None:
            return
        self.view.configure(tr.names,tr.extent() if self.zoom.isChecked() else tr.limits)
        self.view.set_recorded(tr.drawn(tr.actual))
        self.view.set_plan(tr.drawn(tr.commands))
        self.present()

    def present(self):
        h=self.host
        if self.trace is None or self.source!=(h.replay,h.segment):
            return
        i=h.index
        tr=self.trace
        if not 0<=i<len(tr.times):
            return
        q,c,t,xyz=tr.actual[i],tr.commands[i],tr.times[i],tr.tips[i]
        self.view.set_live(q,c if np.isfinite(c).all() else None)
        self.view.set_preview(None)
        self.readout.setText(f"原录采样 {i+1}/{len(tr.times)}　{t:.3f} s\n"
            +"　".join(f"{n} {degrees(a):.2f}°" for n,a in zip(tr.names,q))
            +"\n端面 XYZ　"+" / ".join(f"{v*1000:.2f}" for v in xyz)+" mm")
        self.readout.setToolTip("原始采样点之间不补算反馈或目标。点击曲线附近可跳到角度最接近的原录采样。")

    def picked(self,a,b):
        if self.trace is not None:
            i=self.trace.nearest((a,b),self.host.time_s)
            self.host.seek_time(float(self.trace.times[i]))
            self.present()

    def export(self):
        if self.trace is None:
            return
        path,_=W.QFileDialog.getSaveFileName(self,"导出本段原始采样",
                    str(self.host.path.parent/(self.host.path.stem+f"-第{self.host.segment+1}段构型.csv")),
                    "CSV 表格 (*.csv)")
        if path:
            try:
                self.trace.export(Path(path))
                self.readout.setText("已导出本段的所有原始采样 · "+path)
            except OSError as exc:
                self.readout.setText("导出未完成 · "+str(exc))

    def shutdown(self):
        self.clear()
        if self.pool:
            self.pool.shutdown(wait=False,cancel_futures=True)
            self.pool=None
