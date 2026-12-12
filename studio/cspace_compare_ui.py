"""在现有三维工作台上对照关节直线与端面直线。计算只使用创建时的冻结几何。"""
from bisect import bisect_left
from math import degrees,dist
from threading import Event

from PySide6 import QtCore as C,QtWidgets as W

LABELS={"joint":"关节直线","cartesian":"端面直线"}


class ComparisonPanel(W.QWidget):
    def __init__(self,dock):
        super().__init__()
        self.dock=dock
        self.result=self.future=self.stop=self.space=None
        self.selected=None
        self.other_world=[]
        self.at_u=[]
        self.other_frame=None
        self.setObjectName("configurationPathComparison")
        layout=W.QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(2)
        row=W.QHBoxLayout()
        row.addWidget(W.QLabel("当前预览"))
        self.choice=W.QComboBox()
        self.choice.setObjectName("configurationComparisonRoute")
        self.choice.setAccessibleName("当前预览路线")
        for key,label in LABELS.items():
            self.choice.addItem(label,key)
        self.choice.currentIndexChanged.connect(self.select)
        row.addWidget(self.choice)
        row.addStretch()
        layout.addLayout(row)
        self.summary=W.QLabel()
        self.summary.setTextFormat(C.Qt.PlainText)
        self.summary.setWordWrap(True)
        self.summary.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Preferred)
        layout.addWidget(self.summary)
        self.delta=W.QLabel()
        self.delta.setWordWrap(True)
        self.delta.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Preferred)
        layout.addWidget(self.delta)
        self.hide()
        demos=dock.demo.menu()
        demos.addSeparator()
        self.start_action=demos.addAction("比较这段的关节直线与端面直线",self.start)
        self.start_action.setObjectName("configurationComparePaths")
        self.swap_action=demos.addAction("切换比较路线",self.swap)
        self.swap_action.setObjectName("configurationSwapPaths")
        self.swap_action.setEnabled(False)

    def stop_job(self):
        if self.stop:
            self.stop.set()
        if self.future:
            self.future.cancel()
        self.future=self.stop=None
        self.start_action.setText("比较这段的关节直线与端面直线")

    def clear(self):
        self.stop_job()
        self.result=self.space=self.selected=None
        self.other_world=[]
        self.at_u=[]
        self.other_frame=None
        self.dock.view.set_alternate(())
        self.swap_action.setEnabled(False)
        self.hide()

    def start(self):
        d=self.dock
        if self.future:
            self.stop_job()
            d.message.setText("已取消本次路径对照，原预览保留。")
            return
        try:
            if self.result:
                space=self.space
                start,end=self.result["start"],self.result["end"]
                clock,command=self.clock,self.command
                u=self.result[self.selected]["samples"][d.slider.value()]["u"] if self.selected else 1.
            else:
                if not d.line:
                    d.example()
                if not d.line or len(d.knots)<2:
                    raise ValueError("请先点选一段双轴运动。")
                space=d.line_space
                # At an exact internal knot, compare the segment ending at that knot.
                segment=min(len(d.knots)-2,max(0,(d.slider.value()-1)//(d.samples_per_segment-1)))
                start,end=d.knots[segment:segment+2]
                u=d.slider.value()/(d.samples_per_segment-1)-segment
                clock,command=d.line_clock,d.line_command
            from .path_correspondence import compare_paths
            self.clear()
            self.space,self.clock,self.command=space,clock,command
            self.initial_u=u
            self.identity=d.identity()
            self.stop=Event()
            self.future=d.pool.submit(compare_paths,space,start,end,samples=81,cancelled=self.stop.is_set)
            self.start_action.setText("取消路径对照")
            d.message.setText("正在用同一起点和终点比较关节直线与端面直线。")
        except (ValueError,RuntimeError) as error:
            d.message.setText(str(error))

    def poll(self):
        if self.future is None or not self.future.done():
            return
        future=self.future
        self.stop_job()
        d=self.dock
        if self.identity!=d.identity():
            self.clear()
            return
        try:
            data=future.result()
            if any(data[k]["cancelled"] for k in LABELS):
                return
            self.result=data
            messages=[]
            for k,label in LABELS.items():
                route=data[k]
                hits=sum(s["blocked"] for s in route["samples"])
                text=f"{label}　{len(route['samples'])} 点，{hits} 点受阻"
                if route["failure"]:
                    failure=route["failure"]
                    text+=f"。{failure['message']}（进度 {failure['u']:.1%}）"
                    if route["samples"]:
                        text+=f"，有效点到 {route['samples'][-1]['u']:.1%}"
                elif route["reached_q"]:
                    text+="，到达指定构型"
                messages.append(text)
            self.summary.setText("\n".join(messages))
            self.choice.model().item(1).setEnabled(bool(data["cartesian"]["samples"]))
            with C.QSignalBlocker(self.choice):
                self.choice.setCurrentIndex(0)
            self.show()
            self.select()
        except (ValueError,RuntimeError) as error:
            self.clear()
            d.message.setText("无法比较两条路线 · "+str(error))

    def swap(self):
        if self.result:
            self.choice.setCurrentIndex(1-self.choice.currentIndex())

    def select(self,*_):
        if not self.result:
            return
        d=self.dock
        key=self.choice.currentData()
        alt="joint" if key=="cartesian" else "cartesian"
        frames=self.result[key]["samples"]
        if not frames:
            return
        old_u=(self.result[self.selected]["samples"][d.slider.value()]["u"]
               if self.selected and d.slider.value()<len(self.result[self.selected]["samples"]) else self.initial_u)
        self.selected=key
        other=self.result[alt]["samples"]
        self.other_world=[r["xyz"] for r in other]
        self.at_u=[r["u"] for r in other]
        self.other_frame=None
        label=LABELS[key]+("（有效前段）" if self.result[key]["failure"] and not self.result[key]["reached_xyz"] else "")
        # The ordinary .armroute format stores this sampled Cartesian path as a joint polyline.
        # Every original solved configuration is then reproduced exactly with two samples per edge.
        rows=([self.result["start"],self.result["end"]] if key=="joint" else [row["q"] for row in frames])
        view_rows=[{n:v for n,v in row.items() if n!="u"} for row in frames]
        d.use_frames(self.space,rows,label,len(frames) if key=="joint" else 2,view_rows,
                     self.clock,self.command,other_samples=other)
        d.view.set_alternate([r["q"] for r in other],LABELS[alt])
        self.swap_action.setEnabled(self.choice.model().item(1).isEnabled())
        self.swap_action.setText("切换到"+LABELS[alt])
        idx=min(range(len(frames)),key=lambda i:abs(frames[i]["u"]-old_u))
        d.slider.setValue(idx)
        self.seek(d.slider.value())
        d.host.viewport.dirty=True

    def seek(self,index):
        if not self.result or not self.selected:
            return
        current=self.result[self.selected]["samples"][index]
        u=current["u"]
        i=bisect_left(self.at_u,u)
        alt="joint" if self.selected=="cartesian" else "cartesian"
        self.other_frame=None
        if i<len(self.at_u) and abs(self.at_u[i]-u)<1e-12:
            self.other_frame=self.result[alt]["samples"][i]
        self.dock.view.set_alternate_cursor(self.other_frame["q"] if self.other_frame else None)
        if self.other_frame:
            gap=1000*dist(current["xyz"],self.other_frame["xyz"])
            angles=[abs(degrees(a-b)) for a,b in zip(current["q"],self.other_frame["q"])]
            self.delta.setText(f"同进度 {u:.0%}　端面相距 {gap:.2f} mm　"
                               + "　".join(f"{name} 相差 {v:.2f}°" for name,v in zip(self.result["names"],angles)))
        else:
            self.delta.setText(f"同进度 {u:.0%}　另一条路线在这里没有有效构型。")

    def draw_other(self,o):
        if not self.result:
            return
        if self.other_world:
            o.curve(self.other_world,"#e6bc87",1.9,True)
            if self.other_frame:
                o.marker(self.other_frame["xyz"],"#e6bc87","target",4)
        failure=self.result["cartesian"]["failure"]
        if failure and failure.get("xyz"):
            o.marker(failure["xyz"],"#ff968c","reject",6)
