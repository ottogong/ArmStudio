"""本地鼠标/键盘共用的归一化手柄输入；鼠标只在按住摇杆中心期间使能。"""
from dataclasses import dataclass
from math import hypot

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .gamepad import PadState


@dataclass
class LocalState(PadState):
    pointer: bool = False


class KeyboardPad(W.QWidget):
    released = C.Signal()
    keys = {"LX": (Qt.Key_A, Qt.Key_D), "LY": (Qt.Key_S, Qt.Key_W),
            "RX": (Qt.Key_Left, Qt.Key_Right), "RY": (Qt.Key_Down, Qt.Key_Up),
            "RT-LT": (Qt.Key_Q, Qt.Key_E)}
    pairs = (("LX","LY"),("RX","RY"))

    def __init__(self):
        super().__init__()
        self.setObjectName("screenSticks")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumSize(224,131)
        self.setSizePolicy(W.QSizePolicy.Policy.Expanding,W.QSizePolicy.Policy.Fixed)
        self.pressed = set()
        self.drag = None
        self.xy = (0.,0.)
        self.deadzone = .15
        self.setAccessibleName("屏幕双摇杆，也可使用键盘")
        self.setToolTip("按住中心圆点拖动，松开即回中。键盘可用空格配合 A/D、S/W、方向键和 Q/E。")

    def sizeHint(self):
        return C.QSize(410,140)

    def geometry_for(self,index):
        radius=min((self.height()-55)/2,self.width()/4-12)
        return C.QPointF(self.width()*(.25+.5*index),self.height()/2),max(12.,radius)

    def state(self):
        axes={a:float((pos in self.pressed)-(neg in self.pressed))
              for a,(neg,pos) in self.keys.items()}
        if self.drag is not None:
            axes.update(zip(self.pairs[self.drag],self.xy))
            return LocalState(axes,True,True)
        return LocalState(axes,Qt.Key_Space in self.pressed)

    def clear_state(self,notify=True):
        had_input=bool(self.pressed or self.drag is not None)
        self.pressed.clear()
        self.drag=None
        self.xy=(0.,0.)
        self.update()
        if had_input and notify:
            self.released.emit()

    def mousePressEvent(self,event):
        if event.button()!=Qt.LeftButton:
            return super().mousePressEvent(event)
        for index in range(2):
            center,r=self.geometry_for(index)
            delta=event.position()-center
            if hypot(delta.x(),delta.y())<=max(12.,r*.28):
                self.setFocus(Qt.MouseFocusReason)
                self.clear_state()
                self.drag=index
                self.update()
                event.accept()
                return
        event.accept()

    def mouseMoveEvent(self,event):
        if self.drag is None:
            return super().mouseMoveEvent(event)
        if not event.buttons() & Qt.LeftButton:
            self.clear_state()
            return
        center,r=self.geometry_for(self.drag)
        d=event.position()-center
        scale=max(r,hypot(d.x(),d.y()))
        self.xy=(d.x()/scale,-d.y()/scale)
        self.update()
        event.accept()

    def mouseReleaseEvent(self,event):
        if event.button()==Qt.LeftButton and self.drag is not None:
            self.clear_state()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self,event):
        # Two clicks do not latch the enable signal or start a drag away from center.
        self.clear_state()
        event.accept()

    def keyPressEvent(self,event):
        if event.key()==Qt.Key_Space or any(event.key() in pair for pair in self.keys.values()):
            if self.drag is None and not event.isAutoRepeat():
                self.pressed.add(event.key())
                self.update()
            event.accept()
        elif event.key()==Qt.Key_Escape and self.drag is not None:
            self.clear_state()
            event.accept()
        else:
            super().keyPressEvent(event)

    def keyReleaseEvent(self,event):
        if event.key() in self.pressed:
            if not event.isAutoRepeat():
                self.pressed.discard(event.key())
                self.update()
            event.accept()
        else:
            super().keyReleaseEvent(event)

    def focusOutEvent(self,event):
        self.clear_state()
        super().focusOutEvent(event)

    def event(self,event):
        if event.type() in (C.QEvent.Type.UngrabMouse,C.QEvent.Type.Hide) and getattr(self,"drag",None) is not None:
            self.clear_state()
        return super().event(event)

    def paintEvent(self,event):
        p=G.QPainter(self)
        p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        border=G.QColor("#005eb8" if self.hasFocus() else "#b3b6ba")
        p.setPen(G.QPen(border,1.4))
        p.setBrush(G.QColor("#f7f7f7"))
        p.drawRoundedRect(C.QRectF(self.rect()).adjusted(1,1,-1,-1),2,2)
        state=self.state()
        for i,(horizontal,vertical) in enumerate(self.pairs):
            center,r=self.geometry_for(i)
            x,y=state.axes[horizontal],state.axes[vertical]
            cell=C.QRectF(i*self.width()/2,2,self.width()/2,23)
            p.setPen(G.QColor("#25364c"))
            p.drawText(cell,Qt.AlignCenter,("左摇杆" if i==0 else "右摇杆")+f"   {horizontal} / {vertical}")
            p.setPen(G.QPen(G.QColor("#8593a4"),1.2))
            p.setBrush(G.QColor("#e4e9ef"))
            p.drawEllipse(center,r,r)
            p.setPen(G.QPen(G.QColor("#b1baca"),1))
            p.drawLine(center-C.QPointF(r,0),center+C.QPointF(r,0))
            p.drawLine(center-C.QPointF(0,r),center+C.QPointF(0,r))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(center,r*self.deadzone,r*self.deadzone)
            length=max(1.,hypot(x,y))
            head=center+C.QPointF(x*r/length,-y*r/length)
            active=state.enable and (self.drag==i or x or y)
            p.setPen(G.QPen(G.QColor("#034888" if active else "#526780"),2))
            p.drawLine(center,head)
            p.setBrush(G.QColor("#1365b7" if active else "#ffffff"))
            p.drawEllipse(head,9,9)
            p.setPen(G.QColor("#25364c"))
            p.drawText(cell.translated(0,self.height()-28),Qt.AlignCenter,f"{x:+.2f}    {y:+.2f}")
