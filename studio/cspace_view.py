"""双轴构型图。调用方以 rad 传入关节量，控件只发出用户选点信号。"""
from collections import deque
from html import escape
from math import ceil, degrees, floor, isfinite, log10, radians

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .cspace_overlay_view import BLOCK_RGB, OVERLAP_RGB, grid_hits, grid_text, render_layers


INK="#26313e"
BLUE="#1264ad"
PLAN="#405784"
ALTERNATE="#815029"
TRACE="#328083"
ENCODER="#6929c4"
PREVIEW="#172f54"
BLOCKED="#b32d27"
CELL_COLORS=("#e2e6eb","#ffffff","#e7a398","#f0ce85")
CELL_NAMES=("未采样","自由采样","几何接触","从动轴越限")
RECENT_S=4.
GAP_S=.35


def pair(value):
    if value is None:
        return None
    x,y=map(float,value)
    if not (isfinite(x) and isfinite(y)):
        raise ValueError("关节坐标需要两个有限弧度值")
    return x,y


def pen(color,width=1.,style=C.Qt.PenStyle.SolidLine):
    return G.QPen(G.QColor(color),width,style)


def angle_ticks(low,high,intervals):
    start,end=degrees(low),degrees(high)
    raw=(end-start)/max(1,intervals)
    decade=10.**floor(log10(raw))
    step=next((v for v in (1,2,5,10) if v*decade>=raw),10)*decade
    inside=[round(i*step,9) for i in range(ceil(start/step),floor(end/step)+1)]
    # Prefer the true limits to a round number that would overlap their label.
    return [start,*(x for x in inside if start+.56*step<x<end-.56*step),end]


def format_deg(angle):
    return f"{angle:.3f}".rstrip("0").rstrip(".") if abs(angle)>=.0005 else "0"


