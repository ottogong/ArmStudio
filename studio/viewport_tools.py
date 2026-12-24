"""三维主视口与回放共用的相机视角、平滑过渡和模型表面测量。"""
import json
from math import exp, isfinite, log
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .project import atomic_write
from .interface_resources import caption


ANGLES = {"俯视 XY": (90., -90.), "正视 XZ": (90., 0.), "右视 YZ": (180., 0.),
          "后视 XZ": (270., 0.), "左视 YZ": (0., 0.), "仰视 XY": (90., 90.),
          "等轴视图": (315., -35.2644)}


class ViewTools:
    def __init__(self, viewport):
        self.view = viewport
        self.store = self.frame = None
        self.points = []
        self.segment = None
        self.text = ""
        self.phase = C.QVariantAnimation(viewport)
        self.phase.setDuration(280)
        self.phase.setEasingCurve(C.QEasingCurve.Type.InOutCubic)
        self.phase.setStartValue(0.)
        self.phase.setEndValue(1.)
        self.phase.valueChanged.connect(self._animate)
        self.orig = self.dest = None
        self.button = W.QToolButton(viewport)
        self.button.setObjectName("viewOptions")
        self.button.setStyleSheet("QToolButton#viewOptions { background: #293545; color: #f3f7f8;"
                                  " border: 1px solid #738197; border-radius: 1px; padding: 3px 13px 3px 7px; }"
                                  "QToolButton#viewOptions:hover { background: #3d5066; }")
        self.button.setText("视角")
        self.button.setToolTip("标准视角、保存视图和两点测距")
        self.button.setPopupMode(W.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = W.QMenu(viewport)
        self.button.setMenu(self.menu)
        self.menu.aboutToShow.connect(self._populate)
        self.button.move(9,9)
        self.button.adjustSize()
        self.measuring = False

    def snapshot(self):
        v = self.view
        return [v.azimuth,v.elevation,v.distance,*v.center]

    def reset(self):
        self.phase.stop()
        self.frame = None
        self.clear()
        self.measure(False)

    def bind(self, root):
        self.reset()
        self.store = Path(root)/"ui"/"views.json"

    def _views(self):
        if self.store is None or not self.store.is_file():
            return {}
        values = json.loads(self.store.read_text(encoding="utf-8-sig"))
        if not isinstance(values,dict) or not all(isinstance(k,str) and self.valid(v) for k,v in values.items()):
            raise ValueError("工程视角文件中的相机参数无效")
        return values

    @staticmethod
    def valid(values):
        return (isinstance(values,(list,tuple)) and len(values)==6 and
                all(type(x) in (int,float) and isfinite(x) for x in values)
                and .015<=values[2]<=1000 and -90<=values[1]<=90)

    def label(self, source):
        parent = self.view
        while parent and not parent.property("uiLanguage"):
            parent = parent.parentWidget()
        return caption(source, parent.property("uiLanguage") if parent else "zh")

    def retranslate(self):
        self.button.setText(self.label("测距 ▾" if self.measuring else "视角"))
        self.button.adjustSize()

    def _populate(self):
        menu = self.menu
        menu.clear()
        for name, (az,el) in ANGLES.items():
            menu.addAction(self.label(name),lambda _=False,a=az,b=el:self.move([a,b,*self.snapshot()[2:]]))
        menu.addSeparator()
        measure = menu.addAction(self.label("表面两点测距"))
        measure.setObjectName("surfaceRuler")
        measure.setCheckable(True)
        measure.setChecked(self.measuring)
        measure.setEnabled(self.frame is not None and getattr(self.frame,"measure_allowed",True))
        if self.frame is not None and not getattr(self.frame,"measure_allowed",True):
            measure.setToolTip("装配合拢到 0% 后可测真实尺寸")
        measure.toggled.connect(self.measure)
        if self.points:
            menu.addAction(self.label("清除测点"),self.clear)
        if self.store is None:
            return
        menu.addSeparator()
        try:
            saved = self._views()
        except (OSError,ValueError) as exc:
            menu.addAction(str(exc)).setEnabled(False)
            return
        if saved:
            submenu = menu.addMenu(self.label("工程视角"))
            for name, values in saved.items():
                submenu.addAction(name,lambda _=False,v=values:self.move(v))
        menu.addAction(self.label("保存当前视角…"),self._name_view)

    def _name_view(self):
        # Keep the camera the user chose while the native text dialog runs its own event loop.
        self.phase.stop()
        camera = self.snapshot()
        name,ok = W.QInputDialog.getText(self.view, "保存工程视角", "视角名称")
        if not ok or not name.strip():
            return
        try:
            saved = self._views()
            name = name.strip()
            if name in saved:
                self._note("已有同名视角，请使用新名称。")
                return
            saved[name] = camera
            atomic_write(self.store,(json.dumps(saved,ensure_ascii=False,indent=2)+"\n").encode("utf8"))
            self._note(f"已保存工程视角 · {name}")
        except (OSError,ValueError) as exc:
            self._note(str(exc))

    def move(self, values):
        if not self.valid(values):
            return
        self.view.navigated.emit()
        self.phase.stop()
        self.orig,self.dest = self.snapshot(),list(values)
        self.phase.start()

    def _animate(self, fraction):
        if self.dest is None:
            return
        start,end = self.orig,self.dest
        az = (end[0]-start[0]+180)%360-180
        v = self.view
        v.azimuth = (start[0]+fraction*az)%360
        v.elevation = start[1]+fraction*(end[1]-start[1])
        v.distance = exp(log(start[2])*(1-fraction) + log(end[2])*fraction)
        v.center = [a+fraction*(b-a) for a,b in zip(start[3:],end[3:])]
        v.dirty = True

    def clear(self):
        self.points = []
        self.segment = None
        self.text = ""
        self.view.update()

    def _note(self, msg):
        win = self.view.window()
        if isinstance(win,W.QMainWindow):
            win.statusBar().showMessage(msg,6000)

    def measure(self, enabled):
        self.measuring = bool(enabled)
        self.clear()
        self.view.setCursor(C.Qt.CursorShape.CrossCursor if enabled else C.Qt.CursorShape.ArrowCursor)
        self.button.setText(self.label("测距 ▾" if enabled else "视角"))
        self.button.adjustSize()
        if enabled:
            self.text = "点选两个模型表面点"

    def pick(self, pos, focus=False):
        frame = self.frame
        if frame is None:
            return
        p = frame.hit(pos.x()/max(1,self.view.width()),pos.y()/max(1,self.view.height()))
        if p is None:
            self._note("该位置没有可见的模型表面")
            return
        if focus:
            self.move([*self.snapshot()[:3],*map(float,frame.world(p))])
            return
        if len(self.points)==2:
            self.clear()
        self.points.append(p)
        self._update_measure()
        self.view.update()

    def rendered(self, engine, collision):
        if not hasattr(engine,"pick_frame"):
            self.reset()
            return
        previous = self.frame
        self.frame = engine.pick_frame(previous, collision)
        if previous is not None and previous is not self.frame:
            self.clear()
        self._update_measure()

    def _update_measure(self):
        if not self.points:
            return
        world = [self.frame.world(p) for p in self.points]
        self.segment = [self.frame.project(p) for p in world]
        if len(world)==1:
            x, y, z = world[0] * 1000
            self.text = f"A  {self.points[0].geom_name}　世界 XYZ  {x:.2f}, {y:.2f}, {z:.2f} mm　·　请点选 B"
            return
        dx,dy,dz = (world[1]-world[0])*1000
        length = (dx*dx+dy*dy+dz*dz)**.5
        midpoint = (world[0] + world[1]) / 2
        x, y, z = midpoint * 1000
        self.text = (f"距离  {length:.2f} mm     ΔX {dx:+.2f}    ΔY {dy:+.2f}    ΔZ {dz:+.2f} mm\n"
                     f"两点中点 · 世界 XYZ  {x:.2f}, {y:.2f}, {z:.2f} mm")

    def paint(self, painter):
        if not self.measuring:
            return
        w,h = self.view.width(),self.view.height()
        painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        pts = [None if uv is None else C.QPointF(uv[0]*w,uv[1]*h) for uv in self.segment or []]
        if len(pts)==2 and all(p is not None for p in pts):
            painter.setPen(G.QPen(G.QColor("#152c38"),4))
            painter.drawLine(*pts)
            painter.setPen(G.QPen(G.QColor("#ffdb87"),2))
            painter.drawLine(*pts)
        for label,point in zip("AB",pts):
            if point is not None:
                painter.setPen(G.QPen(G.QColor("#213944"),2))
                painter.setBrush(G.QColor("#ffdb87"))
                painter.drawEllipse(point,4.5,4.5)
                painter.setPen(G.QColor("white"))
                painter.drawText(point+C.QPointF(7,-5),label)
        if self.text:
            bounds = C.QRect(10,h-70,max(1,w-20),62)
            flags = C.Qt.AlignmentFlag.AlignCenter | C.Qt.TextFlag.TextWordWrap
            box = painter.fontMetrics().boundingRect(bounds,int(flags),self.text).adjusted(-8,-4,8,4)
            painter.setPen(C.Qt.PenStyle.NoPen)
            painter.setBrush(G.QColor(19,39,50,225))
            painter.drawRoundedRect(box,4,4)
            painter.setPen(G.QColor("#fff3ce"))
            painter.drawText(box,flags,self.text)
