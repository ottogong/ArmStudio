"""Compare an immutable J1/J2 geometric slice with the running desktop simulation."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from math import degrees,dist,radians
from threading import Event
from time import monotonic

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W


from .segment_samples import ContactSamples


class _FlipControls(W.QWidget):
    """宽栏直接勾选，窄栏仍可用图层菜单。外层可缩到零宽，避免挤出导出按钮。"""
    def __init__(self,view,menu):
        super().__init__(view)
        self.row=W.QWidget(self)
        layout=W.QHBoxLayout(self.row)
        layout.setContentsMargins(0,0,0,0)
        for axis,(key,label,tip) in enumerate((
            ("X","左右翻转","横轴向左增大，只翻转构型图的显示方向"),
            ("Y","上下翻转","纵轴向下增大，只翻转构型图的显示方向"),
        )):
            action=menu.addAction(label+f"（{key}）")
            action.setObjectName("configurationFlip"+key)
            action.setToolTip(tip)
            action.setCheckable(True)
            action.toggled.connect(lambda checked,i=axis:view.set_flipped(i,checked))
            box=W.QCheckBox(label)
            box.setObjectName("configurationFlipBox"+key)
            box.setToolTip(tip)
            box.toggled.connect(action.setChecked)
            action.toggled.connect(box.setChecked)
            layout.addWidget(box)
        self.setMinimumHeight(self.row.sizeHint().height())

    def resizeEvent(self,event):
        super().resizeEvent(event)
        size=self.row.sizeHint()
        self.row.setGeometry(0,(self.height()-size.height())//2,size.width(),size.height())
        self.row.setVisible(size.width()<=self.width())


class ConfigurationDock(W.QDockWidget):
    def __init__(self,host):
        super().__init__("双轴构型空间",host)
        from .cspace_view import ConfigSpaceView
        self.host=host
        self.setObjectName("configurationSpaceDock")
        self.setAllowedAreas(C.Qt.LeftDockWidgetArea|C.Qt.RightDockWidgetArea|C.Qt.BottomDockWidgetArea)
        shell=W.QWidget()
        self.setWidget(shell)
        fixed=W.QVBoxLayout(shell)
        fixed.setContentsMargins(0,0,0,0)
        fixed.setSpacing(2)
        self.scroll=W.QScrollArea()
        self.scroll.setObjectName("configurationScroll")
        self.scroll.setFrameShape(W.QFrame.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setMinimumSize(230,98)
        self.scroll.setHorizontalScrollBarPolicy(C.Qt.ScrollBarAlwaysOff)
        fixed.addWidget(self.scroll,1)
        self.box=body=W.QWidget()
        self.scroll.setWidget(body)
        layout=W.QVBoxLayout(body)
        layout.setSizeConstraint(W.QLayout.SetMinAndMaxSize)
        layout.setContentsMargins(5,4,5,4)
        layout.setSpacing(3)
        self.view=ConfigSpaceView()
        layout.addWidget(self.view,1)
        self.view.picked.connect(self.queue_selection)
        # 图层共用一个按钮，窄屏仍保留选点与导出的宽度。
        self.view.history.hide()
        self.layers=W.QToolButton()
        self.layers.setObjectName("configurationLayers")
        self.layers.setText("图层")
        self.layers.setToolTip("翻转横轴或纵轴，选择脚本投影、区域、点与路径，或切换近期轨迹、编码器和端面局部切向")
        self.layers.setPopupMode(W.QToolButton.InstantPopup)
        layers=W.QMenu(self.layers)
        history=layers.addAction("近期轨迹")
        history.setCheckable(True)
        history.setChecked(self.view.history.isChecked())
        history.toggled.connect(self.view.history.setChecked)
        self.view.history.toggled.connect(history.setChecked)
        self.encoder_action=layers.addAction("编码器观测与角差")
        self.encoder_action.setObjectName("configurationEncoder")
        self.encoder_action.setCheckable(True)
        self.encoder_action.toggled.connect(self._encoder_toggled)
        self.layers.setMenu(layers)
        self.view.toolbar.insertWidget(1,self.layers)
        layers.addSeparator()
        self.view.toolbar.insertWidget(2,_FlipControls(self.view,layers),1)
        layers.addSeparator()
        self.encoder_info=W.QLabel()
        self.encoder_info.setObjectName("configurationEncoderReadout")
        self.encoder_info.setAccessibleName("编码器来源与观测角减仿真反馈角")
        self.encoder_info.setTextFormat(C.Qt.PlainText)
        self.encoder_info.setWordWrap(True)
        self.encoder_info.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Preferred)
        self.encoder_info.hide()
        layout.addWidget(self.encoder_info)
        bar=W.QHBoxLayout()
        bar.setContentsMargins(4,0,4,0)
        fixed.addLayout(bar)
        def button(key,title,fn,tip):
            b=W.QToolButton()
            b.setObjectName(key)
            b.setText(title)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            bar.addWidget(b)
            return b
        self.demo=button("configurationDemo","只转第一轴",self.example,"固定第二轴。预览两幅图里的同一段运动，现场仿真保持原样")
        self.demo.setPopupMode(W.QToolButton.MenuButtonPopup)
        demos=W.QMenu(self.demo)
        self.demo.setMenu(demos)
        self.second_action=demos.addAction("只转第二轴",lambda:self.example(axis=1))
        self.angles_action=demos.addAction("输入起点与终点角度…",self.edit_angles)
        self.angles_action.setObjectName("configurationEditAngles")
        self.replay=button("configurationPlay","播放",self.play,"按关节直线顺序浏览采样姿态")
        self.waypoints=button("configurationPlan","读路点",self.load_waypoints,"把当前路点表的指令折线和世界轨迹一起预览")
        self.map_btn=button("configurationGrid","碰撞图",self.make_grid,"在独立的现场快照上采样关节范围；再次点击取消")
        self.reset_btn=button("configurationClear","清除",self.clear_line,"移除构型预览，保留仿真反馈")
        self.reset_btn.setPopupMode(W.QToolButton.MenuButtonPopup)
        menu=W.QMenu(self.reset_btn)
        self.reset_btn.setMenu(menu)
        self.hit_action=menu.addAction("定位首个受阻构型",self.jump_blocked)
        self.export_action=menu.addAction("导出构型与世界轨迹…",self.save_dialog)
        self.recipe_action=menu.addAction("导出无渲染复算文件…",self.recipe_dialog)
        self.recipe_action.setObjectName("configurationRecipe")
        self.exports=W.QToolButton()
        self.exports.setObjectName("configurationExports")
        self.exports.setText("导出")
        self.exports.setToolTip("保存离线双图、采样数据或无渲染复算文件")
        self.exports.setPopupMode(W.QToolButton.InstantPopup)
        exports=W.QMenu(self.exports)
        self.plot_action=exports.addAction("保存离线双图…",self.plot_dialog)
        self.plot_action.setObjectName("configurationOfflinePlot")
        self.plot_action.setToolTip("把关节角、世界端面轨迹和当前游标存成可用浏览器打开的文件")
        exports.addActions([self.export_action,self.recipe_action])
        self.exports.setMenu(exports)
        self.view.toolbar.addWidget(self.exports)
        bar.addStretch()
        self.slider=W.QSlider(C.Qt.Horizontal)
        self.slider.setObjectName("configurationSlider")
        self.slider.setAccessibleName("当前路线的采样游标")
        self.slider.setAccessibleDescription("左右键逐点浏览。两条路线的角度、端面间距和进度显示在读数区。")
        self.slider.valueChanged.connect(self.seek)
        self.slider.sliderPressed.connect(self.pause)
        sampling=W.QHBoxLayout()
        sampling.setContentsMargins(4,0,4,2)
        sampling.addWidget(self.slider,1)
        self.readout_button=W.QToolButton()
        self.readout_button.setObjectName("configurationScrollReadout")
        self.readout_button.setText("读数")
        self.readout_button.setToolTip("在构型图与完整坐标、碰撞读数之间滚动")
        self.readout_button.clicked.connect(self.toggle_readout)
        self.readout_button.hide()
        sampling.addWidget(self.readout_button)
        self.store_btn=W.QToolButton()
        self.store_btn.setObjectName("configurationStoreWaypoint")
        self.store_btn.setText("存为路点")
        self.store_btn.setAccessibleName("将所选构型存为路点")
        self.store_btn.setToolTip("把游标处的关节角追加到当前路点草稿。先检查连接段，保存文件请点路点栏的“保存”。")
        self.store_btn.clicked.connect(self.store_waypoint)
        sampling.addWidget(self.store_btn)
        fixed.addLayout(sampling)
        self.message=W.QLabel()
        self.message.setTextFormat(C.Qt.PlainText)
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        layout.addWidget(self.message)
        self.script_info=W.QLabel()
        self.script_info.setObjectName("configurationScriptReadout")
        self.script_info.setTextFormat(C.Qt.PlainText)
        self.script_info.setWordWrap(True)
        self.script_info.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        self.script_info.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Preferred)
        self.script_info.hide()
        layout.addWidget(self.script_info)
        self.map_status=W.QLabel()
        self.map_status.setWordWrap(True)
        layout.addWidget(self.map_status)
        from .cspace_compare_ui import ComparisonPanel
        self.comparison=ComparisonPanel(self)
        layout.addWidget(self.comparison)
        from .cspace_tangent_view import TangentPanel
        self.tangents=TangentPanel(self,layers)
        layout.insertWidget(1,self.tangents)
        self.script_layers=()
        self.script_route=None
        self.hidden_layers=set()
        self.hidden_zones=set()
        self.script_actions=[]
        self.zone_fill=None
        self.fill_menu=layers.addMenu("区域填充")
        self.fill_menu.menuAction().setVisible(False)
        self.fill_group=G.QActionGroup(self.fill_menu)
        for label,alpha in (("跟随脚本",None),("仅轮廓",0.),("10%",.1),("25%",.25),
                            ("50%",.5),("75%",.75),("100%",1.)):
            action=self.fill_menu.addAction(label)
            action.setCheckable(True)
            action.setData(alpha)
            self.fill_group.addAction(action)
            action.setChecked(alpha is None)
        self.fill_group.triggered.connect(self.set_zone_fill)
        self.view.picked.connect(self.script_readout)
        layers.aboutToShow.connect(self.script_menu)
        self.scroll.verticalScrollBar().rangeChanged.connect(lambda lo,hi:self.readout_button.setVisible(hi>lo))
        self.scroll.verticalScrollBar().valueChanged.connect(self.readout_position)
        self.space=self.key=self.frame=self.line=self.target=self.grid=None
        self.future=self.stop=None
        self.pool=ThreadPoolExecutor(max_workers=2,thread_name_prefix="ArmStudio C-space")
        self.play_started=None
        self.exposed=False
        self.names=[]
        self.throttle=C.QTimer(self,interval=45,singleShot=True)
        self.throttle.timeout.connect(self.selection)
        self.timer=C.QTimer(self,interval=35)
        self.timer.timeout.connect(self.tick)
        self.visibilityChanged.connect(self.visibility)
        self.clear_line()

    def script_menu(self):
        """打开菜单时再读图层名和各区数量，重复 F5 不积累 QAction。"""
        menu=self.layers.menu()
        for action in self.script_actions:
            menu.removeAction(action)
            action.deleteLater()
        self.script_actions.clear()
        if not self.script_layers:
            return
        def add(action):
            self.script_actions.append(action)
            return action
        def toggle(text,hidden,key):
            action=add(menu.addAction(text.replace("&","&&")))
            action.setCheckable(True)
            action.setChecked(key not in hidden)
            def changed(checked):
                (hidden.discard if checked else hidden.add)(key)
                self.apply_layers()
            action.toggled.connect(changed)
        add(menu.addSeparator())
        for layer in self.script_layers:
            title={"grid":"投影","path":"路径","points":"点集"}[layer.kind]
            toggle(title+" · "+layer.name,self.hidden_layers,layer.name)
            if layer.kind=="grid":
                for name,zone in layer.zones.items():
                    toggle(f"　区域 · {name}　{zone.mask.sum()} 格",self.hidden_zones,(layer.name,name))
            if layer.kind=="path" and len(layer.points)>=2:
                action=add(menu.addAction("预览路径 · "+layer.name.replace("&","&&")))
                action.triggered.connect(lambda _,name=layer.name:self.preview_script_path(name))

    def preview_script_path(self,name):
        layer=self.host.session.cspace_layers.get(name)
        if layer is None or layer.kind!="path":
            return
        try:
            self.show_segments(self.snapshot(),layer.points,"脚本路径 · "+name)
            self.script_route=layer
        except (ValueError,RuntimeError) as exc:
            self.message.setText(str(exc))

    def set_zone_fill(self,action):
        self.zone_fill=action.data()
        self.apply_layers()

    def apply_layers(self):
        shown=[]
        for layer in self.script_layers:
            if layer.name in self.hidden_layers:
                continue
            if layer.kind=="grid" and (self.hidden_zones or self.zone_fill is not None):
                zones={k:v if self.zone_fill is None else replace(v,fill=self.zone_fill)
                       for k,v in layer.zones.items() if (layer.name,k) not in self.hidden_zones}
                layer=replace(layer,zones=zones)
            shown.append(layer)
        self.view.set_custom_layers(shown)
        self.script_readout()

    def script_readout(self,*picked):
        q=picked or self.view.cursor or self.view.preview or self.view.feedback
        text=self.view.custom_text(q) if q is not None else ""
        self.script_info.setText(text)
        self.script_info.setVisible(bool(text))

    def sync_layers(self):
        layers=tuple(self.host.session.cspace_layers.values())
        if layers==self.script_layers:
            return
        if self.script_route is not None and self.script_route not in layers:
            self.clear_line()
        self.script_layers=layers
        self.fill_menu.menuAction().setVisible(any(v.kind=="grid" and v.zones for v in layers))
        self.hidden_layers.intersection_update(v.name for v in layers)
        self.hidden_zones.intersection_update((v.name,k) for v in layers if v.kind=="grid" for k in v.zones)
        self.apply_layers()

    def toggle_readout(self):
        bar=self.scroll.verticalScrollBar()
        bar.setValue(bar.minimum() if bar.value()>bar.minimum() else bar.maximum())

    def readout_position(self,value):
        button=self.readout_button
        button.setText("回到图" if value else "读数")
        if value:
            # Only a parented, polished control has its actual desktop font and stylesheet.
            button.ensurePolished()
            button.setMinimumWidth(button.sizeHint().width())

    def identity(self):
        s=self.host.session
        return (s.engine,s.reset_generation)

    def cancel_map(self):
        if self.stop:
            self.stop.set()
        if self.future is not None:
            self.future.cancel()  # A queued grid has no MuJoCo work data to allocate or release.
        self.future=self.stop=None
        self.map_btn.setText("碰撞图")

    def invalidate(self):
        self.cancel_map()
        self.key=self.space=None
        self.names=[]
        self.view.clear_grid()
        self.script_layers=()
        self.hidden_layers.clear()
        self.hidden_zones.clear()
        self.fill_menu.menuAction().setVisible(False)
        self.zone_fill=None
        self.fill_group.actions()[0].setChecked(True)
        self.view.set_custom_layers(())
        self.script_info.hide()
        self.grid=None
        self.view.clear_trace()
        self.view.set_encoder(None,False)
        self.encoder_info.hide()
        self.clear_line()
        self.map_status.clear()

    def visibility(self,visible):
        self.exposed=visible
        if visible:
            self.sync(self.host.session.state())
            self.timer.start()
        else:
            self.pause()
            self.comparison.stop_job()
            self.view.set_encoder(None,False)
            self.encoder_info.hide()
            self.throttle.stop()
            self.cancel_map()
            self.timer.stop()
        self.host.viewport.dirty=True

    def sync(self,state):
        if not self.exposed or not self.isVisible() or self.host.isMinimized():
            return
        key=self.identity()
        if key!=self.key:
            self.invalidate()
            self.key=key
            try:
                from .configuration_space import ConfigurationSpace
                self.space=ConfigurationSpace.from_session(self.host.session)
                self.names=list(self.space.names)
                self.view.configure(self.names,self.space.limits)
            except (ValueError,RuntimeError) as exc:
                self.message.setText(str(exc))
            for b in (self.demo,self.waypoints,self.map_btn):
                b.setEnabled(bool(self.space))
            self.view.setEnabled(bool(self.space))
            self.view.setVisible(bool(self.space))
            self.encoder_action.setEnabled(set(self.names)=={"J1","J2"})
        if self.space:
            self.sync_layers()
            joints=state["joints"]
            actual=[joints[n]["value"] for n in self.names]
            target=[joints[n]["target"] for n in self.names]
            self.view.set_live(actual,target,float(state["time"]))
            tip=self.host.tip_drag
            self._encoder(state)
            if self.line is None:
                q=tip.preview.targets if tip.preview else None
                self.view.set_preview([q[n] for n in self.names] if q and all(n in q for n in self.names) else None)
                if tip.trial.sample:
                    self.view.set_cursor([tip.trial.sample.feedback[n] for n in self.names])
                else:
                    self.view.set_cursor(None)
                if self.script_layers:
                    self.script_readout()
        self.tangents.refresh()

    def _encoder_toggled(self,checked):
        # 下一个桌面显示帧同时刷新三维与构型图。勾选本身不会新建监视器或接收数据。
        self.view.set_encoder(None,checked)
        self.encoder_info.setVisible(checked)
        self.encoder_info.setText("等待当前观测" if checked else "")
        self.encoder_info.setToolTip("")

    def _encoder(self,state):
        enabled=self.encoder_action.isChecked() and self.encoder_action.isEnabled()
        self.encoder_info.setVisible(enabled)
        if not enabled:
            self.view.set_encoder(None,False)
            return
        point=None
        monitor=self.host.workbenches.get("encoder_live")
        tip=self.host.tip_drag
        detail="打开「工具 → 编码器实时对照」并选择数据源。"
        if monitor is None or not monitor.isVisible():
            text="等待打开编码器实时对照"
        elif monitor.session is not self.host.session or monitor.bound_engine is not self.host.session.engine:
            text="工程已切换，等待重新选择来源"
        elif not monitor.source:
            text="等待选择数据源"
        elif getattr(tip,"state",None) is not state:
            text="等待当前观测"
        else:
            # _display 已用同一 state 刷新 tip.encoder；不要再读取 RX 或生成另一份帧。
            source,status=monitor.overlay_status
            overlay=tip.encoder
            detail=monitor.source_text
            if not overlay or status:
                text=" · ".join(filter(None,(source,status or "等待有效双轴观测")))
            else:
                point=tuple(overlay[0][n] for n in self.names)
                delta=[degrees(q-state["joints"][n]["value"]) for n,q in zip(self.names,point)]
                text=source+"  "+"  ".join(f"Δ{n} {d:+.2f}°" for n,d in zip(self.names,delta))
                angles="  ".join(f"{n} {degrees(q):.3f}°" for n,q in zip(self.names,point))
                detail+=f"\n观测角 {angles}\nΔ = 观测角 − 当前仿真反馈角"
        self.view.set_encoder(point,True)
        if self.encoder_info.text()!=text:
            self.encoder_info.setText(text)
        if self.encoder_info.toolTip()!=detail:
            self.encoder_info.setToolTip(detail)

    def snapshot(self):
        if self.space is None or self.identity()!=self.key:
            raise ValueError("当前模型不支持双轴构型空间")
        from .configuration_space import ConfigurationSpace
        return ConfigurationSpace.from_session(self.host.session)

    def clear_line(self):
        self.script_route=None
        self.pause()
        self.comparison.clear()
        self.throttle.stop()
        self.line=self.frame=self.target=None
        self.line_space=self.line_command=None
        self.contacts=None
        self.store_btn.setEnabled(False)
        self.view.set_plan([])
        self.view.set_preview(None)
        self.view.set_cursor(None)
        self.script_readout()
        self.slider.setRange(0,0)
        self.slider.setEnabled(False)
        self.replay.setEnabled(False)
        self.hit_action.setEnabled(False)
        self.plot_action.setEnabled(False)
        self.export_action.setEnabled(False)
        self.recipe_action.setEnabled(False)
        self.exports.setEnabled(False)
        self.message.setText("点选构型图，或按 Tab 进入图后用方向键预览。按住 Shift 可微调 0.1°。")
        self.tangents.refresh()
        self.host.viewport.dirty=True

    def edit_angles(self):
        try:
            from .cspace_angles import AngleDialog
            dialog=AngleDialog(self,self.snapshot())
            dialog.open()
        except (ValueError,RuntimeError) as exc:
            self.message.setText(str(exc))

    def example(self,*_,axis=0):
        try:
            space=self.snapshot()
            end=list(space.start)
            lo,hi=space.limits[axis]
            q=end[axis]
            travel=min(radians(80),max(hi-q,q-lo))
            end[axis]=min(hi,q+travel) if hi-q>=travel else max(lo,q-travel)
            self.show_segments(space,[space.start,tuple(end)],"固定第二轴" if axis==0 else "固定第一轴")
            tip=self.host.tip_drag
            if tip.arm and tuple(tip.arm.names)==tuple(self.names):
                from math import cos,sin
                arm=tip.arm
                cover=list(self.world)
                for p in self.line:
                    a=p["q"][0]-arm.reference[0]
                    cover.append(arm.center+arm.upper*(cos(a)*arm.x+sin(a)*arm.y))
                tip.frame_plane(cover,activate=False)
        except (ValueError,RuntimeError) as exc:
            self.message.setText(str(exc))

    def queue_selection(self,a,b):
        self.target=(a,b)
        self.store_btn.setEnabled(False)
        if not self.throttle.isActive():
            self.throttle.start()

    def selection(self):
        if not self.target or not self.exposed:
            return
        try:
            space=self.snapshot()
            self.show_segments(space,[space.start,self.target],"点选构型")
        except (ValueError,RuntimeError) as exc:
            self.message.setText(str(exc))

    def load_waypoints(self):
        try:
            wp=self.host.workbenches.get("waypoints")
            if wp is None or wp.session is not self.host.session or not wp.table.rowCount():
                raise ValueError("当前没有路点。先在主视口拖动末端并点「存路点」，也可在关节路点编排打开文件。")
            space=self.snapshot()
            from .waypoints import check_model
            check_model(self.host.session,wp.model)
            points=wp.plan().points
            poses=[wp.start_pose,*(q for _,q in points)]
            for n,at_start in space.drive_pose(space.start).items():
                if n not in self.names and any(abs(p[n]-at_start)>1e-9 for p in poses):
                    raise ValueError(f"路点中的 {n} 偏离冻结姿态，双轴图无法完整表示这张表。")
            rows=[tuple(q[n] for n in self.names) for q in poses]
            self.show_segments(space,rows,"路点指令折线")
        except (ValueError,RuntimeError) as exc:
            self.store_btn.setEnabled(False)
            self.message.setText(str(exc))

    def show_segments(self,space,rows,title):
        self.comparison.clear()
        count=max(2,min(81,601//max(1,len(rows)-1)))
        from .cspace_route import samples
        _,points=samples(space,rows,count)
        self.use_frames(space,rows,title,count,list(points),self.host.session.clock,self.host.session.command_timestamp)

    def use_frames(self,space,rows,title,count,frames,clock,command,*,other_samples=()):
        self.script_route=None
        self.pause()
        self.throttle.stop()
        self.store_btn.setEnabled(False)
        if (self.contacts is None or self.contacts.names!=tuple(space.names)
                or self.line_clock!=clock or self.line_command!=command or self.key!=self.identity()):
            self.contacts=ContactSamples(space.names)
        self.contacts.add(frames)
        self.contacts.add(other_samples)
        self.between=self.contacts.between_samples(space,rows,frames)
        self.samples_per_segment=count
        self.line=frames
        self.knots=rows
        self.line_space=space
        self.line_command=command
        self.line_clock=clock
        self.plot_action.setEnabled(True)
        self.export_action.setEnabled(True)
        self.recipe_action.setEnabled(len(rows)>=2)
        self.exports.setEnabled(True)
        self.label=title
        self.first_blocked=next((i for i,p in enumerate(frames) if p["blocked"]),None)
        self.hit_action.setEnabled(self.first_blocked is not None)
        self.world=[p["xyz"] for p in frames]
        self.distance_text=(f"端面沿路 {1000*sum(dist(a,b) for a,b in zip(self.world,self.world[1:])):.1f} mm"
                            f"　首末直距 {1000*dist(self.world[0],self.world[-1]):.1f} mm")
        self.view.set_plan([p["q"] for p in frames])
        self.blocked_world=[]
        for i,p in enumerate(frames):
            if p["blocked"]:
                if not i or not frames[i-1]["blocked"]:
                    self.blocked_world.append([])
                self.blocked_world[-1].append(p["xyz"])
        self.view.set_blocked_samples([p["q"] for p in frames if p["blocked"]]+[p["q"] for p in self.between])
        self.view.set_preview(frames[-1]["q"])
        self.slider.setRange(0,len(frames)-1)
        self.slider.setEnabled(len(frames)>1)
        self.replay.setEnabled(len(frames)>1)
        self.slider.setValue(len(frames)-1)
        self.seek()
        self.store_btn.setEnabled(bool(frames))

    def store_waypoint(self):
        from .waypoints import check_model
        from .workbench_waypoints import pose_from
        session=self.host.session
        self.pause()
        try:
            if (not self.store_btn.isEnabled() or self.frame is None or self.key!=self.identity() or
                    self.line_command!=session.command_timestamp or self.line_clock!=session.clock):
                raise ValueError("现场、驱动或游标已变化，请暂停后重新点选构型。")
            if reason:=self.host.tip_drag.busy():
                raise ValueError(reason)
            if session.status=="running" or self.host.tip_drag.trial.active:
                raise ValueError("请先暂停现场并收起试走，再存路点。")
            if reason:=self.line_space.stale(session):
                raise ValueError(reason.replace("重新试算","重新点选构型"))
            if self.frame["blocked"]:
                detail=(" / ".join(self.frame["contacts"][0]["pair"]) if self.frame["contacts"]
                        else self.frame["follower_limit"]+" 越限")
                raise ValueError("所选构型受阻 · "+detail)
            pose=self.line_space.drive_pose(self.frame["q"])
            table=self.host.workbenches.get("waypoints")
            if table is not None and not (table.retained or table.isVisible() or table.isMinimized()):
                table=None
            joints=session.joints()
            command=pose_from(joints,"target")
            previous=command
            if table is not None:
                if table.session is not session:
                    raise ValueError("已打开的路点表属于旧现场。请先保存原稿，再为当前模型新建路点表。")
                check_model(session,table.model)
                if table.table.rowCount():
                    previous=table.plan().points[-1][1]
                elif table.start_pose!=command:
                    raise ValueError("空草稿的起始命令已改变，请在路点表中新建后再存入。")
            for name,value in pose.items():
                if name not in self.names and abs(value-previous[name])>1e-9:
                    raise ValueError(f"图外关节 {name} 与连接段起点不同，无法仅用两轴表示。")
            if table is None:
                # A rejected first point should not even open an empty retained table.
                from .waypoint_strip import check_append_route
                check_append_route(session,None,pose,known=self.contacts)
            table=self.host.show_tool("waypoints",draft=True)
            table.append_targets(pose,check_route=True)
            self.seek()
            self.host.statusBar().showMessage(table.status.text(),7000)
        except (ValueError,RuntimeError,OSError) as exc:
            reason="路点未添加 · "+str(exc).removeprefix("未改动 · ")
            self.message.setText(reason)
            self.host.statusBar().showMessage(reason,7000)

    def contact_samples(self):
        # These are candidate angles, never cached contact results. Every consumer
        # tests its own current geometry, free bodies and other joints at those angles.
        if self.contacts and self.key==self.identity():
            return self.contacts
        return None

    def jump_blocked(self):
        if self.line and self.first_blocked is not None:
            self.pause()
            self.slider.setValue(self.first_blocked)

    def recipe_bytes(self):
        from .cspace_route import encode
        session=self.host.session
        if (not self.line or self.key!=self.identity() or self.line_clock!=session.clock
                or self.line_command!=session.command_timestamp):
            raise ValueError("当前现场已经变化，请暂停并重新点选构型或读取路线，再导出复算文件。")
        if reason:=self.line_space.stale(session,exact=True):
            raise ValueError(reason+"，再导出同一现场。")
        return encode(session,self.names,self.knots,self.samples_per_segment)

    def recipe_dialog(self):
        from pathlib import Path
        import sys
        from .cspace_cli import write_outputs
        from .cspace_route import command
        try:
            raw=self.recipe_bytes()  # Keep the selected instant while a file dialog is open.
            project=self.host.project.root/"project.json"
            chosen,_=W.QFileDialog.getSaveFileName(self,"保存无渲染复算文件",str(project.parent/"构型路线.armroute"),
                       "ArmStudio 构型复算文件 (*.armroute)",options=W.QFileDialog.DontConfirmOverwrite)
            if not chosen:
                return
            path=Path(chosen).resolve()
            if not path.suffix:
                path=path.with_suffix(".armroute")
            if path.suffix.lower()!=".armroute":
                raise ValueError("复算文件请使用 .armroute 扩展名")
            exists=path.exists()
            if exists and W.QMessageBox.question(self,"替换复算文件",f"替换 {path} 吗？",
                    W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:
                return
            write_outputs([(path,raw)],exists)
            runtime=Path(sys.executable)
            if runtime.name.lower()=="pythonw.exe":
                runtime=runtime.with_name("python.exe")
            dlg=W.QDialog(self)
            dlg.setWindowTitle("已保存无渲染复算文件")
            dlg.setAttribute(C.Qt.WA_DeleteOnClose)
            box=W.QVBoxLayout(dlg)
            msg=W.QLabel("在 PowerShell 中运行下方命令可以从同一现场重算整条折线。结果输出到终端。工程模型应与导出时一致。")
            msg.setWordWrap(True)
            box.addWidget(msg)
            cmd=command(runtime,Path(__file__).resolve().parents[1]/"main.py",project,path)
            field=W.QPlainTextEdit(cmd)
            field.setObjectName("configurationRecipeCommand")
            field.setReadOnly(True)
            field.setAccessibleName("无渲染复算 PowerShell 命令")
            box.addWidget(field)
            actions=W.QDialogButtonBox(W.QDialogButtonBox.Close)
            actions.button(W.QDialogButtonBox.Close).setText("关闭")
            actions.rejected.connect(dlg.close)
            copy=actions.addButton("复制命令",W.QDialogButtonBox.ActionRole)
            copy.clicked.connect(lambda:W.QApplication.clipboard().setText(cmd))
            box.addWidget(actions)
            dlg.resize(560,210)
            dlg.open()
            self.host.statusBar().showMessage("已保存复算文件 · "+str(path),7000)
        except (OSError,ValueError,RuntimeError) as exc:
            self.message.setText("未能导出复算文件 · "+str(exc))

    def export_to(self,path,*,overwrite=False):
        from pathlib import Path
        import json
        from .cspace_cli import csv_bytes,write_outputs
        p=Path(path).resolve()
        if p.name.lower()=="project.json" or p.suffix.lower() not in (".json",".csv"):
            raise ValueError("请先预览构型，并选择独立的 JSON 或 CSV 文件")
        report=self.line_report()
        payload=csv_bytes(report) if p.suffix.lower()==".csv" else (
            json.dumps(report,ensure_ascii=False,allow_nan=False,separators=(",",":"))+"\n").encode("utf8")
        write_outputs([(p,payload)],overwrite)

    def line_report(self):
        if not self.line or self.key!=self.identity():
            raise ValueError("请先预览当前工程的构型路线")
        names=list(self.names)
        return dict(format="armstudio.cspace/v1",names=names,limits=self.space.limits,
                    units=dict(joint="rad",position="m"),start=self.knots[0],end=self.knots[-1],
                    knots=self.knots,snapshot_time_s=self.line_clock,grid=self.grid,
                    grid_snapshot_time_s=self.grid_clock if self.grid else None,
                    line=dict(names=names,samples=self.line,completed=len(self.line),total=len(self.line),
                              complete=True,cancelled=False))

    def plot_bytes(self):
        from .cspace_plot import html_bytes
        report=self.line_report()
        index=self.slider.value()
        pair=self.comparison
        if pair.result and pair.selected:
            report=pair.result
            progress=report[pair.selected]["samples"][index]["u"]
            # The offline page uses the longer original route as its progress axis.
            base=max((report[k]["samples"] for k in ("joint","cartesian")),key=len)
            index=min(range(len(base)),key=lambda i:abs(base[i]["u"]-progress))
        return html_bytes(report,index=index)

    def plot_dialog(self):
        from pathlib import Path
        from .project import atomic_write
        line=self.line
        index=self.slider.value()
        playing=self.play_started is not None
        if playing:
            self.pause()
        try:
            # A result can arrive or a project can change inside the modal event loop.
            raw=self.plot_bytes()
            chosen,_=W.QFileDialog.getSaveFileName(self,"保存离线双图为新文件",
                str(self.host.project.root/"构型双图.html"),"离线双图 (*.html)",
                options=W.QFileDialog.DontConfirmOverwrite)
            if not chosen:
                return
            path=Path(chosen).resolve()
            if not path.suffix:
                path=path.with_suffix(".html")
            if path.suffix.lower()!=".html":
                raise ValueError("双图请存为独立的 .html 文件")
            atomic_write(path,raw,overwrite=False)
            self.host.statusBar().showMessage(f"已保存离线双图，用浏览器打开 · {path}",9000)
        except (OSError,ValueError,OverflowError) as exc:
            self.host.statusBar().showMessage(f"离线双图未保存 · {exc}",10000)
        finally:
            if (playing and self.line is line and self.slider.value()==index and self.exposed
                    and index<self.slider.maximum() and not self.host.isMinimized() and self.key==self.identity()):
                self.play()

    def save_dialog(self):
        filename,kind=W.QFileDialog.getSaveFileName(self,"导出构型与世界轨迹",
                    str(self.host.project.root/"构型轨迹"),"轨迹和采样网格 (*.json);;轨迹表格 (*.csv)",
                    options=W.QFileDialog.DontConfirmOverwrite)
        if filename:
            from pathlib import Path
            if not Path(filename).suffix:
                filename+=".csv" if "csv" in kind else ".json"
            try:
                exists=Path(filename).exists()
                if exists and W.QMessageBox.question(self,"替换导出文件",f"替换 {filename} 吗？",
                       W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:
                    return
                self.export_to(filename,overwrite=exists)
                self.host.statusBar().showMessage("已导出构型轨迹 · "+filename,6500)
            except (OSError,ValueError) as exc:
                self.message.setText("导出未完成 · "+str(exc))

    def seek(self,*_):
        if not self.line:
            return
        i=self.slider.value()
        self.frame=p=self.line[i]
        self.view.set_cursor(p["q"])
        self.script_readout()
        self.comparison.seek(i)
        text="　".join(f"{n} {degrees(v):.1f}°" for n,v in zip(self.names,p["q"]))
        xyz=" / ".join(f"{v*1000:.1f}" for v in p["xyz"])
        warning=("接触 "+" / ".join(p["contacts"][0]["pair"]) if p["contacts"] else
                 f'{p["follower_limit"]} 越限' if p["follower_limit"] else "此点无接触")
        route=(f"路径第 {self.first_blocked+1} 点受阻" if self.first_blocked is not None else "路径采样未见接触")
        if self.between:
            route=(f"此折线另有 {len(self.between)} 个已复核受阻构型" if self.first_blocked is None else
                   route+f"，另有 {len(self.between)} 个已复核受阻构型")
        self.message.setText(f"{self.label}　{i+1}/{len(self.line)}　{text}\n世界 XYZ　{xyz} mm　{warning}　{route}\n{self.distance_text}")
        self.message.setToolTip(f"按 {self.line_clock:.3f} 仿真秒时场景冻结的位置计算；滑块按采样点序号浏览。")
        self.tangents.refresh()
        self.host.viewport.dirty=True

    def pause(self):
        self.play_started=None
        self.replay.setText("播放")

    def play(self):
        if not self.line or self.slider.maximum()==0:
            return
        if self.play_started is not None:
            self.pause()
        else:
            if self.slider.value()==self.slider.maximum():
                self.slider.setValue(0)
            self.play_started=monotonic()-2.5*self.slider.value()/self.slider.maximum()
            self.replay.setText("暂停")

    def make_grid(self):
        if self.future:
            self.cancel_map()
            self.map_status.setText("已取消本次采样。")
            return
        try:
            space=self.snapshot()
            self.grid_clock=self.host.session.clock
            self.stop=Event()
            self.future=self.pool.submit(space.grid,61,61,cancelled=self.stop)
            self.map_btn.setText("取消计算")
            self.view.clear_grid()
            self.grid=None
            self.map_status.setText("正在已冻结的场景上采样 61 × 61 个关节姿态…")
        except (ValueError,RuntimeError) as exc:
            self.map_status.setText(str(exc))

    def tick(self):
        if self.exposed and not self.host.isMinimized():
            self.comparison.poll()
        if self.host.isMinimized():
            self.pause()
            if self.comparison.future is not None:
                self.comparison.stop_job()
                self.message.setText("窗口已最小化，已取消本次路径对照。")
            return
        if self.identity()!=self.key:
            self.sync(self.host.session.state())
            return
        if self.play_started is not None:
            f=(monotonic()-self.play_started)/2.5
            self.slider.setValue(min(self.slider.maximum(),int(f*self.slider.maximum())))
            if f>=1:
                self.pause()
        if self.future and self.future.done():
            future,self.future=self.future,None
            self.stop=None
            self.map_btn.setText("重算碰撞图")
            try:
                grid=future.result()
                if grid["complete"]:
                    self.grid=grid
                    self.view.set_grid(grid["j1_axis"],grid["j2_axis"],grid["values"])
                    blocked=sum(v>0 for row in grid["values"] for v in row)
                    self.map_status.setText(f'{self.grid_clock:.3f} s 时的场景快照　{blocked}/{grid["checked"]} 个采样姿态受阻。网格之间未经检查。')
            except (ValueError,RuntimeError) as exc:
                self.map_status.setText("碰撞图未完成 · "+str(exc))

    def overlay(self):
        return bool(self.exposed and self.isVisible() and self.frame and self.key==self.identity()
                    and not self.host.isMinimized() and not self.host.placement.active
                    and not self.host.viewport.tools.measuring)

    def draw(self,o):
        if not self.overlay():
            return
        color="#ffc482" if self.frame["blocked"] else "#b8dcff"
        self.comparison.draw_other(o)
        o.curve(self.world,"#b8dcff" if self.comparison.result else color,2.0,self.comparison.result is None)
        for piece in self.blocked_world[:32]:
            if len(piece)>1:
                o.curve(piece,"#ff968c",2.6)
        if self.first_blocked is not None:
            o.marker(self.world[self.first_blocked],"#ff968c","reject",5)
        if self.between:
            stride=max(1,(len(self.between)+15)//16)
            for p in self.between[::stride]:
                o.marker(p["xyz"],"#ff968c","reject",5)
        o.marker(self.frame["xyz"],color,"reject" if self.frame["blocked"] else "target",6)
        o.label("构型预览 · "+self.label,color)

    def shutdown(self):
        self.pause()
        self.comparison.stop_job()
        self.cancel_map()
        self.timer.stop()
        self.throttle.stop()
        self.pool.shutdown(wait=False,cancel_futures=True)


def open_dock(host):
    if getattr(host,"configuration_dock",None) is None:
        dock=host.configuration_dock=ConfigurationDock(host)
        pad=host.gamepad_dock
        split=bool(pad.isVisible() and not pad.isFloating() and host.width()>=1260)
        area=C.Qt.LeftDockWidgetArea if split and host.dockWidgetArea(pad)==C.Qt.RightDockWidgetArea else C.Qt.RightDockWidgetArea
        host.addDockWidget(area,dock)
        # Keep both the chart and its controls inside the work area when the
        # viewport and the dock cannot fit next to each other at this DPI.
        room=host.screen().availableGeometry()
        if host.width()<host.centralWidget().minimumSizeHint().width()+dock.minimumSizeHint().width()+6:
            dock.setAttribute(C.Qt.WA_ShowWithoutActivating)
            dock.setFloating(True)
            dock.resize(min(500,room.width()-20,host.width()-20),
                        min(520,room.height()-55,host.height()-60))
            pos=host.mapToGlobal(C.QPoint(8,8))
            dock.move(max(room.left(),min(pos.x(),room.right()-dock.width()-12)),
                      max(room.top(),min(pos.y(),room.bottom()-dock.height()-40)))
        elif split:
            host.resizeDocks([dock,pad],[max(300,host.width()//4),max(290,host.width()//4)],C.Qt.Horizontal)
        elif pad.isVisible() and not pad.isFloating():
            host.tabifyDockWidget(host.gamepad_dock,dock)
    dock=host.configuration_dock
    dock.show()
    dock.raise_()
    dock.sync(host.session.state())
    return dock
