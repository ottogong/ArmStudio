"""Image-plane registration and measurement for a frozen original frame."""
import json
from pathlib import Path

import cv2 as cv
import numpy as np
from PySide6 import QtCore as C, QtWidgets as W

from .plane_registration import chess_rows, desk_rows, load_reference, load_registration, solve
from .vision import bgr_image, read_image
from .vision_ui import ImageCanvas


class PlaneDialog(W.QDialog):
    def __init__(self,lab,raw=None,source="",lens=None):
        super().__init__(lab)
        self.lab=lab
        self.folder=(lab.project.root/"vision/planes").resolve()
        if not self.folder.is_relative_to(lab.project.root.resolve()):
            raise ValueError("平面标定目录须位于工程内")
        self.image=self.lens=self.mapping=self.cross=self.last_saved=None
        self.filling=False
        self.dirty=False
        self.setWindowTitle("平面配准与量测")
        self.resize(1100,700)
        layout=W.QVBoxLayout(self)
        def row(parent=layout):
            r=W.QHBoxLayout()
            parent.addLayout(r)
            return r
        def button(bar,label,func):
            b=W.QPushButton(label)
            b.clicked.connect(func)
            bar.addWidget(b)
            return b
        def number(mn,mx,value,decimals=2):
            s=W.QDoubleSpinBox()
            s.setDecimals(decimals)
            s.setRange(mn,mx)
            s.setValue(value)
            return s
        r=row()
        button(r,"打开原图…",self.choose_image)
        button(r,"打开工程参考图与配准…",lambda:self.choose_saved(True))
        button(r,"在当前图上加载配准…",lambda:self.choose_saved(False))
        self.save_btn=button(r,"保存到工程",self.save)
        self.world_btn=button(r,"机器人世界与路径…",self.open_world)
        self.world_window=None
        r.addStretch()
        self.size_text=W.QLabel()
        r.addWidget(self.size_text)
        self.zoom=W.QComboBox()
        for title,scale in (("适应窗口",0),("原图 100%",1),("原图 200%",2)):
            self.zoom.addItem(title,scale)
        r.addWidget(self.zoom)
        r=row()
        self.source=W.QLineEdit()
        self.source.setPlaceholderText("相机、镜头模式或图像来源")
        self.frame=W.QLineEdit("工装平面 · 请填写原点及 +X、+Y 方向")
        for title,w in (("输入标识",self.source),("工作坐标系",self.frame)):
            r.addWidget(W.QLabel(title))
            r.addWidget(w,1)
        split=W.QSplitter()
        self.canvas=ImageCanvas()
        self.canvas.setText("打开原始图像，或在视觉实验室暂停一帧")
        self.canvas.sampled.connect(self.click_image)
        self.scroller=W.QScrollArea()
        self.scroller.setWidgetResizable(True)
        self.scroller.setWidget(self.canvas)
        self.zoom.currentIndexChanged.connect(self.zoom_image)
        split.addWidget(self.scroller)
        panel=W.QWidget()
        side=W.QVBoxLayout(panel)
        side.setContentsMargins(3,0,0,0)
        r=row(side)
        self.mode=W.QComboBox()
        for k,v in (("登记拟合点","fit"),("登记留出点","check"),("量测图上位置","probe")):
            self.mode.addItem(k,v)
        r.addWidget(self.mode)
        self.X,self.Y=number(-1e7,1e7,0.,3),number(-1e7,1e7,0.,3)
        for label,w in (("X mm",self.X),("Y mm",self.Y)):
            r.addWidget(W.QLabel(label))
            r.addWidget(w)
        self.inverse_btn=button(r,"毫米 → 像素",self.inverse)
        self.table=W.QTableWidget(0,5)
        self.table.setHorizontalHeaderLabels(["用途","u px","v px","X mm","Y mm"])
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.Stretch)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
        self.table.itemChanged.connect(self.changed)
        self.table.currentCellChanged.connect(lambda *_:self.draw() if not self.filling else None)
        side.addWidget(self.table,1)
        r=row(side)
        button(r,"删除选中点",self.remove)
        button(r,"取桌码 7–10",self.markers)
        r.addStretch()
        r=row(side)
        self.cols,self.rows=W.QSpinBox(),W.QSpinBox()
        for w,n in ((self.cols,9),(self.rows,6)):
            w.setRange(3,40)
            w.setValue(n)
        self.pitch=number(.001,1e5,25.,3)
        for lbl,w in (("内角列",self.cols),("行",self.rows),("格长 mm",self.pitch)):
            r.addWidget(W.QLabel(lbl))
            r.addWidget(w)
        button(r,"取棋盘点",self.chess)
        split.addWidget(panel)
        split.setSizes([540,550])
        layout.addWidget(split,1)
        r=row()
        self.lens_label=W.QLabel("原图平面拟合")
        r.addWidget(self.lens_label)
        button(r,"选原尺寸镜头内参…",self.choose_lens)
        button(r,"移除内参",lambda:self.set_lens(None))
        r.addStretch()
        r.addWidget(W.QLabel("最大误差 mm"))
        self.tolerance=number(.001,1e5,2.,3)
        r.addWidget(self.tolerance)
        self.direction=W.QComboBox()
        for title,sign in (("报告实测取向",0),("图像与工作系同向",1),("图像与工作系反向",-1)):
            self.direction.addItem(title,sign)
        r.addWidget(self.direction)
        self.solve_btn=button(r,"拟合并检验留出点",self.fit)
        self.metrics=W.QLabel()
        self.note=W.QLabel("在右侧填写已知 X、Y，再点击原图登记点；拟合至少四点，另留至少一点用于检验。")
        self.note.setWordWrap(True)
        layout.addWidget(self.metrics)
        layout.addWidget(self.note)
        for signal in (self.source.textChanged,self.frame.textChanged,self.tolerance.valueChanged,self.direction.currentIndexChanged):
            signal.connect(self.changed)
        self.controls()
        if raw is not None:
            self.set_image(raw,source,lens)

    def controls(self):
        self.solve_btn.setEnabled(self.image is not None)
        self.save_btn.setEnabled(self.mapping is not None)
        self.inverse_btn.setEnabled(self.mapping is not None)
        self.world_btn.setEnabled(self.mapping is not None and hasattr(self.lab.parentWidget(),"session"))

    def open_world(self):
        from .workbench_plane_world import WorldDialog
        if self.mapping and self.world_window is None:
            try:
                self.world_window=WorldDialog(self)
                self.world_window.setAttribute(C.Qt.WA_DeleteOnClose)
                self.world_window.finished.connect(lambda *_:setattr(self,"world_window",None))
                self.world_window.open()
            except (ValueError,OSError) as exc:
                self.note.setText(str(exc))

    def may_discard(self):
        if not self.dirty:
            return True
        return W.QMessageBox.question(self,"平面配准","放弃尚未保存的点表或配准更改？",
            W.QMessageBox.Discard|W.QMessageBox.Cancel,W.QMessageBox.Cancel)==W.QMessageBox.Discard

    def changed(self,*_):
        if self.filling:
            return
        self.dirty=True
        self.mapping=self.cross=None
        self.metrics.clear()
        self.note.setText("点表或输入条件有变化，请重新拟合并检验。")
        self.controls()
        self.draw()

    def zoom_image(self,*_):
        if self.image is None:
            return
        scale=self.zoom.currentData()
        if scale:
            self.scroller.setWidgetResizable(False)
            h,w=self.image.shape[:2]
            self.canvas.setFixedSize(w*scale,h*scale)
        else:
            self.canvas.setMinimumSize(240,180)
            self.canvas.setMaximumSize(16777215,16777215)
            self.scroller.setWidgetResizable(True)
        self.draw()

    def set_image(self,raw,source,lens=None):
        self.filling=True
        self.image=bgr_image(raw).copy()
        self.mapping=self.cross=None
        self.table.setRowCount(0)
        self.mode.setCurrentIndex(self.mode.findData("fit"))
        self.source.setText(source)
        self.frame.setText("工装平面")
        self.lens=lens
        self.lens_label.setText("已用原尺寸镜头内参" if lens else "原图平面拟合")
        self.size_text.setText(f"冻结原图 {raw.shape[1]} × {raw.shape[0]} px")
        self.metrics.clear()
        self.filling=self.dirty=False
        self.note.setText("请注明坐标系与轴向，再登记具有独立毫米依据的点。")
        self.controls()
        self.zoom_image()

    def choose_image(self):
        path,_=W.QFileDialog.getOpenFileName(self,"选择原始图像",str(self.lab.project.root),"图像 (*.png *.jpeg *.jpg *.bmp *.tif *.tiff)")
        if path and self.may_discard():
            try:
                self.set_image(read_image(path),"image:"+Path(path).name)
            except (ValueError,OSError,cv.error) as exc:
                self.note.setText(str(exc))

    def choose_saved(self,reference):
        path,_=W.QFileDialog.getOpenFileName(self,"选择工程平面配准",str(self.folder),"配准 (*.json)")
        if path:
            self.open_saved(path,reference)

    def open_saved(self,path,reference=False):
        try:
            if reference:
                image,m=load_reference(path)
            else:
                if self.image is None:
                    raise ValueError("请先打开要量测的原图")
                image=self.image
                m=load_registration(path,image,self.source.text())
            if not self.may_discard():
                return False
            self.set_image(image,m.identity["source"],m.lens)
            self.filling=True
            self.frame.setText(m.frame)
            self.tolerance.setValue(m.tolerance_mm)
            self.direction.setCurrentIndex(self.direction.findData(m.orientation))
            self.fill_rows(m.rows)
            self.filling=False
            self.show_result(m)
            self.dirty=False
            self.note.setText("已载入并重新核验该原图的配准")
            return True
        except (TypeError,ValueError,KeyError,OSError,cv.error) as exc:
            self.note.setText(str(exc))
            return False

    def choose_lens(self):
        path,_=W.QFileDialog.getOpenFileName(self,"选择该相机模式的镜头内参",str(self.lab.project.root/"vision"),"内参 (*.json)")
        if path:
            try:
                from .calibration import calibration_arrays
                lens=json.loads(Path(path).read_text(encoding="utf-8-sig"))
                calibration_arrays(lens)
                self.set_lens(lens)
            except (ValueError,OSError,KeyError,TypeError) as exc:
                self.note.setText(str(exc))

    def set_lens(self,lens):
        self.lens=lens
        self.lens_label.setText("已用原尺寸镜头内参" if lens else "原图平面拟合")
        self.changed()

    def values(self):
        return [[self.table.cellWidget(i,0).currentData(), *[float(self.table.item(i,j).text()) for j in range(1,5)]]
                for i in range(self.table.rowCount())]

    def append(self,row):
        i=self.table.rowCount()
        self.table.insertRow(i)
        w=W.QComboBox()
        w.addItem("拟合","fit")
        w.addItem("留出","check")
        w.setCurrentIndex(w.findData(row[0]))
        w.currentIndexChanged.connect(self.changed)
        self.table.setCellWidget(i,0,w)
        for j,value in enumerate(row[1:],1):
            self.table.setItem(i,j,W.QTableWidgetItem(format(value,".13g")))

    def fill_rows(self,rows):
        previous=self.filling
        self.filling=True
        self.table.setRowCount(0)
        for row in rows:
            self.append(row)
        self.filling=previous

    def click_image(self,x,y):
        if self.image is None:
            return
        h,w=self.image.shape[:2]
        u,v=min(w-1,int(x*w)),min(h-1,int(y*h))
        role=self.mode.currentData()
        if role=="probe":
            try:
                if not self.mapping:
                    raise ValueError("请先通过留出点检验")
                X,Y=self.mapping.xy_mm([[u,v]])[0]
                self.cross=(u,v)
                self.note.setText(f"({u}, {v}) px → ({X:.3f}, {Y:.3f}) mm · {self.mapping.frame}")
                self.draw()
            except ValueError as exc:
                self.note.setText(str(exc))
        else:
            self.filling=True
            self.append([role,u,v,self.X.value(),self.Y.value()])
            self.filling=False
            self.changed()

    def inverse(self):
        try:
            if not self.mapping:
                return
            u,v=self.mapping.pixels([[self.X.value(),self.Y.value()]])[0]
            self.cross=(u,v)
            self.note.setText(f"({self.X.value():g}, {self.Y.value():g}) mm → ({u:.3f}, {v:.3f}) px")
            self.draw()
        except ValueError as exc:
            self.note.setText(str(exc))

    def remove(self):
        i=self.table.currentRow()
        if i>=0:
            self.table.removeRow(i)
            self.changed()

    def auto(self,mode):
        if self.image is None:
            return
        try:
            if mode=="chess":
                rows=chess_rows(self.image,self.cols.value(),self.rows.value(),self.pitch.value())
                name="棋盘局部 · 首内角为原点，列递增为 +X，行递增为 +Y"
                msg=f"已取 {len(rows)} 个内角。外圈拟合，全部内点留出；请核对图中编号与棋盘方向。"
            else:
                rows=desk_rows(self.image)
                name="原四码名义桌面 · 8/9 中点为原点，+X 向 9，+Y 向 7"
                msg="已登记 4 个桌码指定角。请另量一个或多个桌面内点作留出，再拟合。"
            if self.table.rowCount() and not self.may_discard():
                return
            self.fill_rows(rows)
            self.frame.setText(name)
            self.changed()
            self.note.setText(msg)
        except (OSError,ValueError,cv.error) as exc:
            self.note.setText(str(exc))

    def chess(self):
        self.auto("chess")

    def markers(self):
        self.auto("markers")

    def fit(self):
        try:
            m=solve(self.image,self.source.text(),self.frame.text(),self.values(),self.tolerance.value(),
                    self.direction.currentData(),self.lens)
            self.show_result(m)
            self.note.setText("检验通过。点图可量测平面位置，输入 X、Y 可反查原图像素。")
        except (ValueError,TypeError,KeyError,cv.error,np.linalg.LinAlgError) as exc:
            self.mapping=None
            self.metrics.clear()
            self.controls()
            self.draw()
            self.note.setText(str(exc))

    def show_result(self,m):
        self.mapping=m
        f,h=m.metrics["fit"],m.metrics["check"]
        self.metrics.setText(f"拟合 {f['count']} 点 · RMS {f['rms_mm']:.3f} mm     留出 {h['count']} 点 · RMS {h['rms_mm']:.3f} mm，"
                             f"最大 {h['max_mm']:.3f} mm / {h['max_px']:.3f} px     取向{'同向' if m.sign==1 else '反向'}")
        self.mode.setCurrentIndex(self.mode.findData("probe"))
        self.controls()
        self.draw()

    def draw(self):
        if self.image is None:
            return
        picture=self.image.copy()
        try:
            points=self.values()
        except (ValueError,AttributeError):
            points=[]
        scale=max(.42,min(1.4,picture.shape[1]/1500))
        for i,(role,u,v,_,_) in enumerate(points,1):
            if not (0<=u<picture.shape[1] and 0<=v<picture.shape[0]):
                continue
            center=(int(round(u)),int(round(v)))
            color=(35,210,120) if role=="fit" else (20,160,255)
            cv.circle(picture,center,4,color,2,cv.LINE_AA)
            if len(points)<=18 or i==1 or i==self.table.currentRow()+1 or self.zoom.currentData():
                cv.putText(picture,str(i),(center[0]+5,center[1]-3),cv.FONT_HERSHEY_SIMPLEX,scale,color,1,cv.LINE_AA)
        m=self.mapping
        if m:
            hull=m.hull[:,0,:]
            boundary=np.vstack([a+(b-a)*np.linspace(0,1,15,endpoint=False)[:,None] for a,b in zip(hull,np.roll(hull,-1,axis=0))])
            cv.polylines(picture,[np.rint(m.original(boundary)).astype(np.int32)],True,(35,210,120),2,cv.LINE_AA)
            world=np.asarray([[r[3],r[4]] for r in m.rows if r[0]=="fit"])
            center=world.mean(axis=0)
            delta=min(np.ptp(world,axis=0))*.12
            try:
                tips=np.rint(m.pixels([center,center+[delta,0],center+[0,delta]])).astype(int)
                for tip,name in zip(tips[1:],("+X","+Y")):
                    cv.arrowedLine(picture,tuple(tips[0]),tuple(tip),(240,220,40),2,cv.LINE_AA,tipLength=.2)
                    cv.putText(picture,name,tuple(tip),cv.FONT_HERSHEY_SIMPLEX,scale,(240,220,40),2)
            except ValueError:
                pass
            try:
                origin=tuple(np.rint(m.pixels([[0.,0.]])[0]).astype(int))
                cv.drawMarker(picture,origin,(255,225,40),markerSize=12,thickness=2)
                cv.putText(picture,"O",origin,cv.FONT_HERSHEY_SIMPLEX,scale,(255,225,40),2)
            except ValueError:
                pass
        if self.cross:
            cv.drawMarker(picture,tuple(round(v) for v in self.cross),(255,65,255),markerSize=18,thickness=2)
        self.canvas.set_frame(picture)

    def save(self):
        try:
            if self.mapping:
                self.last_saved=self.mapping.save(self.folder,self.image)
                self.dirty=False
                self.note.setText("工程配准与原始参考图已保存 · "+self.last_saved.name)
        except (OSError,ValueError,cv.error) as exc:
            self.note.setText(str(exc))

    def reject(self):
        if self.may_discard():
            super().reject()
