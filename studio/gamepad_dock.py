"""独立窗口、停靠栏和布局区域共用一个手柄窗口与输入状态。"""
from math import degrees
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from shiboken6 import isValid


class JointMeters(W.QWidget):
    """一根实线和一根游标分别标出仿真反馈与命令，按各轴的实际限位归一化。"""
    def __init__(self):
        super().__init__()
        self.setObjectName("jointMeters")
        self.setAccessibleName("手柄关节行程、目标与仿真驱动力矩")
        self.setToolTip("黑色表示仿真关节位置，蓝色指针表示输入目标。力矩和速度均为仿真值。")
        self.setSizePolicy(W.QSizePolicy.Policy.Expanding,W.QSizePolicy.Policy.Fixed)
        self.rows = []
        self.line = max(18, self.fontMetrics().height()+2)
        self.step = self.line*3+20

    def refresh(self, joints, names):
        rows = [(n, joints[n]) for n in dict.fromkeys(names)
                if n in joints and joints[n]["target"] is not None]
        if rows != self.rows:
            self.rows = rows
            self.setFixedHeight((self.line+12+self.step*len(rows)) if rows else 0)
            self.update()

    def paintEvent(self, event):
        if not self.rows:
            return
        p = G.QPainter(self)
        a = C.Qt.AlignmentFlag
        width, line = self.width(), self.line
        p.fillRect(self.rect(), G.QColor("#ffffff"))
        def text(y, s, right=False, color="#202124", space=None):
            p.setPen(G.QColor(color))
            usable = width-16 if space is None else space
            label = p.fontMetrics().elidedText(s,C.Qt.TextElideMode.ElideRight,usable)
            p.drawText(C.QRect(width-8-usable if right else 8, y, usable, line),
                       a.AlignVCenter | (a.AlignRight if right else a.AlignLeft),label)
        p.fillRect(0,0,width,line+8,G.QColor("#e3e5e8"))
        text(4,"关节行程")
        text(4,"反馈   /   目标", True)
        for i,(n,j) in enumerate(self.rows):
            y = line+13+i*self.step
            rot = j["kind"]=="hinge"
            unit = "°" if rot else " mm"
            scale = degrees(1.) if rot else 1e3
            lo, hi = j["minimum"], j["maximum"]
            def position(value):
                x = (value-lo)/max(1e-12,hi-lo)
                return 9+round(min(1.,max(0.,x))*(width-18))
            v,t = (position(j[key]) for key in ("value","target"))
            near = min(t-9,width-9-t) <= (width-18)*.03
            accent = "#8c4d00" if near else "#104f8f"
            col = max(40, width//3)
            text(y,n,space=col)
            text(y, f"{j['value']*scale:.1f}   /   {j['target']*scale:.1f}{unit}",True,accent,width-col-16)
            track = y+line+7
            p.fillRect(9,track,width-18,4,G.QColor("#cfd5dd"))
            p.fillRect(9,track,v-9,4,G.QColor("#647283"))
            p.fillRect(v-1,track-2,3,8,G.QColor("#1c2738"))
            p.setPen(C.Qt.PenStyle.NoPen)
            p.setBrush(G.QColor(accent))
            p.drawPolygon(G.QPolygon([C.QPoint(t-5,track-6),C.QPoint(t+5,track-6),C.QPoint(t,track+1)]))
            text(track+5,f"{lo*scale:g}{unit}", False, "#5b5d61", (width-16)//2)
            text(track+5,f"{hi*scale:g}{unit}", True, "#5b5d61", (width-16)//2)
            info = f"{j['velocity']*scale:+.1f}{unit}/s"
            drive = j.get("drive")
            if drive:
                info += f"     {drive['joint_effort']:+.2f} {drive['unit']}"
                if drive.get("actuator_edge") or drive.get("joint_edge"):
                    info += "   限幅"
            text(track+5+line,info,False,"#394b5f")
            p.fillRect(8,y+self.step-3,width-16,1,G.QColor("#d9d9d9"))


class GamepadDock(W.QDockWidget):
    def __init__(self, host):
        super().__init__("手柄控制", host)
        self.host = host
        self.setObjectName("controllerPanel")
        self.setFeatures(W.QDockWidget.DockWidgetFeature.DockWidgetMovable |
                         W.QDockWidget.DockWidgetFeature.DockWidgetClosable)
        self.setAllowedAreas(C.Qt.DockWidgetArea.RightDockWidgetArea |
                             C.Qt.DockWidgetArea.LeftDockWidgetArea)
        self._region = None
        scroll = W.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(W.QFrame.Shape.NoFrame)
        scroll.setMinimumSize(260, 158)
        self.setWidget(scroll)
        host.addDockWidget(C.Qt.DockWidgetArea.RightDockWidgetArea, self)
        self.hide()

    @property
    def scroll(self):
        if self._region is not None and isValid(self._region):
            return self._region
        return self.widget()

    def contains(self, pad):
        return pad is not None and self.scroll.widget() is pad

    def in_region(self, pad):
        return self.scroll is not self.widget() and self.contains(pad)

    def _move(self, pad, target):
        current = self.scroll
        if current is target and self.contains(pad):
            return
        # QScrollArea.setWidget 会销毁旧子部件，迁移前必须先取出并核对目标容器。
        if target.widget() is not None or (current.widget() is not None and not self.contains(pad)):
            raise RuntimeError("手柄面板已被占用，请先关闭原面板")
        pad.release_control()
        if not pad.embedded:
            if pad.isMinimized():
                pad.setWindowState(C.Qt.WindowState.WindowNoState)
            pad.floating_size = pad.size()
        pad.hide()
        if self.contains(pad):
            current.takeWidget()
        self._region = None if target is self.widget() else target
        pad.setParent(target.viewport(), C.Qt.WindowType.Widget)
        if not pad.embedded:
            pad.embedded_mode(True)
        target.setWidget(pad)
        target.verticalScrollBar().setValue(0)
        target.horizontalScrollBar().setValue(0)
        C.QTimer.singleShot(0, self, self.fit_panel)
        self.host.viewport.dirty = True

    def attach_region(self, pad, container):
        """借用区域的滚动容器。工作区负责区域的显示、隐藏和回收。"""
        container.setWidgetResizable(True)
        self._move(pad, container)
        self.hide()
        pad.show()

    def attach(self, pad):
        self._move(pad, self.widget())
        self.show()
        pad.show()
        self.host.resizeDocks([self], [min(360, max(278,self.host.width()//4))], C.Qt.Orientation.Horizontal)
        self.host.activateWindow()
        self.raise_()

    def fit_panel(self):
        pad = self.scroll.widget()
        if pad is not None:
            # A QDialog can still have its old floating layout on the first show.
            pad.layout().invalidate()
            pad.layout().setGeometry(pad.rect())
            pad.updateGeometry()

    def take(self):
        pad = self.scroll.takeWidget()
        self._region = None
        self.hide()
        if pad is not None:
            pad.hide()
            pad.setParent(self.host, C.Qt.WindowType.Window)
        return pad

    def detach(self):
        pad = self.take()
        if pad is not None:
            pad.release_control()
            pad.embedded_mode(False)
            pad.resize(pad.floating_size)
            pad.show()
            pad.raise_()
            pad.activateWindow()
            self.host.viewport.dirty = True

    def closeEvent(self, event):
        # 原生停靠栏的关闭按钮只管理自己，不能关闭正在布局里使用的手柄。
        pad = self.widget().widget()
        if pad is not None and not pad.close():
            event.ignore()
            return
        super().closeEvent(event)
