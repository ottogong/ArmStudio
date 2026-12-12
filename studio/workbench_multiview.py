"""Inspect a frozen pair of calibrated project cameras without changing the live simulation."""
from pathlib import Path

import cv2
from PySide6 import QtWidgets as W

from .multiview import inspect_pixel, make_demo, save_group
from .vision_ui import ImageCanvas


LABELS = dict(consistent="表面深度相符",occluded="另一视角有更近的表面，可能被遮挡",
              depth_mismatch="另一视角测得更远的表面",behind="在另一相机后方",outside="超出另一视野",
              target_missing="另一视角无有效深度",source_missing="此像素无有效深度")


class CameraPairPage(W.QWidget):
    def __init__(self, host):
        super().__init__()
        self.host=host
        self.group=self.point=None
        self.combos=[]
        self.views=[]
        layout=W.QVBoxLayout(self)
        row=W.QHBoxLayout()
        layout.addLayout(row)
        self.capture=W.QPushButton("采集同一步 RGB-D")
        self.capture.setObjectName("captureCameraPair")
        self.capture.clicked.connect(self.take)
        row.addWidget(self.capture)
        self.save=W.QPushButton("保存采集组…")
        self.save.clicked.connect(self.save_capture)
        row.addWidget(self.save)
        row.addWidget(W.QLabel("深度容差"))
        self.tolerance=W.QDoubleSpinBox()
        self.tolerance.setDecimals(2)
        self.tolerance.setRange(0,1000)
        self.tolerance.setValue(2)
        self.tolerance.setSuffix(" mm")
        self.tolerance.valueChanged.connect(self.recheck)
        row.addWidget(self.tolerance)
        row.addStretch()
        self.example=W.QPushButton("创建双相机教学副本…")
        self.example.clicked.connect(self.open_example)
        row.addWidget(self.example)
        columns=W.QHBoxLayout()
        layout.addLayout(columns,1)
        for side in range(2):
            col=W.QVBoxLayout()
            columns.addLayout(col,1)
            combo=W.QComboBox()
            self.combos.append(combo)
            col.addWidget(combo)
            view=ImageCanvas()
            view.setMinimumSize(160,130)
            self.views.append(view)
            col.addWidget(view,1)
            combo.currentIndexChanged.connect(self.clear_capture)
            view.sampled.connect(lambda x,y,s=side:self.select(s,x,y))
        self.stamp=W.QLabel()
        self.readout=W.QLabel()
        self.readout.setWordWrap(True)
        layout.addWidget(self.stamp)
        layout.addWidget(self.readout)

    def refresh(self):
        cameras=self.host.session.cameras()
        for side,combo in enumerate(self.combos):
            old=combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(cameras)
            if old in cameras:
                combo.setCurrentText(old)
            elif side and len(cameras)>1:
                combo.setCurrentIndex(1)
            combo.blockSignals(False)
        self.clear_capture()

    def clear_capture(self):
        self.group=self.point=None
        for view in self.views:
            view.original=None
            view.clear()
        names=[c.currentText() for c in self.combos]
        enabled=all(names) and names[0]!=names[1]
        self.capture.setEnabled(enabled)
        self.save.setEnabled(False)
        self.stamp.setText("采集后可点击任一画面检验对应的世界点。" if enabled else
                           "请选择两台不同的相机。可在“相机”页添加设备，或创建教学副本。")
        self.readout.clear()

    def open_example(self):
        dest=W.QFileDialog.getExistingDirectory(self,"选择空目录保存个人双相机工程",str(self.host.project.root.parent))
        if not dest:
            return
        try:
            project=make_demo(Path(dest))
            if self.host.open_project(project.root):
                tool=self.host.show_tool("instruments")
                tool.tabs.setCurrentWidget(tool.pair)
                tool.pair.take()
        except (ValueError,OSError,RuntimeError) as exc:
            self.readout.setText(str(exc))

    def take(self):
        names=[c.currentText() for c in self.combos]
        try:
            self.group=self.host.session.capture_set(names,depth=True)
        except (ValueError,RuntimeError,OSError) as exc:
            self.clear_capture()
            self.readout.setText(str(exc))
            return
        self.point=None
        self.save.setEnabled(True)
        cameras=self.host.session.cameras()
        labels=[]
        for view,name in zip(self.views,names):
            frame=self.group["frames"][name]
            view.set_frame(frame["bgr"])
            h,w=frame["depth"].shape
            labels.append(f"{name}（{cameras[name]['mount']}，{w} × {h}）")
        self.stamp.setText(f"共同仿真时刻 {self.group['time']:.6f} s   ·   "+"   /   ".join(labels))
        self.readout.setText("图像已冻结。点击一侧的物体或桌面，在另一侧查看对应位置和深度。")

    def save_capture(self):
        if self.group is None:
            return
        initial=self.host.project.root/"runs"/f"双相机-{self.group['time']:.6f}s.npz"
        path,_=W.QFileDialog.getSaveFileName(self,"保存当前冻结的采集组",str(initial),"NumPy 采集组 (*.npz)")
        if path:
            try:
                save_group(self.group,path)
                self.readout.setText(f"已保存同一步的图像、深度和标定：{path}")
            except (ValueError,OSError) as exc:
                self.readout.setText(str(exc))

    def select(self,side,x,y):
        if self.group:
            frame=self.group["frames"][self.combos[side].currentText()]
            h,w=frame["depth"].shape
            self.point=(side,(min(w-1,int(x*w)),min(h-1,int(y*h))))
            self.recheck()

    def recheck(self):
        if self.point is None:
            return
        side,uv=self.point
        names=[c.currentText() for c in self.combos]
        p=inspect_pixel(self.group,names[side],names[1-side],uv,self.tolerance.value()/1000)
        labels=[f"{names[side]} {uv}",LABELS[p.status]]
        if p.world:
            labels.append("世界 XYZ (mm) "+", ".join(f"{n*1000:.2f}" for n in p.world))
        if p.target_pixel:
            labels.append(f"{names[1-side]} ({p.target_pixel[0]:.2f}, {p.target_pixel[1]:.2f}) px")
        if p.residual_m is not None:
            labels.append(f"目标预测 / 实测 Z {p.target_z_m:.5f} / {p.measured_z_m:.5f} m"
                          f"   ·   差 {p.residual_m*1000:+.3f} mm")
        self.readout.setText("   ·   ".join(labels))
        for i,(name,view) in enumerate(zip(names,self.views)):
            img=self.group["frames"][name]["bgr"].copy()
            pt=uv if i==side else p.target_pixel
            if pt is not None and 0<=pt[0]<img.shape[1] and 0<=pt[1]<img.shape[0]:
                xy=tuple(round(x) for x in pt)
                cv2.drawMarker(img,xy,(0,0,0),cv2.MARKER_CROSS,21,4)
                cv2.drawMarker(img,xy,(0,235,255),cv2.MARKER_CROSS,19,2)
            view.set_frame(img)
