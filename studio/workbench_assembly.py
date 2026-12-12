"""模型菜单中的独立装配观察窗口。"""
from collections import Counter

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .assembly_view import AssemblyView
from .ui_widgets import Viewport


BODY_NAMES = {"mount":"固定桌夹", "first_link":"第一连杆", "tool_link":"第二连杆与夹爪",
              "base":"基座", "upper":"上臂", "forearm":"小臂", "wrist":"腕部",
              "right":"右指", "left":"左指","__studio_mount":"安装座"}
GROUP_NAMES = {"drive":"驱动件","gear":"传动件","frame":"结构件","steel":"金属件",
               "pcb":"电路板","finger":"指爪","riser":"垫片"}
USER = C.Qt.ItemDataRole.UserRole
CHECK = C.Qt.CheckState


class AssemblyViewport(Viewport):
    picked = C.Signal(int)

    def mouseReleaseEvent(self,event):
        click = (event.button()==C.Qt.MouseButton.LeftButton and not self.tools.measuring
                 and self.anchor is not None and (self.press_pos-event.position()).manhattanLength()<W.QApplication.startDragDistance())
        super().mouseReleaseEvent(event)
        if click and self.tools.frame is not None:
            p = event.position()
            hit = self.tools.frame.hit(p.x()/self.width(),p.y()/self.height())
            if hit is not None:
                self.picked.emit(hit.geom_id)


