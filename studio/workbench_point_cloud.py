"""冻结一张 RGB-D 帧，可在其可见表面上拾取并量距。"""
from math import cos, radians, sin

import cv2 as cv
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .point_cloud import PointCloud

GESTURES = "左拖旋转 · 右拖平移 · 滚轮缩放 · 单击设置 A、B"

class CloudView(W.QWidget):
    picked = C.Signal(int)

    def __init__(self):
        super().__init__()
        self.setObjectName("pointCloudViewport")
        self.setFocusPolicy(C.Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(230,150)
        self.setSizePolicy(W.QSizePolicy.Policy.Expanding,W.QSizePolicy.Policy.Expanding)
        self.xyz = self.cloud = None
        self.sx = self.sy = self.visible = self.cache = None
        self.anchors = []
        self.button = self.press = self.last = None

    def set_data(self, cloud, coords):
        self.cloud, self.coords = cloud, coords
        self.xyz = cloud.xyz(coords)
        self.home()

    def home(self):
        self.center = (self.xyz.max(0) + self.xyz.min(0)) / 2
        self.span = max(.001, np.linalg.norm(np.ptp(self.xyz, axis=0)))
        self.azimuth, self.elevation = (-64., 50.) if self.coords == "world" else (-90., -62.)
        self.zoom = 1.
        self.pan = np.zeros(2)
        self.invalidate()

    def invalidate(self):
        self.cache = None
        self.update()

    def axes(self):
        az, el = radians(self.azimuth), radians(self.elevation)
        right = [-sin(az), cos(az), 0]
        up = [-sin(el)*cos(az), -sin(el)*sin(az), cos(el)]
        eye = [cos(el)*cos(az), cos(el)*sin(az), sin(el)]
        return np.array([right,up,eye])

    def _raster(self):
        w,h = self.width(),self.height()
        axes = self.axes()
        relative = (self.xyz-self.center) @ axes.T
        self.scale = min(w,h)*1.15/self.span*self.zoom
        self.sx = np.rint(w/2 + self.pan[0] + relative[:,0]*self.scale).astype(np.int32)
        self.sy = np.rint(h/2 + self.pan[1] - relative[:,1]*self.scale).astype(np.int32)
        inside = (self.sx>=0) & (self.sx<w) & (self.sy>=0) & (self.sy<h)
        ids = np.flatnonzero(inside)
        ordered = ids[np.argsort(relative[ids,2],kind="stable")]
        # Pixel rank grows towards the viewer. A splat always exposes the nearest sampled surface.
        rank = np.zeros((h,w), np.float32)
        np.maximum.at(rank, (self.sy[ordered],self.sx[ordered]), np.arange(1,len(ordered)+1,dtype=np.float32))
        radius = min(3, max(1, round(min(w,h) / 320 * self.zoom**.5)))
        kernel = cv.getStructuringElement(cv.MORPH_ELLIPSE, (2*radius+1,2*radius+1))
        rank = cv.dilate(rank,kernel).astype(np.int32)
        self.visible = np.empty(len(ordered)+1,np.int32)
        self.visible[0] = -1
        self.visible[1:] = ordered
        self.visible = self.visible[rank]
        palette = np.empty((len(ordered)+1,3),np.uint8)
        palette[0] = (23,37,46)
        palette[1:] = self.cloud.rgb[ordered]
        rgb = palette[rank]
        self.cache = G.QImage(rgb.data,w,h,rgb.strides[0],G.QImage.Format.Format_RGB888).copy()

    def paintEvent(self,event):
        p = G.QPainter(self)
        try:
            if self.xyz is None:
                p.fillRect(self.rect(),G.QColor("#17252e"))
                return
            if self.cache is None or self.cache.size()!=self.size():
                self._raster()
            p.drawImage(0,0,self.cache)
            p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
            coords = []
            for letter,index in zip(("A","B"),self.anchors):
                pt = C.QPointF(float(self.sx[index]),float(self.sy[index]))
                coords.append(pt)
                p.setPen(G.QPen(G.QColor("#192932"),4))
                p.drawEllipse(pt,5,5)
                p.setPen(G.QPen(G.QColor("#fff291"),2))
                p.drawEllipse(pt,5,5)
                p.drawText(pt+C.QPointF(7,-7),letter)
            if len(coords)==2:
                p.setPen(G.QPen(G.QColor("#fff291"),1.5,C.Qt.PenStyle.DashLine))
                p.drawLine(*coords)
            origin = C.QPointF(39,self.height()-35)
            for axis,column,color in zip("XYZ",self.axes().T,("#ffab8c","#95e2ab","#82bfff")):
                tip = origin + C.QPointF(22*column[0],-22*column[1])
                p.setPen(G.QPen(G.QColor(color),1.7))
                p.drawLine(origin,tip)
                p.drawText(tip+C.QPointF(2,1),axis)
            length = 10**np.floor(np.log10(80/self.scale))
            length *= 5 if 5*length*self.scale <= 90 else (2 if 2*length*self.scale<=90 else 1)
            end = C.QPointF(self.width()-14,self.height()-16)
            start = end-C.QPointF(length*self.scale,0)
            p.setPen(G.QPen(G.QColor("#e4edef"),2))
            p.drawLine(start,end)
            for pt in (start,end):
                p.drawLine(pt-C.QPointF(0,3),pt+C.QPointF(0,3))
            p.drawText(C.QRectF(end.x()-100,end.y()-24,100,19),C.Qt.AlignmentFlag.AlignRight,
                       f"{length*1000:g} mm")
        finally:
            p.end()

    def mousePressEvent(self,event):
        self.setFocus()
        self.button = event.button()
        self.press = self.last = event.position()
        self.moved = False

    def mouseMoveEvent(self,event):
        if self.last is None or self.xyz is None:
            return
        here = event.position()
        if not self.moved and (here-self.press).manhattanLength()<4:
            return
        self.moved = True
        delta = here-self.last
        self.last = here
        if self.button==C.Qt.MouseButton.LeftButton:
            self.azimuth -= delta.x()*.5
            self.elevation = np.clip(self.elevation+delta.y()*.5,-89,89)
        elif self.button==C.Qt.MouseButton.RightButton:
            self.pan += [delta.x(),delta.y()]
        self.invalidate()

    def mouseReleaseEvent(self,event):
        if self.press is not None and self.button==C.Qt.MouseButton.LeftButton and not self.moved and self.xyz is not None:
            if self.cache is None or self.cache.size()!=self.size():
                self._raster()
            pos = event.position().toPoint()
            if self.rect().contains(pos):
                index = int(self.visible[pos.y(),pos.x()])
                if index >= 0:
                    self.picked.emit(index)
        self.press = self.last = self.button = None

    def wheelEvent(self,event):
        if self.xyz is not None:
            self.zoom = np.clip(self.zoom * 1.2**(event.angleDelta().y()/120), .1, 24)
            self.invalidate()

    def keyPressEvent(self,event):
        if self.xyz is None:
            return super().keyPressEvent(event)
        key, K = event.key(), C.Qt.Key
        if key in (K.Key_Left,K.Key_Right):
            self.azimuth += 6 if key==K.Key_Right else -6
        elif key in (K.Key_Up,K.Key_Down):
            self.elevation = np.clip(self.elevation+(6 if key==K.Key_Up else -6),-89,89)
        elif key in (K.Key_Plus,K.Key_Equal,K.Key_Minus):
            self.zoom = np.clip(self.zoom*(1/1.2 if key==K.Key_Minus else 1.2),.1,24)
        elif key==K.Key_Home:
            self.home()
            return
        else:
            return super().keyPressEvent(event)
        self.invalidate()


class PointCloudWindow(W.QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.setWindowTitle("RGB-D 点云")
        self.resize(710,550)
        outer = W.QVBoxLayout(self)
        self.source = W.QLabel()
        self.source.setWordWrap(True)
        self.source.setTextFormat(C.Qt.TextFormat.PlainText)
        outer.addWidget(self.source)
        row = W.QHBoxLayout()
        self.coords = W.QComboBox()
        self.coords.setAccessibleName("点云坐标系")
        self.coords.setObjectName("pointCloudCoordinates")
        self.coords.currentIndexChanged.connect(self.change_coords)
        row.addWidget(self.coords)
        home = W.QPushButton("复位视角")
        home.clicked.connect(lambda:self.view.home())
        row.addWidget(home)
        row.addStretch()
        export = W.QPushButton("导出 PLY…")
        export.setObjectName("pointCloudExport")
        export.clicked.connect(self.save)
        row.addWidget(export)
        outer.addLayout(row)
        self.view = CloudView()
        self.view.picked.connect(self.measure)
        outer.addWidget(self.view,1)
        self.readout = W.QLabel()
        self.readout.setWordWrap(True)
        self.readout.setTextInteractionFlags(C.Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.readout)
        self.help = W.QLabel(GESTURES)
        self.help.setWordWrap(True)
        outer.addWidget(self.help)
        self.hint_timer = C.QTimer(self,interval=6500,singleShot=True)
        self.hint_timer.timeout.connect(lambda:self.help.setText(GESTURES))

    def set_frame(self, frame, source):
        cloud = PointCloud.from_frame(frame)
        self.cloud = cloud
        self.view.anchors.clear()
        self.coords.blockSignals(True)
        self.coords.clear()
        if cloud.world is not None:
            self.coords.addItem("世界坐标","world")
        self.coords.addItem("相机坐标","camera")
        self.coords.blockSignals(False)
        w,h = cloud.size
        self.source.setText(f"{source}  ·  {frame.get('name','')}  ·  定格 {float(frame['time']):.3f} s\n"
                            f"{w} × {h} 像素  ·  每 {cloud.stride} 像素采样  ·  {len(cloud.pixels):,} 点")
        self.hint_timer.stop()
        self.help.setText(GESTURES)
        self.change_coords()
        self.view.setFocus()

    def change_coords(self,*_):
        self.view.set_data(self.cloud,self.coords.currentData())
        self.update_readout()

    def measure(self,index):
        if len(self.view.anchors)==2:
            self.view.anchors.clear()
        self.view.anchors.append(index)
        self.update_readout()
        self.view.update()

    def update_readout(self):
        pts = self.cloud.xyz(self.coords.currentData())
        fields = []
        for k, i in zip("AB",self.view.anchors):
            u,v = self.cloud.pixels[i]
            xyz = "  ".join(f"{n:.1f}" for n in pts[i]*1000)
            fields.append(f"{k}  像素 ({u}, {v})   XYZ  {xyz} mm")
        if len(self.view.anchors)==2:
            a,b = self.view.anchors
            fields.append(f"两点距离  {np.linalg.norm(pts[a]-pts[b])*1000:.2f} mm")
        if not fields:
            fields.append("世界 XYZ · Z 向上" if self.coords.currentData()=="world" else "相机 XYZ · 右、下、前")
        if self.cloud.world_note:
            fields.append(self.cloud.world_note)
        self.readout.setText("\n".join(fields))

    def save(self):
        name,_ = W.QFileDialog.getSaveFileName(self,"导出当前坐标系中的采样点","point-cloud.ply","彩色点云 (*.ply)")
        if name:
            try:
                self.cloud.export(name,self.coords.currentData())
                self.help.setText(f"已导出 {len(self.cloud.pixels):,} 个带 RGB 和源像素的采样点，坐标单位 m。")
            except OSError as exc:
                self.help.setText(f"导出失败 · {exc}")
            self.hint_timer.start()


def open_cloud(owner, frame, label):
    window = getattr(owner,"point_cloud",None)
    if window is None:
        window = owner.point_cloud = PointCloudWindow(owner)
    window.set_frame(frame,label)
    window.show()
    window.raise_()
    window.activateWindow()
    return window