class ConfigSpaceView(W.QWidget):
    picked=C.Signal(float,float)

    def __init__(self,parent=None):
        super().__init__(parent)
        self.names=self.limits=None
        self.feedback=self.target=self.preview=self.cursor=None
        self.encoder=None
        self.encoder_layer=False
        self.planned=()
        self.alternate=()
        self.alternate_label=""
        self.alternate_cursor=None
        self.recorded=()
        self.record_mode=False
        self.blocked_samples=()
        self.trace=deque(maxlen=360)
        self.last_time=None
        self.grid=None
        self.custom_layers=()
        self.flipped=(False,False)
        self.has_follower_limit=False
        self.setObjectName("configSpaceView")
        layout=W.QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(3)
        self.toolbar=toolbar=W.QHBoxLayout()
        toolbar.setContentsMargins(4,2,4,0)
        self.constraint=W.QComboBox()
        self.constraint.setObjectName("cspaceConstraint")
        self.constraint.setAccessibleName("构型图拖动约束")
        self.constraint.addItem("自由选点",-1)
        self.constraint.setToolTip("拖图仅预览。固定一轴时，该轴保持选点前的预览角或反馈角。")
        toolbar.addWidget(self.constraint)
        self.history=W.QCheckBox("近期轨迹")
        self.history.setObjectName("cspaceHistory")
        self.history.setToolTip("显示最近 4 仿真秒的实际关节反馈。采样中断时断开连线。")
        self.history.setChecked(True)
        toolbar.addWidget(self.history)
        toolbar.addStretch()
        layout.addLayout(toolbar)
        self.canvas=_Canvas(self)
        layout.addWidget(self.canvas,1)
        self.history.toggled.connect(self.clear_trace)
        self.constraint.currentIndexChanged.connect(self.canvas.cancel_drag)
        self.constraint.setEnabled(False)

    def set_flipped(self,axis,enabled):
        """只改变一根轴在画布上的方向，所有角度和采样仍按原顺序。"""
        if self.flipped[axis]==enabled:
            return
        self.flipped=tuple(bool(enabled) if i==axis else flag for i,flag in enumerate(self.flipped))
        canvas=self.canvas
        # 折线和受阻标记缓存的是屏幕坐标。位图保留原方向，绘制时一同镜像。
        canvas.plan_rect=canvas.record_rect=canvas.alternate_rect=canvas.blocked_rect=None
        canvas.cancel_drag()
        if self.names:
            canvas.describe_point(self.cursor or canvas.fixed_source())

    def configure(self,names,limits):
        labels=tuple(map(str,names))
        bounds=tuple(pair(limit) for limit in limits)
        if len(labels)!=2 or len(set(labels))!=2 or len(bounds)!=2 or any(not b or b[0]>=b[1] for b in bounds):
            raise ValueError("需要两根不同关节及各自递增的有限上下限")
        self.names,self.limits=labels,bounds
        self.feedback=self.target=self.preview=self.cursor=None
        self.set_encoder(None,False)
        self.planned=()
        self.set_alternate(None)
        self.set_blocked_samples(())
        self.clear_grid()
        self.set_custom_layers(())
        self.clear_trace()
        with C.QSignalBlocker(self.constraint):
            self.constraint.clear()
            self.constraint.addItem("自由选点",-1)
            for i,name in enumerate(labels):
                self.constraint.addItem(f"固定 {name}",i)
        self.constraint.setEnabled(True)
        self.canvas.cancel_drag()
        self.canvas.describe_point(None)

    def clear_trace(self):
        self.trace.clear()
        self.last_time=None
        self.canvas.update()

    def set_live(self,feedback,target=None,time_s=None):
        current,command=pair(feedback),pair(target)
        changed=(current,command)!=(self.feedback,self.target)
        self.feedback,self.target=current,command
        if time_s is not None:
            now=float(time_s)
            if not isfinite(now):
                raise ValueError("反馈时间必须有限")
            if self.last_time is not None and now<self.last_time:
                self.trace.clear()
                changed=True
            self.last_time=now
            if self.history.isChecked():
                sample=(now,current)
                if self.trace and self.trace[-1][0]==now:
                    if self.trace[-1]!=sample:
                        self.trace[-1]=sample
                        changed=True
                else:
                    self.trace.append(sample)
                    changed=True
                while self.trace and self.trace[0][0]<now-RECENT_S:
                    self.trace.popleft()
        if changed:
            self.canvas.update()

    def set_preview(self,point):
        value=pair(point)
        if self.preview!=value:
            self.preview=value
            self.canvas.update()

    def set_encoder(self,point,enabled):
        """独立的只读观测，不加入反馈轨迹或选点来源。"""
        observed=pair(point) if enabled else None
        if (observed,enabled)!=(self.encoder,self.encoder_layer):
            self.encoder,self.encoder_layer=observed,enabled
            self.canvas.update()

    def set_cursor(self,point):
        value=pair(point)
        self.canvas.key_point=None
        if self.cursor!=value:
            self.cursor=value
            if self.names:
                self.canvas.describe_point(value)
            self.canvas.update()

    def set_plan(self,points):
        self.planned=tuple(pair(p) for p in points) if points is not None else ()
        self.set_alternate(None)
        self.set_blocked_samples(())

    def set_alternate(self,points,label="另一条路线"):
        """比较路线采用 configure 的轴顺序和弧度。None 样本断开连线。"""
        path=tuple(pair(p) for p in points) if points is not None and not self.record_mode else ()
        if not any(q is not None for q in path):
            path=()
        label=(" ".join(str(label).split()) or "另一条路线") if path else ""
        changed=path!=self.alternate
        if changed or label!=self.alternate_label:
            if changed:
                self.alternate=path
                self.alternate_cursor=None
                self.canvas.alternate_path=self.canvas.alternate_rect=self.canvas.alternate_points=None
            self.alternate_label=label
            self.canvas.update()

    def set_alternate_cursor(self,point):
        """比较路线上的显示游标，不参与选点、反馈或驱动。"""
        value=pair(point) if self.alternate else None
        if value!=self.alternate_cursor:
            self.alternate_cursor=value
            self.canvas.update()

    def set_recorded(self,points):
        self.record_mode=True
        self.set_custom_layers(())
        self.set_alternate(None)
        self.constraint.hide()
        self.history.hide()
        self.history.setChecked(False)
        self.recorded=tuple(pair(q) for q in points)
        self.canvas.update()

    def set_blocked_samples(self,points):
        self.blocked_samples=tuple(pair(p) for p in points) if points is not None else ()
        self.canvas.blocked_rect=None
        self.canvas.update()

    def set_custom_layers(self,layers):
        """可见的脚本快照按绘制顺序传入。与物理采样的生命周期彼此独立。"""
        layers=() if self.record_mode else tuple(layers)
        if len(layers)==len(self.custom_layers) and all(a is b for a,b in zip(layers,self.custom_layers)):
            return
        self.custom_layers=layers
        self.canvas.custom_image=None
        self.canvas.fit_legend()
        self.canvas.update()

    def custom_text(self,q):
        return grid_text(self.custom_layers,q,self.names) if self.names and q is not None else ""

    def set_grid(self,j1_axis,j2_axis,values):
        axes=[np.asarray(a,dtype=float) for a in (j1_axis,j2_axis)]
        if any(a.ndim!=1 or len(a)<2 or not np.isfinite(a).all() or not (np.diff(a)>0).all() for a in axes):
            raise ValueError("网格两轴必须分别包含至少两个递增的有限采样角")
        z=np.asarray(values)
        if z.shape!=(len(axes[1]),len(axes[0])) or not np.isin(z,[-1,0,1,2]).all():
            raise ValueError("采样矩阵应以 J2 为行、J1 为列，状态为 −1、0、1 或 2")
        # Bound outer half-cells so part of a grid never silently fills the whole plot.
        edges=[np.r_[a[0]-(a[1]-a[0])*.5,(a[:-1]+a[1:])*.5,a[-1]+(a[-1]-a[-2])*.5] for a in axes]
        self.grid=(*edges,z.astype(np.int8,copy=True))
        self.has_follower_limit=bool(np.any(z==2))
        self.canvas.map_image=None
        self.canvas.custom_image=None
        self.canvas.update()

    def clear_grid(self):
        self.grid=None
        self.has_follower_limit=False
        self.canvas.map_image=None
        self.canvas.custom_image=None
        self.canvas.update()


