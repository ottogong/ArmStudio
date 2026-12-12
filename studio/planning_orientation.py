"""路径试算使用的世界朝向输入与工具坐标轴投影。"""
from math import radians

import mujoco as mj
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W


class Orientation(W.QWidget):
    changed=C.Signal()

    def __init__(self):
        super().__init__()
        layout=W.QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        form=W.QFormLayout()
        self.quat=W.QLineEdit("1, 0, 0, 0")
        self.quat.setObjectName("planningWorldQuat")
        self.quat.setToolTip("工具在世界坐标中的朝向，四元数顺序 w, x, y, z。")
        form.addRow("世界 wxyz",self.quat)
        layout.addLayout(form)
        row=W.QHBoxLayout()
        self.axis=W.QComboBox()
        self.axis.addItems(["绕世界 X","绕世界 Y","绕世界 Z"])
        self.angle=W.QDoubleSpinBox()
        self.angle.setRange(-180,180)
        self.angle.setDecimals(2)
        self.angle.setValue(10)
        self.angle.setSuffix(" °")
        self.apply=W.QPushButton("转动目标")
        self.apply.setToolTip("绕所选固定世界轴叠加旋转，保持目标位置。")
        for widget in (self.axis,self.angle,self.apply):
            row.addWidget(widget)
        layout.addLayout(row)
        self.quat.textChanged.connect(self._edited)
        self.apply.clicked.connect(self.rotate)

    def _edited(self):
        try:
            self.value()
            valid=True
        except ValueError:
            valid=False
        self.apply.setEnabled(valid)
        self.changed.emit()

    def value(self):
        fields=self.quat.text().replace("，"," ").replace(","," ").split()
        try:
            q=np.array([float(v) for v in fields])
        except ValueError:
            q=np.array([])
        if q.shape!=(4,) or not np.isfinite(q).all() or not np.any(q):
            raise ValueError("请填写有效的世界四元数 w, x, y, z，例如 1, 0, 0, 0。")
        # Scale first to accept equivalent very large or very small finite values.
        q/=np.max(np.abs(q))
        return q/np.linalg.norm(q)

    def set_value(self,q):
        self.quat.setText(", ".join(f"{v:.12g}" for v in q))

    def rotate(self):
        delta,out=np.empty(4),np.empty(4)
        axis=np.eye(3)[self.axis.currentIndex()]
        mj.mju_axisAngle2Quat(delta,axis,radians(self.angle.value()))
        mj.mju_mulQuat(out,delta,self.value())
        self.set_value(out)


def draw_axes(p,right,initial,target):
    """Compare both orientations in one fixed oblique view, even at a stationary target."""
    panel=C.QRectF(right-186,45,174,103)
    p.save()
    p.setPen(G.QColor("#9da5b0"))
    p.setBrush(G.QColor("#f6f6f6"))
    p.drawRoundedRect(panel,4,4)
    projection=np.array([[.70710678,.70710678,0.],[-.40824829,.40824829,-.81649658]])
    for i,(label,quat) in enumerate((("冻结朝向",initial),("目标朝向",target))):
        origin=C.QPointF(panel.left()+40+85*i,panel.top()+51)
        mat=np.empty(9)
        mj.mju_quat2Mat(mat,np.asarray(quat))
        # Paint rearward axes first to keep the visible labels and tips readable.
        axes=mat.reshape(3,3).T
        for j in np.argsort(axes@np.cross(*projection)):
            color=("#98342e","#266745","#244b82")[j]
            dx,dy=26*(projection@axes[j])
            end=origin+C.QPointF(dx,dy)
            p.setPen(G.QPen(G.QColor(color),2))
            p.drawLine(origin,end)
            if abs(dx)+abs(dy)>6:
                p.drawText(end+C.QPointF(1,-2),"XYZ"[j])
        p.setPen(G.QColor("#252a30"))
        p.drawText(C.QRectF(origin.x()-40,panel.bottom()-25,80,22),C.Qt.AlignmentFlag.AlignCenter,label)
    p.restore()
