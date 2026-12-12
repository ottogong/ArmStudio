"""以度或弧度输入构型直线的两端。所有现场计算仍发生在冻结副本中。"""
from math import degrees,isfinite,radians

from PySide6 import QtCore as C,QtWidgets as W


class AngleDialog(W.QDialog):
    def __init__(self,dock,space):
        super().__init__(dock)
        self.dock=dock
        self.key=dock.identity()
        self.names=tuple(space.names)
        self.limits=space.limits
        self.unit=0
        self.setWindowTitle("按角度预览构型直线")
        self.setAttribute(C.Qt.WA_DeleteOnClose)
        box=W.QVBoxLayout(self)
        hint=W.QLabel("输入起点和终点可以比较关节直线与三维端面轨迹。预览不会改变仿真或驱动目标。")
        hint.setWordWrap(True)
        box.addWidget(hint)
        top=W.QHBoxLayout()
        top.addWidget(W.QLabel("输入单位"))
        self.units=W.QComboBox()
        self.units.setObjectName("cspaceAngleUnit")
        self.units.addItems(["度 (°)","弧度 (rad)"])
        top.addWidget(self.units)
        top.addStretch()
        box.addLayout(top)
        self.fields=[]
        self.bounds=[]
        self.rendered={}
        grid=W.QGridLayout()
        box.addLayout(grid)
        for col,label in enumerate(["关节","起点","终点","可用范围"]):
            grid.addWidget(W.QLabel(label),0,col)
        for i,name in enumerate(space.names):
            grid.addWidget(W.QLabel(name),i+1,0)
            row=[]
            for j,title in enumerate(("起点","终点")):
                edit=W.QLineEdit()
                edit.setObjectName(f"configurationAngle{i}{j}")
                edit.setAccessibleName(f"{name} {title}角度")
                edit.textChanged.connect(self.validate)
                grid.addWidget(edit,i+1,j+1)
                row.append(edit)
            self.fields.append(row)
            bound=W.QLabel()
            self.bounds.append(bound)
            grid.addWidget(bound,i+1,3)
        actions=W.QHBoxLayout()
        self.feedback=W.QPushButton("取当前反馈为起点")
        self.feedback.clicked.connect(self.use_feedback)
        self.swap=W.QPushButton("互换起点和终点")
        self.swap.clicked.connect(self.swap_ends)
        actions.addWidget(self.feedback)
        actions.addWidget(self.swap)
        actions.addStretch()
        box.addLayout(actions)
        self.message=W.QLabel()
        self.message.setWordWrap(True)
        box.addWidget(self.message)
        buttons=W.QDialogButtonBox(W.QDialogButtonBox.Ok|W.QDialogButtonBox.Cancel)
        self.go=buttons.button(W.QDialogButtonBox.Ok)
        self.go.setObjectName("configurationAnglePreview")
        self.go.setText("预览")
        buttons.button(W.QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.apply)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
        last=dock.knots[-1] if dock.line else space.start
        first=dock.knots[0] if dock.line else space.start
        self.fill(first,last)
        self.units.currentIndexChanged.connect(self.switch)
        self.fields[0][1].setFocus()
        self.fields[0][1].selectAll()

    def number(self,r):
        v=r if self.unit else degrees(r)
        return f"{v:.8f}".rstrip("0").rstrip(".") if v else "0"

    def fill(self,a,b):
        suffix="rad" if self.unit else "°"
        for i,row in enumerate(self.fields):
            lo,hi=self.limits[i]
            self.bounds[i].setText(f"{self.number(lo)} ～ {self.number(hi)} {suffix}")
            for j,edit in enumerate(row):
                rad=(a,b)[j][i]
                text=self.number(rad)
                self.rendered[i,j]=(text,rad)
                with C.QSignalBlocker(edit):
                    edit.setText(text)
        self.validate()

    def values(self,*,within=True):
        result=[[],[]]
        for i,row in enumerate(self.fields):
            lo,hi=self.limits[i]
            for j,edit in enumerate(row):
                text=edit.text().strip()
                original=self.rendered.get((i,j))
                try:
                    v=float(text)
                    if original and text==original[0]:
                        rad=original[1]
                    elif v==float(self.number(lo)):
                        rad=lo
                    elif v==float(self.number(hi)):
                        rad=hi
                    else:
                        rad=v if self.unit else radians(v)
                    if not isfinite(rad):
                        raise ValueError
                except (ValueError,OverflowError):
                    raise ValueError(f"{self.names[i]} 的{('起点','终点')[j]}需要一个有限数值。") from None
                if within and not lo<=rad<=hi:
                    raise ValueError(f"{self.names[i]} 的{('起点','终点')[j]}超出可用范围 {self.bounds[i].text()}。")
                result[j].append(rad)
        return result

    def notice(self,text,valid):
        self.go.setEnabled(valid)
        self.message.setText(text)
        self.message.setStyleSheet("color:#252a30;" if valid else "color:#962f26;")

    def validate(self,*_):
        try:
            a,b=self.values()
            if a==b:
                mode="两个构型重合，端点保持原位。"
            elif a[1]==b[1]:
                mode=f"固定 {self.names[1]}，构型图为水平线。"
            elif a[0]==b[0]:
                mode=f"固定 {self.names[0]}，构型图为竖线。"
            else:
                mode="两个关节同时转动，构型图为斜直线。"
            self.notice(mode,True)
        except ValueError as exc:
            self.notice(str(exc),False)

    def switch(self,index):
        try:
            a,b=self.values(within=False)
        except ValueError as exc:
            with C.QSignalBlocker(self.units):
                self.units.setCurrentIndex(self.unit)
            self.notice(str(exc)+" 请修正后切换单位。",False)
            return
        self.unit=index
        self.fill(a,b)

    def swap_ends(self):
        try:
            a,b=self.values(within=False)
            self.fill(b,a)
        except ValueError as exc:
            self.notice(str(exc),False)

    def use_feedback(self):
        try:
            if self.key!=self.dock.identity():
                raise ValueError("模型或工程已改变，请重新打开角度输入。")
            start=self.dock.snapshot().start
            for i,q in enumerate(start):
                text=self.number(q)
                self.rendered[i,0]=(text,q)
                with C.QSignalBlocker(self.fields[i][0]):
                    self.fields[i][0].setText(text)
            self.validate()
        except (ValueError,RuntimeError) as exc:
            self.notice(str(exc),False)

    def apply(self):
        try:
            if self.key!=self.dock.identity():
                raise ValueError("模型或工程已改变，请重新打开角度输入。")
            space=self.dock.snapshot()
            if tuple(space.names)!=self.names:
                raise ValueError("参与关节已改变，请重新打开角度输入。")
            self.dock.show_segments(space,self.values(),"输入角度")
        except (ValueError,RuntimeError) as exc:
            self.notice(str(exc),False)
        else:
            self.accept()