class AssemblyWindow(W.QMainWindow):
    def __init__(self,host):
        super().__init__(host)
        self.setWindowTitle(f"模型观察 · {host.project.data['name']}")
        self.viewer = AssemblyView(host.session.engine)
        self.animation = C.QVariantAnimation(self)
        self.animation.setEasingCurve(C.QEasingCurve.Type.InOutCubic)
        self.animation.valueChanged.connect(lambda value:self.slider.setValue(round(value)))
        self.finish_at = 100
        self.geom_items = {}
        self.body_items = {}
        self.selected = ()
        self.matches = None
        self.failed = False
        self.first_show = True
        available = self.screen().availableGeometry()
        self.resize(min(1060,available.width()-25),min(735,available.height()-65))
        body = W.QWidget()
        self.setCentralWidget(body)
        layout = W.QVBoxLayout(body)
        self.split = W.QSplitter()
        self.split.setChildrenCollapsible(False)
        layout.addWidget(self.split,1)
        side = W.QWidget()
        left = W.QVBoxLayout(side)
        left.setContentsMargins(2,2,3,2)
        self.search = W.QLineEdit()
        self.search.setObjectName("assemblySearch")
        self.search.setPlaceholderText("搜索刚体、网格或原始零件名")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        self.search.returnPressed.connect(self.choose_match)
        search_row = W.QHBoxLayout()
        search_row.addWidget(self.search,1)
        self.sources_button = self.button("来源…","assemblySourceList",self.show_sources)
        self.sources_button.hide()
        search_row.addWidget(self.sources_button)
        left.addLayout(search_row)
        self.tree = W.QTreeWidget()
        self.tree.setObjectName("assemblyTree")
        self.tree.setHeaderLabels(["装配外观","显示"])
        self.tree.setIndentation(14)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0,W.QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1,W.QHeaderView.ResizeMode.ResizeToContents)
        left.addWidget(self.tree,2)
        self.parts_title = W.QLabel("来源部件")
        left.addWidget(self.parts_title)
        self.parts = W.QListWidget()
        self.parts.setObjectName("assemblySources")
        self.parts.setMinimumHeight(30)
        left.addWidget(self.parts,1)
        self.split.addWidget(side)

        right = W.QWidget()
        box = W.QVBoxLayout(right)
        box.setContentsMargins(3,2,2,2)
        top = W.QHBoxLayout()
        self.isolate = self.button("隔离所选","assemblyIsolate",self.only)
        self.locate = self.button("定位所选","assemblyFocus",self.focus)
        self.restore = self.button("显示全部","assemblyShowAll",self.show_all)
        self.home = self.button("取景","assemblyFit",lambda:self.fit())
        for b in (self.isolate,self.locate,self.restore,self.home): top.addWidget(b)
        top.addStretch()
        box.addLayout(top)
        self.viewport = AssemblyViewport()
        self.viewport.setObjectName("assemblyViewport")
        self.viewport.azimuth,self.viewport.elevation=305.,-27.
        self.viewport.picked.connect(self.picked)
        box.addWidget(self.viewport,1)
        self.measure = W.QLabel()
        self.measure.setTextFormat(C.Qt.TextFormat.PlainText)
        self.measure.setWordWrap(True)
        self.measure.setObjectName("assemblyReadout")
        box.addWidget(self.measure)
        row = W.QHBoxLayout()
        self.level = W.QComboBox()
        self.level.setObjectName("assemblyLevel")
        self.level.addItems(["按刚体展开","按外观几何展开"])
        self.level.currentIndexChanged.connect(self.level_changed)
        row.addWidget(self.level)
        self.slider = W.QSlider(C.Qt.Orientation.Horizontal)
        self.slider.setObjectName("assemblyExplode")
        self.slider.setAccessibleName("分解比例")
        self.slider.setRange(0,100)
        self.slider.sliderPressed.connect(self.animation.stop)
        self.slider.valueChanged.connect(self.explode)
        row.addWidget(self.slider,1)
        self.percent = W.QLabel("0%")
        self.percent.setMinimumWidth(37)
        row.addWidget(self.percent)
        self.play = self.button("展开","assemblyAnimate",self.animate)
        self.zero = self.button("合拢","assemblyZero",self.collapse)
        row.addWidget(self.play)
        row.addWidget(self.zero)
        box.addLayout(row)
        self.split.addWidget(right)
        self.split.setStretchFactor(1,1)
        self.split.setSizes([276,720])
        self.summary = W.QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self._build_tree()
        self.tree.currentItemChanged.connect(self.select)
        self.tree.itemChanged.connect(self.toggle)
        self.timer=C.QTimer(self,interval=35)
        self.timer.timeout.connect(self.draw)
        self.info()
        self.fit()
        self.timer.start()

    def button(self,text,name,fn):
        b = W.QPushButton(text)
        b.setObjectName(name)
        b.clicked.connect(lambda _:fn())
        return b

    def _build_tree(self):
        v=self.viewer
        for b,ids in v.by_body.items():
            raw=v.model.body(b).name or f"body {b}"
            known=any(v.mesh_info.get(g,("",{}))[1] for g in ids)
            name=BODY_NAMES.get(raw,"刚体") if known else "刚体"
            parent=W.QTreeWidgetItem(self.tree,[f"{name} · {raw}",""])
            parent.setData(0,USER,("body",b))
            self.body_items[b]=parent
            for g in ids:
                geom=v.geom_name(g)
                file,parts=v.mesh_info.get(g,("",{}))
                key=geom.removesuffix("_visual").split("_")[-1]
                generic="外观几何" if not file else "外观网格"
                desc=GROUP_NAMES.get(key,"")
                if not desc and len(parts)==1: desc=next(iter(parts))
                if not desc and parts: desc=f"{sum(parts.values())} 件合并"
                label=f"{desc or generic} · {geom}"
                item=W.QTreeWidgetItem(parent,[label,""])
                item.setData(0,USER,("geom",g))
                item.setToolTip(0,"\n".join([label,file,*parts.keys()]).strip())
                item.setData(0,USER+1," ".join([raw,name,label,file,*parts]).casefold())
                self.geom_items[g]=item
            parent.setExpanded(len(v.by_body)<=3 or b==next(iter(v.by_body)))
        self.refresh_checks()

    def ids(self,item):
        if item is None:
            return ()
        typ,index=item.data(0,USER)
        return tuple(self.viewer.by_body[index]) if typ=="body" else (index,)

    def filter(self,text):
        terms=text.split()
        count=0
        for b,parent in self.body_items.items():
            any_match=False
            for g in self.viewer.by_body[b]:
                item=self.geom_items[g]
                match=all(t.casefold() in item.data(0,USER+1) for t in terms)
                item.setHidden(not match)
                any_match |= match
                count+=int(match)
            parent.setHidden(not any_match)
            if terms and any_match: parent.setExpanded(True)
        self.matches=count if terms else None
        current=self.tree.currentItem()
        if current is not None and current.isHidden():
            self.tree.setCurrentItem(None)
        self.info()

    def choose_match(self):
        first=next((item for item in self.geom_items.values() if not item.isHidden()),None)
        if first is not None:
            self.tree.setCurrentItem(first)

    def picked(self,g):
        item=self.geom_items.get(g)
        if item is not None:
            if item.isHidden(): self.search.clear()
            item.parent().setExpanded(True)
            self.tree.setCurrentItem(item)
            self.tree.scrollToItem(item)

    def refresh_checks(self):
        with C.QSignalBlocker(self.tree):
            for g,item in self.geom_items.items():
                item.setCheckState(1,CHECK.Checked if g in self.viewer.visible else CHECK.Unchecked)
            for b,item in self.body_items.items():
                ids=self.viewer.by_body[b]
                count=sum(g in self.viewer.visible for g in ids)
                item.setCheckState(1,CHECK.Checked if count==len(ids) else CHECK.PartiallyChecked if count else CHECK.Unchecked)

    def toggle(self,item,col):
        if col==1:
            ids=set(self.ids(item))
            on=item.checkState(1)!=CHECK.Unchecked
            self.visibility(self.viewer.visible|ids if on else self.viewer.visible-ids)

    def visibility(self,ids):
        self.viewer.set_visible(ids)
        self.viewport.tools.clear()
        self.viewport.dirty=True
        self.refresh_checks()
        self.info()

    def only(self):
        if self.selected:
            self.visibility(self.selected)
            self.fit()

    def focus(self):
        if self.selected:
            if not set(self.selected)<=self.viewer.visible:
                self.visibility(self.viewer.visible|set(self.selected))
            self.fit(self.selected)

    def show_all(self):
        self.visibility(self.viewer.ids)
        self.fit()

    def select(self,current,_previous):
        self.selected=self.ids(current)
        self.viewer.selected=set(self.selected)
        self.viewport.dirty=True
        names=Counter()
        for g in self.selected:
            names.update(self.viewer.mesh_info.get(g,("",{}))[1])
        self.parts.clear()
        count=sum(names.values())
        self.parts_title.setText(f"同一网格的来源部件 · {count} 件" if len(self.selected)==1 and count>1
                                 else f"来源部件 · {count} 件" if count else "来源部件")
        if names:
            for name,n in sorted(names.items()):
                self.parts.addItem(name if n==1 else f"{name}  × {n}")
        elif self.selected:
            self.parts.addItem("该几何使用工程模型中的名称")
        self.info()

    def show_sources(self):
        dialog=W.QDialog(self)
        dialog.setWindowTitle(self.parts_title.text())
        dialog.resize(min(460,self.width()-24),min(340,self.height()-50))
        layout=W.QVBoxLayout(dialog)
        items=W.QListWidget()
        items.addItems([self.parts.item(i).text() for i in range(self.parts.count())])
        layout.addWidget(items)
        close=W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(dialog.reject)
        layout.addWidget(close)
        dialog.exec()

    def info(self):
        v=self.viewer
        self.isolate.setEnabled(bool(self.selected))
        self.locate.setEnabled(bool(self.selected))
        self.sources_button.setEnabled(bool(self.selected))
        self.restore.setEnabled(len(v.visible)!=len(v.ids))
        self.zero.setEnabled(v.amount>0)
        if v.amount:
            self.measure.setText("分解显示中。回到 0% 可读取装配尺寸和使用表面测距。")
        elif not v.visible:
            self.measure.setText("外观均已隐藏。点“显示全部”恢复。")
        else:
            ids=self.selected or v.visible
            center,size=v.framing(ids)
            f=lambda xyz:" × ".join(f"{x*1000:.1f}" for x in xyz)
            label="所选" if self.selected else "可见装配"
            self.measure.setText(f"{label}的世界包围盒 XYZ   {f(size)} mm")
        self.summary.setText(f"打开时刻  {v.stamp:.3f} s     {len(v.by_body)} 个刚体     "
                             f"{len(v.visible)} / {len(v.ids)} 个外观几何可见"
                             +(f"     搜索匹配 {self.matches} 项" if self.matches is not None else ""))

    def fit(self,ids=None,envelope=False):
        self.viewport.tools.phase.stop()
        self.viewport.fit_bounds(self.viewer.framing(ids,envelope))

    def level_changed(self,_):
        self.viewer.set_explosion(self.slider.value()/100,self.level.currentIndex()==1)
        self.fit(envelope=self.viewer.amount>0)
        self.info()

    def explode(self,value):
        was=self.viewer.amount
        if value and self.viewport.tools.measuring:
            self.viewport.tools.measure(False)
        self.viewer.set_explosion(value/100,self.level.currentIndex()==1)
        self.viewport.dirty=True
        if not was and value: self.fit(envelope=True)
        if was and not value: self.fit()
        self.percent.setText(f"{value}%")
        self.play.setText("反向" if self.animation.state()==C.QAbstractAnimation.State.Running else "合拢动画" if value else "展开")
        self.info()

    def animate(self):
        running=self.animation.state()==C.QAbstractAnimation.State.Running
        self.animation.stop()
        self.finish_at = (0 if self.finish_at==100 else 100) if running else (0 if self.slider.value() else 100)
        self.animation.setStartValue(self.slider.value())
        self.animation.setEndValue(self.finish_at)
        self.animation.setDuration(max(140,abs(self.finish_at-self.slider.value())*11))
        self.animation.start()

    def collapse(self):
        self.animation.stop()
        self.slider.setValue(0)
        self.play.setText("展开")

    def draw(self):
        if self.isVisible() and self.viewport.dirty and not self.failed:
            try:
                self.viewport.draw_scene(self.viewer,False,True,False)
            except (RuntimeError,ValueError) as exc:
                self.failed=True
                self.measure.setText(f"装配显示失败：{exc}")
        if self.animation.state()!=C.QAbstractAnimation.State.Running:
            self.play.setText("合拢动画" if self.slider.value() else "展开")

    def showEvent(self,event):
        super().showEvent(event)
        if self.first_show:
            self.first_show = False
            C.QTimer.singleShot(0,self.fit)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,"parts"):
            compact=event.size().width()<690
            direction=C.Qt.Orientation.Vertical if compact else C.Qt.Orientation.Horizontal
            if self.split.orientation()!=direction:
                self.split.setOrientation(direction)
                self.split.setSizes([125,450] if compact else [276,720])
            self.parts.setVisible(not compact)
            self.parts_title.setVisible(not compact)
            self.sources_button.setVisible(compact)

    def closeEvent(self,event):
        self.timer.stop()
        self.animation.stop()
        self.viewport.tools.phase.stop()
        self.viewer.close()
        super().closeEvent(event)
