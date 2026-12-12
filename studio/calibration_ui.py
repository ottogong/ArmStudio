"""棋盘格和 ChArUco 的逐图检测、留出验证与工程内标定保存。"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Event

import cv2 as cv
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .calibration import Board, DICTIONARIES, IMAGE_EXTENSIONS, coverage, detect_views, fit
from .vision import read_image


def spin(lo,hi,start,decimal=False):
    w=W.QDoubleSpinBox() if decimal else W.QSpinBox()
    w.setRange(lo,hi)
    w.setValue(start)
    return w


class CalibrationDialog(W.QDialog):
    def __init__(self,host):
        super().__init__(host)
        self.host=host
        self.setWindowTitle("从图片求相机内参")
        self.resize(1040,645)
        self.executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix="camera-calibration")
        self.cancelled=Event()
        self.task=None
        self.paths=[]
        self.source_mode=""
        self.views=[]
        self.result=None
        self.preview_image=G.QImage()
        outer=W.QVBoxLayout(self)
        top=W.QHBoxLayout()
        self.files=W.QPushButton("选择图片…")
        self.directory=W.QPushButton("选择目录…")
        self.files.clicked.connect(self.pick_files)
        self.directory.clicked.connect(self.pick_folder)
        top.addWidget(self.files)
        top.addWidget(self.directory)
        self.mode=W.QLineEdit()
        self.mode.setPlaceholderText("镜头、分辨率及拍摄模式（可选）")
        top.addWidget(self.mode,1)
        outer.addLayout(top)
        boardrow=W.QHBoxLayout()
        self.kind=W.QComboBox()
        self.kind.addItem("普通棋盘格","chessboard")
        self.kind.addItem("ChArUco","charuco")
        self.dims=W.QLabel()
        self.cols=spin(3,60,9)
        self.rows=spin(3,60,6)
        self.square=spin(.01,10000.,25.,True)
        self.marker=spin(.01,10000.,17.,True)
        self.dictionary=W.QComboBox()
        self.dictionary.addItems(DICTIONARIES)
        self.legacy=W.QCheckBox("旧版偶数行")
        self.marker_title=W.QLabel("标记 mm")
        self.params=[self.kind,self.cols,self.rows,self.square,self.marker,self.dictionary,self.legacy]
        for widget in (self.kind,self.dims,self.cols,W.QLabel("×"),self.rows,W.QLabel("方格 mm"),self.square,
                       self.marker_title,self.marker,self.dictionary,self.legacy):
            boardrow.addWidget(widget)
        boardrow.addStretch()
        outer.addLayout(boardrow)
        self.kind.currentIndexChanged.connect(self.board_changed)
        for w in self.params[1:]:
            sig=(w.valueChanged if isinstance(w,(W.QSpinBox,W.QDoubleSpinBox)) else
                 w.currentIndexChanged if isinstance(w,W.QComboBox) else w.toggled)
            sig.connect(self.board_changed)
        self.table=W.QTableWidget(0,5)
        self.table.setHorizontalHeaderLabels(["图片","用途","角点数","画幅占比","RMS · px"])
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(0,W.QHeaderView.ResizeMode.Stretch)
        for col in range(1,5):
            self.table.horizontalHeader().setSectionResizeMode(col,W.QHeaderView.ResizeMode.ResizeToContents)
        self.table.currentCellChanged.connect(self.show_view)
        self.picture=W.QLabel("选择图片后可查看检测角点")
        self.picture.setAlignment(C.Qt.AlignmentFlag.AlignCenter)
        self.picture.setMinimumSize(120,90)
        self.picture.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Ignored)
        split=W.QSplitter()
        split.addWidget(self.table)
        split.addWidget(self.picture)
        split.setSizes([500,475])
        outer.addWidget(split,1)
        self.status=W.QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(C.Qt.TextFormat.PlainText)
        outer.addWidget(self.status)
        bar=W.QHBoxLayout()
        self.detect=W.QPushButton("检测角点")
        self.solve=W.QPushButton("重新求解")
        self.save=W.QPushButton("保存到工程并应用")
        self.detect.clicked.connect(self.detect_now)
        self.solve.clicked.connect(self.solve_now)
        self.save.clicked.connect(self.save_result)
        for button in (self.detect,self.solve,self.save):
            bar.addWidget(button)
        self.map_view=W.QCheckBox("全图覆盖")
        self.map_view.setToolTip("8 × 6 网格，绿色为拟合角点，蓝色为留出角点")
        self.map_view.toggled.connect(self.show_view)
        bar.addWidget(self.map_view)
        bar.addStretch()
        done=W.QPushButton("关闭")
        done.clicked.connect(self.reject)
        bar.addWidget(done)
        outer.addLayout(bar)
        self.timer=C.QTimer(self,interval=50)
        self.timer.timeout.connect(self.poll)
        self.board_changed()

    def spec(self):
        return Board(self.kind.currentData(),self.cols.value(),self.rows.value(),self.square.value(),
                     self.marker.value(),self.dictionary.currentText(),self.legacy.isChecked())

    def board_changed(self,*_):
        charuco=self.kind.currentData()=="charuco"
        self.dims.setText("方格列×行" if charuco else "内角点列×行")
        for w in (self.marker_title,self.marker,self.dictionary,self.legacy):
            w.setVisible(charuco)
        self.views=[]
        self.result=None
        self.table.setRowCount(0)
        self.preview_image=G.QImage()
        self.picture.setText("检测后可查看逐张角点")
        self.status.setText(f"已选择 {len(self.paths)} 张图片。请核对板型与毫米尺寸。")
        self.controls()

    def controls(self):
        free=self.task is None
        for w in (self.files,self.directory,self.mode,*self.params,self.table):
            w.setEnabled(free)
        self.detect.setEnabled(free and bool(self.paths))
        self.solve.setEnabled(free and bool(self.views))
        self.save.setEnabled(free and self.result is not None)
        self.map_view.setEnabled(free and bool(self.views))

    def pick_files(self):
        paths,_=W.QFileDialog.getOpenFileNames(self,"选择同一镜头模式的标定照片","","图像 (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp)")
        if paths:
            self.set_paths(paths)

    def pick_folder(self):
        folder=W.QFileDialog.getExistingDirectory(self,"选择标定照片目录")
        if folder:
            self.set_paths(sorted(p for p in Path(folder).iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS))

    def set_paths(self,paths):
        self.paths=list(paths)
        if self.mode.text().strip() in ("",self.source_mode):
            self.source_mode=""
            folders={Path(p).parent for p in self.paths}
            if len(folders)==1:
                old=next(iter(folders))/"intrinsics.json"
                if old.is_file():
                    try:
                        meta=json.loads(old.read_text(encoding="utf-8-sig"))
                        if isinstance(meta.get("mode"),str):
                            self.source_mode=meta["mode"]
                    except (OSError,ValueError,AttributeError):
                        pass
            self.mode.setText(self.source_mode)
        self.board_changed()
        if self.paths:
            self.detect_now()

    def launch(self,kind,func,*args):
        self.result=None
        self.job_kind=kind
        self.task=self.executor.submit(func,*args,self.cancelled.is_set)
        self.controls()
        self.status.setText("正在检测板内角点…" if kind=="detect" else "正在拟合内参并独立评估留出图…")
        self.timer.start()

    def detect_now(self):
        self.launch("detect",detect_views,self.paths,self.spec())

    def solve_now(self):
        roles=[self.table.cellWidget(i,1).currentData() for i in range(len(self.views))]
        self.launch("fit",fit,self.views,roles,self.spec(),self.mode.text())

    def role_changed(self,*_):
        self.result=None
        for i in range(len(self.views)):
            self.table.setItem(i,4,W.QTableWidgetItem("—"))
        self.status.setText("用途已改变。请重新求解以更新各图误差。")
        self.show_view()
        self.controls()

    def poll(self):
        if self.task is None or not self.task.done():
            return
        task,self.task=self.task,None
        self.timer.stop()
        try:
            data=task.result()
            if self.job_kind=="detect":
                self.populate(data)
            else:
                self.result=data
                errors={**data["per_view_rms_px"],**data["holdout_per_view_rms_px"],**data["excluded_per_view_rms_px"]}
                for i,v in enumerate(self.views):
                    self.table.setItem(i,4,W.QTableWidgetItem(f"{errors[v.name]:.3f}" if v.name in errors else "—"))
                hold=data["holdout_rms_px"]
                hold_text=f"{hold:.3f} px" if hold is not None else "未设置"
                self.status.setText(f"拟合 {len(data['used_images'])} 张 · RMS {data['rms_px']:.3f} px  /  "
                        f"留出 {len(data['holdout_per_view_rms_px'])} 张 · RMS {hold_text}  /  "
                        f"拟合角点占据 {data['covered_cells_8x6']}/48 个画幅网格，凸包覆盖 {data['coverage_hull_percent']:.1f}%")
        except Exception as exc:
            self.status.setText(f"标定未完成 · {exc}")
        self.controls()

    def populate(self,views):
        self.views=views
        self.table.setRowCount(len(views))
        valid=sum(bool(len(v.uv)) for v in views)
        accepted=0
        for i,v in enumerate(views):
            item=W.QTableWidgetItem(v.name)
            item.setToolTip(str(v.path)+"\n"+v.reason)
            self.table.setItem(i,0,item)
            box=W.QComboBox()
            for text,value in (("拟合","fit"),("留出","holdout"),("排除","exclude")):
                box.addItem(text,value)
            if not len(v.uv):
                box.setCurrentIndex(2)
                box.setEnabled(False)
            else:
                if valid>=7 and (accepted-2)%5==0:
                    box.setCurrentIndex(1)
                accepted+=1
            self.table.setCellWidget(i,1,box)
            box.currentIndexChanged.connect(self.role_changed)
            for col,value in enumerate((str(len(v.uv)),f"{coverage(v.uv,v.size):.1f}%" if len(v.uv) else "—","—"),2):
                self.table.setItem(i,col,W.QTableWidgetItem(value))
        if views:
            self.table.selectRow(0)
            self.show_view()
        self.status.setText(f"检测成功 {valid}/{len(views)} 张。可调整用途，再点击“重新求解”。")

    def show_view(self,*_):
        i=self.table.currentRow()
        if not 0<=i<len(self.views):
            return
        v=self.views[i]
        try:
            if self.map_view.isChecked() and v.size:
                w,h=v.size
                image=np.full((h,w,3),(36,40,44),np.uint8)
                for x in range(1,8):
                    cv.line(image,(w*x//8,0),(w*x//8,h),(88,91,94),1)
                for y in range(1,6):
                    cv.line(image,(0,h*y//6),(w,h*y//6),(88,91,94),1)
                for n,view in enumerate(self.views):
                    box=self.table.cellWidget(n,1)
                    if box is None or box.currentData()=="exclude" or view.size!=v.size:
                        continue
                    color=(90,225,110) if box.currentData()=="fit" else (250,170,85)
                    for x,y in np.rint(view.uv).astype(int):
                        cv.circle(image,(x,y),3,color,-1)
            else:
                image=read_image(v.path)
                for u,y in np.rint(v.uv).astype(int):
                    cv.drawMarker(image,(u,y),(45,230,75),cv.MARKER_CROSS,10,2)
                if len(v.uv):
                    hull=cv.convexHull(v.uv).astype(int)
                    cv.polylines(image,[hull],True,(50,190,255),2)
            h,w=image.shape[:2]
            self.preview_image=G.QImage(image.data,w,h,image.strides[0],G.QImage.Format.Format_BGR888).copy()
            self._fit_picture()
        except (OSError,ValueError,cv.error) as exc:
            self.preview_image=G.QImage()
            self.picture.setText(str(exc))

    def _fit_picture(self):
        if not self.preview_image.isNull():
            self.picture.setPixmap(G.QPixmap.fromImage(self.preview_image).scaled(
                    self.picture.size(),C.Qt.AspectRatioMode.KeepAspectRatio,C.Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,"picture"):
            self._fit_picture()

    def save_result(self):
        if self.result is None:
            return
        try:
            data=dict(self.result)
            data["mode"]=self.mode.text().strip() or "未记录镜头型号、焦段与对焦状态"
            rel=self.host.install_calibration(json.dumps(data,ensure_ascii=False,allow_nan=False,indent=2).encode())
            self.status.setText(f"已应用工程标定 {rel}。视觉实验室可选择“标定去畸变”查看效果。")
        except Exception as exc:
            self.status.setText(f"保存失败 · {exc}")

    def done(self,value):
        self.cancelled.set()
        self.timer.stop()
        self.executor.shutdown(wait=False,cancel_futures=True)
        super().done(value)
