"""双视图共用普通回放影片的编码进程与原子文件发布。"""
from PySide6 import QtWidgets as W

from .compare_movie import CompareAnimation, render_comparison
from .motion_export import ExportView
from .workbench_motion_export import VideoExportDialog


class CompareExportDialog(VideoExportDialog):
    renderer = staticmethod(render_comparison)
    default_name = "运行对照.mp4"

    def __init__(self, window):
        super().__init__(window)
        self.setWindowTitle("导出两次运行对照影片")
        outer=W.QVBoxLayout(self)
        self.form=W.QWidget()
        form=W.QFormLayout(self.form)
        form.setContentsMargins(0,0,0,0)
        desc=W.QLabel(window.film_alignment)
        desc.setWordWrap(True)
        form.addRow("对齐方式",desc)
        self.field=W.QComboBox()
        key=window.comparison.signal
        self.field.addItem(window.film_title+" · "+("反馈" if key.startswith("joint:") else "观测"),"feedback")
        if key.startswith("joint:"):
            self.field.addItem(window.film_title+" · 目标","target")
            self.field.addItem(window.film_title+" · 跟踪误差","error")
        self.field.setCurrentIndex(max(0,self.field.findData(window.film_field)))
        form.addRow("影片信号",self.field)
        self.start_time,self.end_time=W.QDoubleSpinBox(),W.QDoubleSpinBox()
        for spin,t in zip((self.start_time,self.end_time),window.span):
            spin.setDecimals(6)
            spin.setRange(*window.span)
            spin.setValue(t)
            spin.setSingleStep(.1)
            spin.setSuffix(" s")
        form.addRow("对齐后起始时间",self.start_time)
        form.addRow("对齐后结束时间",self.end_time)
        self.speed=W.QComboBox()
        for value in (.25,.5,1.,2.,4.):
            self.speed.addItem(f"{value:g}×",value)
        self.speed.setCurrentIndex(self.speed.findData(window.rate.currentData()))
        form.addRow("播放速度",self.speed)
        self.fps=W.QSpinBox(minimum=1,maximum=60,value=24)
        self.fps.setSuffix(" fps")
        form.addRow("输出帧率",self.fps)
        self.size=W.QComboBox()
        for w,h in ((960,540),(1280,720)):
            self.size.addItem(f"{w} × {h}",(w,h))
        form.addRow("输出画幅",self.size)
        outer.addWidget(self.form)
        self.build_controls(outer)
        self.message.setText("使用两幅当前视角及姿态插值设置。片中保留各自的仿真时钟。")

    def job_source(self):
        return tuple(str(run.path) for run in self.window.inputs)

    def options(self):
        w=self.window
        r=w.comparison
        views=tuple(ExportView(v.azimuth,v.elevation,v.distance,tuple(v.center),False,True,False) for v in w.views)
        start=r.overlap[0] if self.start_time.value()==self.start_time.minimum() else self.start_time.value()
        end=r.overlap[1] if self.end_time.value()==self.end_time.maximum() else self.end_time.value()
        return CompareAnimation(start,end,self.fps.value(),self.speed.currentData(),*self.size.currentData(),
                                views,w.smooth.isChecked(),w.segments,r.segments,r.anchors,r.overlap,
                                tuple(run.file_stamp for run in w.inputs),r.model_sha256,r.signal,
                                self.field.currentData(),w.film_alignment)
