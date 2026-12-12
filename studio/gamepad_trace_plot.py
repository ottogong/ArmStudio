"""Small dock-only plot. The parent gives it the existing flexible spacer, never a layout minimum."""
from collections import deque
from bisect import bisect_left
from math import degrees, isfinite

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W


WINDOW = 4.
GAP = .3
BLUE = "#0f62fe"
INK = "#262626"


class JointTrace(W.QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("gamepadJointTrace")
        self.setAccessibleName("仿真关节最近四秒目标、反馈、跟踪偏差和速度")
        self.setToolTip("最近 4 个仿真秒的界面采样。黑色虚线为采到的目标，蓝实线为仿真反馈。"
                        "偏差 = 目标 − 反馈。悬停在线图上可读最近样本。隐藏、收起或复位后重新采样。")
        self.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Ignored)
        self.enabled = W.QCheckBox("曲线",self)
        self.enabled.setObjectName("traceEnabled")
        self.enabled.setChecked(True)
        self.enabled.setToolTip("只在停靠面板有足够高度时采样。取消勾选可收起并清空记录。")
        self.axis,self.mode = W.QComboBox(self),W.QComboBox(self)
        self.axis.setObjectName("traceJoint")
        self.axis.setAccessibleName("查看关节")
        self.mode.setObjectName("traceSignal")
        self.mode.setAccessibleName("曲线信号")
        self.mode.addItems(["目标 / 反馈","跟踪偏差","反馈速度"])
        self.mode.setToolTip("偏差 = 目标 − 仿真反馈。速度读取仿真关节速度。")
        self.points = deque(maxlen=640)
        self.key = None
        self.enough = False
        self.paused = False
        self.enabled.toggled.connect(self.arrange)
        self.axis.currentIndexChanged.connect(lambda _:self.update())
        self.mode.currentIndexChanged.connect(lambda _:self.update())
        self.header = max(self.mode.sizeHint().height(),self.enabled.sizeHint().height())

    def resizeEvent(self,event):
        self.arrange()

    def arrange(self):
        w = self.width()
        toggle = self.enabled.sizeHint().width()+6
        mode = self.mode.sizeHint().width()+5
        self.enough = self.height()>=self.header+44 and w>=toggle+mode+58
        self.enabled.setVisible(self.enough)
        draw = self.enough and self.enabled.isChecked()
        self.axis.setVisible(draw)
        self.mode.setVisible(draw)
        if not draw:
            self.clear()
        if self.enough:
            self.enabled.setGeometry(5,0,toggle,self.header)
            self.axis.setGeometry(toggle+6,0,w-mode-toggle-13,self.header)
            self.mode.setGeometry(w-mode-3,0,mode,self.header)
        self.update()

    def hideEvent(self,event):
        self.clear()
        super().hideEvent(event)

    def eventFilter(self,host,event):
        if (event.type()==C.QEvent.Type.Hide or
                event.type()==C.QEvent.Type.WindowStateChange and host.isMinimized()):
            self.clear()
        return False

    def clear(self):
        self.points.clear()
        self.key = None

    def nearest(self,t):
        if not self.points:
            return None
        times = [row[0] for row in self.points]
        i = bisect_left(times,t)
        if t<times[0]-.012 or t>times[-1]+.012:
            return None
        if 0<i<len(times) and times[i]-times[i-1]>GAP and times[i-1]+.012<t<times[i]-.012:
            return None
        return min((self.points[j] for j in (i-1,i) if 0<=j<len(times)),key=lambda row:abs(row[0]-t))

    def event(self,event):
        if event.type()==C.QEvent.Type.ToolTip and self.points and self.axis.currentText():
            x = event.pos().x()
            if 45<=x<=self.width()-5 and event.pos().y()>self.header+15:
                t = self.points[-1][0]+WINDOW*(x-(self.width()-5))/max(1,self.width()-50)
                row = self.nearest(t)
                text = "此处没有界面采样"
                if row:
                    stamp,axes = row
                    goal,actual,speed,unit = axes[self.axis.currentText()]
                    text = (f"仿真 {stamp:.3f} s\n目标 {goal:.3f}{unit}    反馈 {actual:.3f}{unit}\n"
                            f"偏差 {goal-actual:+.3f}{unit}    速度 {speed:+.2f}{unit}/s")
                W.QToolTip.showText(event.globalPos(),text,self)
                return True
        return super().event(event)

    def observe(self,session,state):
        """One point per displayed simulation time. The ring is also bounded at slow speeds."""
        if not self.enough or not self.enabled.isChecked() or not self.isVisible():
            return
        now = state["time"]
        if self.paused!=(session.status!="running"):
            self.paused = session.status!="running"
            self.update()
        key = (session,session.engine,session.reset_generation)
        joints = state["joints"]
        if self.key!=key or self.points and now<self.points[-1][0]:
            self.clear()
            self.key = key
            prior = self.axis.currentText()
            with C.QSignalBlocker(self.axis):
                self.axis.clear()
                self.names = tuple(n for n,j in joints.items() if j["target"] is not None)
                self.axis.addItems(self.names)
                self.axis.setCurrentIndex(max(0,self.axis.findText(prior)))
            self.update()
        if not self.names:
            return
        row = {}
        for name in self.names:
            j = joints[name]
            scale = degrees(1.) if j["kind"]=="hinge" else 1000.
            row[name] = (j["target"]*scale,j["value"]*scale,j["velocity"]*scale,
                         "°" if j["kind"]=="hinge" else " mm")
        if self.points and self.points[-1][0]==now:
            if row==self.points[-1][1]:
                return
            self.points.pop()
        while self.points and now-self.points[0][0]>WINDOW+1e-9:
            self.points.popleft()
        self.points.append((now,row))
        self.update()

    def paintEvent(self,event):
        if not self.enough or self.window().isMinimized():
            return
        w,h = self.width(),self.height()
        p = G.QPainter(self)
        p.fillRect(0,0,w,self.header,G.QColor("#e3e5e8"))
        if not self.enabled.isChecked():
            return
        p.fillRect(0,self.header,w,h-self.header,G.QColor("white"))
        compact = h-self.header<74
        line = self.fontMetrics().height()+3
        if compact:
            font = p.font()
            font.setPixelSize(11)
            p.setFont(font)
            line = 16
        name,mode = self.axis.currentText(),self.mode.currentIndex()
        if not self.points or not name:
            p.setPen(G.QColor("#525252"))
            p.drawText(6,self.header+line,"等待仿真反馈")
            return
        latest = self.points[-1][0]
        rows = [(t,*values[name][:3]) for t,values in self.points]
        target,value,velocity,unit = self.points[-1][1][name]
        if not all(isfinite(v) for row in rows for v in row):
            p.setPen(G.QColor("#9f3123"))
            p.drawText(6,self.header+line,"仿真反馈包含无效值")
            return
        left,top,right = 45,self.header+line+1,w-5
        scale_visible = h-top>=64
        bottom = h-(line+1 if scale_visible else (2 if compact else 4))
        a = C.Qt.AlignmentFlag
        def label(x,y,width,text,right_align=False,ink=INK):
            p.setPen(G.QColor(ink))
            p.drawText(C.QRect(x,y,width,line),a.AlignVCenter|(a.AlignRight if right_align else a.AlignLeft),
                       p.fontMetrics().elidedText(text,C.Qt.TextElideMode.ElideRight,width))
        y = self.header
        if mode==0:
            channels = [(2,BLUE,False),(1,INK,True)]
            for x,text,style,color in ((5,"目标",C.Qt.DashLine,INK),(56,"反馈",C.Qt.SolidLine,BLUE)):
                p.setPen(G.QPen(G.QColor(color),2,style))
                p.drawLine(x,y+line//2,x+16,y+line//2)
                label(x+20,y,32,text,ink=color)
            suffix = "4 s 暂停" if self.paused else "4 s"
            label(109,y,w-114,f"差 {target-value:+.2f}{unit}   {suffix}",True)
            values = [v for row in rows for v in row[1:3]]
            mid = (max(values)+min(values))*.5
            span = max(.05,(max(values)-min(values))*.55)
        else:
            index = 1 if mode==1 else 3
            channels = [(index,BLUE,False)]
            if mode==1:
                rows = [(t,goal-feedback) for t,goal,feedback,_ in rows]
                label(5,y,w-10,f"目标 − 反馈   {target-value:+.3f}{unit}     4 s")
            else:
                label(5,y,w-10,f"仿真速度   {velocity:+.2f}{unit}/s     4 s")
            mid = 0.
            span = max(.05,1.1*max(abs(row[index]) for row in rows))
        for i in range(5):
            p.setPen(G.QColor("#e0e0e0"))
            x = round(left+(right-left)*i/4)
            p.drawLine(x,top,x,bottom)
        for fraction in (0.,.5,1.):
            p.setPen(G.QColor("#a8a8a8" if fraction==.5 and mode else "#e0e0e0"))
            y = round(top+(bottom-top)*fraction)
            p.drawLine(left,y,right,y)
        for v,y in ((mid+span,top-2),(mid-span,bottom-line+2)):
            precision = 2 if span<.6 else 1
            text = f"{v:.{precision}f}"
            if p.fontMetrics().horizontalAdvance(text)>left-5:
                text = f"{v:.0f}"
            label(1,y,left-5,text,True,"#525252")
        if scale_visible:
            label(left,bottom,right-left,"−4 s",ink="#525252")
            label(left,bottom,right-left,f"仿真 {latest:.3f} s",True,"#525252")
        p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        for index,ink,dash in channels:
            p.setPen(G.QPen(G.QColor(ink),1.6 if dash else 2.4,C.Qt.DashLine if dash else C.Qt.SolidLine))
            path = G.QPainterPath()
            prior = prior_y = None
            for row in rows:
                x = right+(row[0]-latest)/WINDOW*(right-left)
                y = (top+bottom)*.5-(row[index]-mid)*(bottom-top)/2/span
                if prior is None or row[0]-prior>GAP:
                    path.moveTo(x,y)
                else:
                    if dash:
                        path.lineTo(x,prior_y)
                    path.lineTo(x,y)
                prior,prior_y = row[0],y
            p.drawPath(path)
            p.drawEllipse(C.QPointF(x,y),1.7,1.7)