class _Canvas(W.QWidget):
    def __init__(self,view):
        super().__init__(view)
        self.view=view
        self.anchor=None
        self.dragging=False
        self.drag_rect=None
        self.last_pick=None
        self.key_point=None
        self.map_image=None
        self.custom_image=None
        self.plan_source=self.plan_rect=self.plan_path=None
        self.alternate_path=self.alternate_rect=self.alternate_points=None
        self.blocked_rect=None
        self.blocked_path=None
        self.blocked_marks=0
        self.setObjectName("cspacePlot")
        self.setAccessibleName("关节构型图，横轴为第一关节，纵轴为第二关节")
        self.setFocusPolicy(C.Qt.StrongFocus)
        self.setMinimumSize(230,176)
        self.setSizePolicy(W.QSizePolicy.Policy.Expanding,W.QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setCursor(C.Qt.CursorShape.CrossCursor)

    def cancel_drag(self):
        self.anchor=self.last_pick=self.key_point=None
        self.dragging=False
        self.drag_rect=None
        self.update()

    def hideEvent(self,event):
        self.cancel_drag()
        super().hideEvent(event)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if self.view.custom_layers and event.oldSize().width()!=self.width():
            self.fit_legend()

    def fit_legend(self):
        minimum=176
        if self.view.custom_layers:
            # 在窄停靠栏里给换行后的图例留足高度，避免图例把有效选点区挤成一条线。
            _,labels=self.legend(reserve=True)
            minimum=max(minimum,labels+3*self.fontMetrics().height()+96)
        if self.minimumHeight()!=minimum:
            self.setMinimumHeight(minimum)

    def legend_items(self):
        v=self.view
        items=[("feedback","反馈"),("target","目标")]
        if v.encoder is not None:
            items.append(("encoder","编码器"))
        if v.preview is not None:
            items.append(("preview","预览"))
        if v.planned:
            items.append(("plan","原录目标" if v.record_mode else "计划"))
        if v.alternate:
            items.append(("alternate",v.alternate_label))
        if v.recorded:
            items.append(("trace","原录反馈"))
        if v.blocked_samples:
            items.append(("blocked","受阻采样"))
        if v.cursor is not None:
            items.append(("cursor","游标"))
        if v.history.isChecked():
            items.append(("trace","轨迹"))
        if v.record_mode:
            return items
        if v.grid is None:
            items.append((-1,"未采样"))
        else:
            items.extend((i,CELL_NAMES[i+1]) for i in (-1,0,1))
            if v.has_follower_limit:
                items.append((2,CELL_NAMES[3]))
        return items

    def legend(self,*,reserve=False):
        items=[]
        x,y=5,0
        fm=self.fontMetrics()
        entries=self.legend_items()
        if reserve and not self.view.record_mode:
            entries=[("feedback","反馈"),("target","目标"),("preview","预览"),("plan","计划"),("blocked","受阻采样"),
                     ("cursor","游标"),("trace","轨迹"),(-1,"未采样"),(0,"自由采样"),(1,"几何接触")]
            if self.view.has_follower_limit:
                entries.append((2,CELL_NAMES[3]))
            if self.view.alternate:
                entries.insert(4,("alternate",self.view.alternate_label))
            if self.view.encoder_layer:
                entries.insert(2,("encoder","编码器"))
        if self.view.custom_layers:
            grid=any(layer.kind=="grid" for layer in self.view.custom_layers)
            if grid:
                entries.append(("custom_grid","脚本投影"))
            if any(layer.kind!="grid" for layer in self.view.custom_layers):
                entries.append(("custom_marks","脚本点线"))
        for code,label in entries:
            if code=="alternate":
                label=fm.elidedText(label,C.Qt.ElideRight,max(20,self.width()-42))
            width=20+fm.horizontalAdvance(label)+11
            if x>5 and x+width>self.width()-4:
                x,y=5,y+fm.height()+2
            items.append((code,label,x,y))
            x+=width
        return items,y+fm.height()+3

    def plot_rect(self):
        fm=self.fontMetrics()
        left=8+max([fm.horizontalAdvance(format_deg(degrees(v))) for v in self.view.limits[1]]
                   +[fm.horizontalAdvance("−180")])
        top=fm.height()+6
        # A newly selected point adds a legend key. Reserving its row keeps the
        # displayed angle under the mouse unchanged throughout a small-window drag.
        _,legend_h=self.legend(reserve=True)
        ends=max(fm.horizontalAdvance(format_deg(degrees(v))) for v in self.view.limits[0])
        right=self.width()-max(16,4+ends//2)
        bottom=self.height()-legend_h-2*fm.height()-9
        return C.QRectF(left,top,max(1,right-left),max(1,bottom-top))

    def oriented(self,x,y):
        # 归一化坐标的镜像是自身的逆变换，鼠标和绘制共用。
        fx,fy=self.view.flipped
        return (1.-x if fx else x),(1.-y if fy else y)

    def pixel(self,q,rect=None):
        r=self.plot_rect() if rect is None else rect
        (x0,x1),(y0,y1)=self.view.limits
        x,y=self.oriented((q[0]-x0)/(x1-x0),(q[1]-y0)/(y1-y0))
        return C.QPointF(r.left()+x*r.width(),r.bottom()-y*r.height())

    def angles(self,pos,rect):
        (x0,x1),(y0,y1)=self.view.limits
        x=min(1.,max(0.,(pos.x()-rect.left())/rect.width()))
        y=min(1.,max(0.,(rect.bottom()-pos.y())/rect.height()))
        x,y=self.oriented(x,y)
        return max(x0,min(x1,x0+x*(x1-x0))),max(y0,min(y1,y0+y*(y1-y0)))

    def fixed_source(self):
        return self.anchor or self.view.preview or self.view.feedback or self.view.target

    def choose(self,pos):
        if self.drag_rect is None:
            q=list(self.angles(pos,self.plot_rect()))
        else:
            q=list(self.angles(self.mapToGlobal(pos),self.drag_rect))
        axis=self.view.constraint.currentData()
        if axis in (0,1):
            q[axis]=self.anchor[axis]
        hit=next(grid_hits(self.view.custom_layers,q),None)
        if hit is not None:
            layer,index=hit
            for k,value in enumerate(layer.point(*index)):
                if k!=axis:
                    q[k]=value
        self.pick(tuple(q))

    def pick(self,selected):
        if selected!=self.last_pick:
            self.last_pick=selected
            self.view.set_preview(selected)
            self.describe_point(selected)
            self.view.picked.emit(*selected)

    def describe_point(self,q):
        v=self.view
        a,b=v.names
        use="查找最接近的原录采样" if v.record_mode else "只预览。固定一轴时仅能调整另一轴"
        keys=f"左右键调整 {a}，上下键调整 {b}。每次 1°，按住 Shift 每次 0.1°。{use}。"
        if v.flipped[0]:
            keys+=f"{a} 向左增大。"
        if v.flipped[1]:
            keys+=f"{b} 向下增大。"
        self.setToolTip(keys)
        vals=[f"{n} {degrees(x):.2f}°" for n,x in zip(v.names,q or ())]
        coords=vals or [a,b]
        # Windows UI Automation exposes the widget's Name even when a provider omits HelpText.
        self.setAccessibleName(f"关节构型图，横轴 {coords[0]}，纵轴 {coords[1]}。方向键 1°，Shift 加方向键 0.1°")
        self.setAccessibleDescription(keys+"　".join(vals))

    def keyPressEvent(self,event):
        dirs={C.Qt.Key_Left:(0,-1),C.Qt.Key_Right:(0,1),C.Qt.Key_Down:(1,-1),C.Qt.Key_Up:(1,1)}
        mod=event.modifiers()
        v=self.view
        origin=self.key_point or v.cursor or v.preview or v.feedback or v.target
        if (not origin or not v.limits or self.dragging or event.key() not in dirs or
                mod not in (C.Qt.NoModifier,C.Qt.ShiftModifier)):
            return super().keyPressEvent(event)
        event.accept()
        axis,sign=dirs[event.key()]
        if axis==v.constraint.currentData():
            return
        if v.flipped[axis]:
            sign=-sign
        q=list(origin)
        q[axis]+=sign*radians(.1 if mod==C.Qt.ShiftModifier else 1.)
        selected=tuple(max(lo,min(hi,val)) for val,(lo,hi) in zip(q,v.limits))
        if selected!=origin:
            self.key_point=selected
            self.last_pick=None
            self.pick(selected)

    def focusOutEvent(self,event):
        self.key_point=None
        super().focusOutEvent(event)

    def focusInEvent(self,event):
        if self.view.names:
            self.describe_point(self.view.cursor or self.fixed_source())
        super().focusInEvent(event)

    def mousePressEvent(self,event):
        if event.button()==C.Qt.LeftButton and self.view.limits:
            r=self.plot_rect()
            if r.contains(event.position()):
                # 方块及区域读数可能在按下和松开之间换行，导致视图高度和位置改变。
                # 以按下时的屏幕坐标换算，避免静止的鼠标在松开时选到相邻构型。
                if self.view.custom_layers:
                    self.drag_rect=r.translated(self.mapToGlobal(C.QPointF()))
                self.anchor=self.fixed_source() or self.angles(event.position(),r)
                self.last_pick=None
                self.dragging=True
                self.choose(event.position())
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self,event):
        if self.dragging:
            self.choose(event.position())
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self,event):
        if self.dragging and event.button()==C.Qt.LeftButton:
            self.choose(event.position())
            self.cancel_drag()
            return
        super().mouseReleaseEvent(event)

    def event(self,event):
        if event.type()==C.QEvent.Type.UngrabMouse and self.dragging:
            self.cancel_drag()
        if event.type()==C.QEvent.Type.ToolTip and self.view.limits:
            r=self.plot_rect()
            if r.contains(event.pos()):
                q=self.angles(event.pos(),r)
                name=self.view.names
                detail=f"{name[0]} {degrees(q[0]):.2f}°   {name[1]} {degrees(q[1]):.2f}°"
                custom=self.view.custom_text(q)
                if custom:
                    detail=custom
                    layer,index=next(grid_hits(self.view.custom_layers,q))
                    q=layer.point(*index)
                state=-1
                if self.view.grid is not None:
                    x,y,z=self.view.grid
                    col,row=np.searchsorted(x,q[0],side="right")-1,np.searchsorted(y,q[1],side="right")-1
                    if 0<=row<z.shape[0] and 0<=col<z.shape[1]:
                        state=int(z[row,col])
                text=detail+"\n最近碰撞图采样 · "+CELL_NAMES[state+1]
                W.QToolTip.showText(event.globalPos(),"<qt>"+escape(text).replace("\n","<br>")+"</qt>",self)
                return True
        return super().event(event)

    def grid_samples(self,w,h):
        x,y,z=self.view.grid
        (xmin,xmax),(ymin,ymax)=self.view.limits
        cols=np.searchsorted(x,xmin+(np.arange(w)+.5)*(xmax-xmin)/w,side="right")-1
        rows=np.searchsorted(y,ymax-(np.arange(h)+.5)*(ymax-ymin)/h,side="right")-1
        image=z[rows.clip(0,len(y)-2)[:,None],cols.clip(0,len(x)-2)]
        image[(rows<0)|(rows>=len(y)-1),:]=-1
        image[:,(cols<0)|(cols>=len(x)-1)]=-1
        return image

    def grid_image(self,r):
        w,h=max(1,round(r.width())),max(1,round(r.height()))
        if self.map_image is not None and self.map_image.size()==C.QSize(w,h):
            return self.map_image
        image=self.grid_samples(w,h)
        palette=np.array([G.QColor(c).getRgb()[:3] for c in CELL_COLORS],dtype=np.uint8)
        rgb=palette[image+1]
        rgb[(image==-1)&((np.arange(w)[None,:]+np.arange(h)[:,None])%9==0)]=[197,204,211]
        self.map_image=G.QImage(rgb.data,w,h,rgb.strides[0],G.QImage.Format_RGB888).copy()
        return self.map_image

    def symbol(self,p,code,pt):
        x,y=pt.x(),pt.y()
        p.setBrush(C.Qt.NoBrush)
        if isinstance(code,int):
            p.setPen(pen("#707b86"))
            p.setBrush(G.QColor(CELL_COLORS[code+1]))
            p.drawRect(C.QRectF(x-6,y-4,12,8))
            if code==-1:
                p.drawLine(C.QPointF(x-3,y+3),C.QPointF(x+3,y-3))
        elif code=="custom_grid":
            for i,rgb in enumerate((*BLOCK_RGB.values(),OVERLAP_RGB)):
                p.fillRect(C.QRectF(x-8+i*4,y-4,4,8),G.QColor(*rgb))
        elif code=="custom_marks":
            layer=next(layer for layer in reversed(self.view.custom_layers) if layer.kind!="grid")
            for color,width in ((G.QColor(INK),4.),(G.QColor.fromRgbF(*layer.rgb),2.)):
                p.setPen(G.QPen(color,width))
                p.drawLine(C.QPointF(x-6,y+2),C.QPointF(x+6,y-2))
        elif code in ("plan","trace"):
            p.setPen(pen(PLAN if code=="plan" else TRACE,2,C.Qt.SolidLine if code=="plan" else C.Qt.DashLine))
            p.drawLine(C.QPointF(x-7,y),C.QPointF(x+7,y))
        elif code in ("alternate","alternate_cursor"):
            # Inverted triangle distinguishes the comparison cursor from the encoder's upright one.
            legend=code=="alternate"
            radius=3.5 if legend else 8.
            if legend:
                p.setPen(pen(ALTERNATE,1.8,C.Qt.DashLine))
                p.drawLine(C.QPointF(x-8,y),C.QPointF(x+8,y))
            triangle=G.QPolygonF([C.QPointF(x-radius,y-.65*radius),C.QPointF(x+radius,y-.65*radius),
                                   C.QPointF(x,y+radius)])
            for color,width in (("#ffffff",3.),(ALTERNATE,1.7)):
                p.setPen(pen(color,width))
                p.drawPolygon(triangle)
        elif code=="feedback":
            p.setPen(pen("#ffffff",1.5))
            p.setBrush(G.QColor(BLUE))
            p.drawEllipse(pt,4.8,4.8)
        elif code=="encoder":
            shape=G.QPolygonF([C.QPointF(x,y-8),C.QPointF(x+7,y+5),C.QPointF(x-7,y+5)])
            for color,width in (("#ffffff",3.8),(ENCODER,2.)):
                p.setPen(pen(color,width))
                p.drawPolygon(shape)
        elif code=="target":
            for color,width in (("#ffffff",4.5),(INK,1.8)):
                p.setPen(pen(color,width))
                p.drawLine(C.QPointF(x-6,y),C.QPointF(x+6,y))
                p.drawLine(C.QPointF(x,y-6),C.QPointF(x,y+6))
        elif code=="preview":
            p.setPen(pen(PREVIEW,1.8))
            p.drawPolygon(G.QPolygonF([C.QPointF(x,y-7),C.QPointF(x+7,y),C.QPointF(x,y+7),C.QPointF(x-7,y)]))
        elif code=="blocked":
            p.setPen(pen(BLOCKED,1.8))
            p.drawLine(C.QPointF(x-3,y-3),C.QPointF(x+3,y+3))
            p.drawLine(C.QPointF(x-3,y+3),C.QPointF(x+3,y-3))
        else:
            p.setPen(pen("#2f465e",1.6))
            p.drawRect(C.QRectF(x-5.5,y-5.5,11.,11.))

    def paintEvent(self,event):
        p=G.QPainter(self)
        try:
            self.draw(p)
            if self.hasFocus():
                p.setPen(G.QPen(self.palette().highlight(),2,C.Qt.DashLine))
                p.setBrush(C.Qt.NoBrush)
                p.drawRect(self.rect().adjusted(1,1,-2,-2))
        finally:
            p.end()

    def blocked_overlay(self,r):
        if self.blocked_rect==r:
            return self.blocked_path
        # Keep actual sample locations. Joining successive blocked samples could mark
        # an untested or free part of the route as a collision.
        buckets={}
        for q in self.view.blocked_samples:
            if q is None:
                continue
            pt=self.pixel(q,r)
            if r.contains(pt):
                cell=(int((pt.x()-r.left())/8),int((pt.y()-r.top())/8))
                buckets.setdefault(cell,pt)
        locations=list(buckets.values())
        if len(locations)>96:
            locations=[locations[i] for i in np.linspace(0,len(locations)-1,96,dtype=int)]
        path=G.QPainterPath()
        for pt in locations:
            x,y=pt.x(),pt.y()
            path.moveTo(x-3.1,y-3.1)
            path.lineTo(x+3.1,y+3.1)
            path.moveTo(x-3.1,y+3.1)
            path.lineTo(x+3.1,y-3.1)
        self.blocked_marks=len(locations)
        self.blocked_rect,self.blocked_path=r,path
        return path

    def draw(self,p):
        v=self.view
        p.fillRect(self.rect(),G.QColor("#f7f8fa"))
        p.setPen(pen(INK))
        if not v.limits or not v.isEnabled():
            p.drawText(self.rect(),C.Qt.AlignCenter,"请选择两根旋转关节")
            return
        r=self.plot_rect()
        fm=self.fontMetrics()
        fx,fy=v.flipped
        p.save()
        if fx or fy:
            p.translate(r.center())
            p.scale(-1 if fx else 1,-1 if fy else 1)
            p.translate(-r.center())
        if v.grid is not None:
            p.drawImage(r,self.grid_image(r))
        else:
            p.fillRect(r,G.QColor("#ffffff" if v.record_mode else CELL_COLORS[0]))
        if v.custom_layers:
            w,h=max(1,round(r.width())),max(1,round(r.height()))
            if self.custom_image is None or self.custom_image.size()!=C.QSize(w,h):
                blocked=self.grid_samples(w,h)>0 if v.grid is not None else None
                self.custom_image=render_layers(v.custom_layers,v.limits,w,h,blocked)
            p.drawImage(r,self.custom_image)
        p.restore()
        h=fm.height()
        xname,yname=v.names
        if fx:
            xname="← "+xname
        if fy:
            yname="↓ "+yname
        p.setPen(pen(INK))
        p.drawText(C.QRectF(5,0,self.width()-8,h+2),C.Qt.AlignLeft|C.Qt.AlignVCenter,f"{yname} (°)")
        p.drawText(C.QRectF(r.left(),r.bottom()+h+2,r.width(),h+3),C.Qt.AlignCenter,f"{xname} (°)")
        (x0,x1),(y0,y1)=v.limits
        for tick in angle_ticks(x0,x1,max(2,r.width()//65)):
            x=self.pixel((radians(tick),y0),r).x()
            p.setPen(pen("#ccd3da",1.,C.Qt.DotLine))
            p.drawLine(C.QPointF(x,r.top()),C.QPointF(x,r.bottom()))
            p.setPen(pen(INK))
            label=format_deg(tick)
            w=fm.horizontalAdvance(label)+4
            p.drawText(C.QRectF(x-w/2,r.bottom()+1,w,h+2),C.Qt.AlignCenter,label)
        for tick in angle_ticks(y0,y1,max(2,r.height()//42)):
            y=self.pixel((x0,radians(tick)),r).y()
            p.setPen(pen("#ccd3da",1.,C.Qt.DotLine))
            p.drawLine(C.QPointF(r.left(),y),C.QPointF(r.right(),y))
            p.setPen(pen(INK))
            # 左下角的横、纵轴端点都可能是带符号的长数字，错开两行刻度。
            label_top=min(y-h/2,r.bottom()-h)
            p.drawText(C.QRectF(1,label_top,r.left()-5,h),C.Qt.AlignRight|C.Qt.AlignVCenter,format_deg(tick))
        p.setPen(pen("#7f8993"))
        p.setBrush(C.Qt.NoBrush)
        p.drawRect(r)
        p.save()
        p.setClipRect(r.adjusted(-1,-1,1,1))
        p.setRenderHint(G.QPainter.Antialiasing)
        axis=v.constraint.currentData()
        anchor=self.fixed_source()
        if axis in (0,1) and anchor is not None:
            pt=self.pixel(anchor,r)
            p.setPen(pen("#556575",1.2,C.Qt.DashDotLine))
            if axis==0:
                p.drawLine(C.QPointF(pt.x(),r.top()),C.QPointF(pt.x(),r.bottom()))
            else:
                p.drawLine(C.QPointF(r.left(),pt.y()),C.QPointF(r.right(),pt.y()))
        def line_path(points):
            path=G.QPainterPath()
            continuous=False
            for q in points:
                if q is None:
                    continuous=False
                else:
                    pt=self.pixel(q,r)
                    if continuous:
                        path.lineTo(pt)
                    else:
                        path.moveTo(pt)
                    continuous=True
            return path
        if v.history.isChecked() and v.trace:
            seq=[]
            prior=None
            for stamp,q in v.trace:
                if prior is not None and stamp-prior>GAP_S:
                    seq.append(None)
                seq.append(q)
                prior=stamp
            p.setPen(pen(TRACE,1.9,C.Qt.DashLine))
            p.drawPath(line_path(seq))
        if v.planned:
            if v.planned is not self.plan_source or r!=self.plan_rect:
                self.plan_source,self.plan_rect=v.planned,r
                self.plan_path=line_path(v.planned)
            p.setPen(pen(PLAN,1.9))
            p.drawPath(self.plan_path)
            if len(v.planned)<=32:
                p.setPen(pen(PLAN,1.1))
                p.setBrush(G.QColor("white"))
                for q in v.planned:
                    if q is not None:
                        p.drawEllipse(self.pixel(q,r),2.5,2.5)
        if v.recorded:
            if (getattr(self,"record_source",None) is not v.recorded or
                    getattr(self,"record_rect",None)!=r):
                self.record_source,self.record_rect=v.recorded,r
                self.record_path=line_path(v.recorded)
            p.setPen(pen(TRACE,2.1,C.Qt.DashLine))
            p.drawPath(self.record_path)
        if v.alternate:
            if r!=self.alternate_rect:
                self.alternate_path=line_path(v.alternate)
                self.alternate_rect=r
                # A single valid sample between gaps has no line segment; keep its actual position.
                self.alternate_points=G.QPolygonF([self.pixel(q,r) for i,q in enumerate(v.alternate)
                    if q is not None and (i==0 or v.alternate[i-1] is None)
                    and (i+1==len(v.alternate) or v.alternate[i+1] is None)])
            p.setBrush(C.Qt.NoBrush)
            p.setPen(pen(ALTERNATE,2.,C.Qt.DashLine))
            p.drawPath(self.alternate_path)
            if not self.alternate_points.isEmpty():
                p.drawPoints(self.alternate_points)
        if v.blocked_samples:
            marks=self.blocked_overlay(r)
            p.setBrush(C.Qt.NoBrush)
            for color,width in (("#ffffff",3.6),(BLOCKED,1.7)):
                p.setPen(pen(color,width))
                p.drawPath(marks)
        if v.encoder is not None and v.feedback is not None:
            p.setPen(pen(ENCODER,1.25,C.Qt.DashLine))
            p.drawLine(self.pixel(v.feedback,r),self.pixel(v.encoder,r))
        for code,q in (("alternate_cursor",v.alternate_cursor),("feedback",v.feedback),("preview",v.preview),
                       ("cursor",v.cursor),("target",v.target),
                       ("encoder",v.encoder)):
            if q is not None:
                self.symbol(p,code,self.pixel(q,r))
        p.restore()
        items,legend_h=self.legend()
        p.setRenderHint(G.QPainter.Antialiasing)
        for code,label,x,y in items:
            y+=self.height()-legend_h
            self.symbol(p,code,C.QPointF(x+8,y+h/2))
            p.setPen(pen(INK))
            p.drawText(C.QRectF(x+18,y,self.width()-x-18,h),C.Qt.AlignVCenter|C.Qt.AlignLeft,label)
