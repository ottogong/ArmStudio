"""实际相机、已有实拍和同步数据集的视觉实验窗口。"""
from multiprocessing import get_context
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .project import atomic_write, local_file
from .vision import bgr_image
from .vision_source import source_worker

POCKET_SAMPLE = Path(__file__).resolve().parents[1] / "assets/pocket3/images/desk.png"


class ImageCanvas(W.QLabel):
    sampled = C.Signal(float, float)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(240,180)
        self.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Expanding)
        self.setAlignment(C.Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet("background:#19242e;color:#e4eef2")
        self.original = None

    def set_frame(self, bgr):
        bgr = bgr_image(bgr)
        h,w = bgr.shape[:2]
        image = G.QImage(bgr.data,w,h,bgr.strides[0],G.QImage.Format.Format_BGR888).copy()
        self.original = G.QPixmap.fromImage(image)
        self._fit()

    def _fit(self):
        if self.original is not None:
            self.setPixmap(self.original.scaled(self.size(),C.Qt.AspectRatioMode.KeepAspectRatio,
                                                C.Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self._fit()

    def mousePressEvent(self,event):
        if self.original is not None and event.button()==C.Qt.MouseButton.LeftButton:
            pix = self.pixmap()
            if pix and pix.width() and pix.height():
                x = (event.position().x()-(self.width()-pix.width())/2)/pix.width()
                y = (event.position().y()-(self.height()-pix.height())/2)/pix.height()
                if 0 <= x < 1 and 0 <= y < 1:
                    self.sampled.emit(x,y)
        super().mousePressEvent(event)


class ImageMonitor(W.QDialog):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.resize(700,530)
        self.canvas = ImageCanvas()
        W.QVBoxLayout(self).addWidget(self.canvas)

    def show_frame(self,title,bgr):
        self.setWindowTitle(f"{title} · Python 图像输出")
        self.canvas.set_frame(bgr)
        self.show()


class VisionWindow(W.QDialog):
    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.project = project
        if isinstance(parent, W.QMainWindow) and getattr(parent, "project", None) is project and hasattr(parent, "viewport"):
            from .block_link import enable_block_sync
            enable_block_sync(parent)
        self.setWindowTitle("视觉实验室 · ArmStudio")
        self.resize(1040,650)
        self.proc = self.pipe = self.source = None
        self.kind = self.custom = None
        self.calibration = None
        self.settings = self.project.root / "vision/lab.json"
        self.playing = self.pending = False
        self.index, self.count, self.rate, self.due = -1, None, 15, 0
        self.result = ""
        main = W.QVBoxLayout(self)
        files = W.QHBoxLayout()
        for title,fn in [("RGB-D 推块样例",self.replay_sample),("打开桌面实拍…", self.sample),("打开媒体或录像包…",self.open_file),
                         ("回放采集目录…",self.open_dataset),("USB 摄像头…",self.open_camera)]:
            button = W.QPushButton(title)
            button.clicked.connect(fn)
            files.addWidget(button)
        self.guided_calibration = W.QPushButton("棋盘格自动标定…")
        self.guided_calibration.setToolTip("用摄像头采集不同角度的棋盘格，计算内参并保存到当前工程")
        self.guided_calibration.clicked.connect(self.open_guided_calibration)
        files.addWidget(self.guided_calibration)
        self.source_label = W.QLabel()
        files.addWidget(self.source_label,1)
        main.addLayout(files)
        tools = W.QHBoxLayout()
        tools.addWidget(W.QLabel("处理器"))
        self.algorithm = W.QComboBox()
        for title,name in [("原始图像","raw"),("ArUco 标记","markers"),("Pocket3 桌面方块","pocket"),
                           ("RGB-D 顶面测量","tops"),("标定去畸变","undistort")]:
            self.algorithm.addItem(title,name)
        self.algorithm.currentIndexChanged.connect(self._algorithm_changed)
        tools.addWidget(self.algorithm)
        custom = W.QPushButton("加载 Python 处理器…")
        custom.clicked.connect(self.load_processor)
        tools.addWidget(custom)
        tools.addStretch()
        self.save = W.QPushButton("保存结果图…")
        self.save.clicked.connect(self.save_image)
        self.export = W.QPushButton("导出测量 JSON…")
        self.export.clicked.connect(self.export_json)
        tools.addWidget(self.save)
        tools.addWidget(self.export)
        main.addLayout(tools)
        split = W.QSplitter()
        self.canvas = ImageCanvas()
        self.canvas.sampled.connect(self.probe)
        self.canvas.setToolTip("暂停后点击画面可读取原始像素；有米制深度时也显示世界坐标。")
        self.measurements = W.QPlainTextEdit()
        self.measurements.setReadOnly(True)
        self.measurements.setPlaceholderText("选择输入后显示处理结果")
        split.addWidget(self.canvas)
        split.addWidget(self.measurements)
        split.setSizes([750,280])
        main.addWidget(split,1)
        bar = W.QHBoxLayout()
        self.play = W.QPushButton("播放")
        self.play.clicked.connect(self.toggle)
        self.step = W.QPushButton("下一帧")
        self.step.clicked.connect(self.next_frame)
        self.slider = W.QSlider(C.Qt.Orientation.Horizontal)
        self.slider.sliderReleased.connect(lambda: self.request_frame(self.slider.value()))
        bar.addWidget(self.play)
        bar.addWidget(self.step)
        bar.addWidget(self.slider,1)
        self.counter = W.QLabel()
        bar.addWidget(self.counter)
        main.addLayout(bar)
        self.status = W.QLabel("可复用已有图像、视频或仿真采集目录")
        calibration_btn = W.QPushButton("实拍标定…")
        calibration_btn.clicked.connect(self.select_calibration)
        tools.insertWidget(2,calibration_btn)
        self.solve_calibration=W.QPushButton("图片求内参…")
        self.solve_calibration.clicked.connect(self.open_calibration)
        tools.insertWidget(3,self.solve_calibration)
        self.plane_window=None
        self.plane_btn=W.QPushButton("平面配准与量测…")
        self.plane_btn.clicked.connect(self.open_plane)
        bar.addWidget(self.plane_btn)
        if self.settings.is_file():
            try:
                config = json.loads(self.settings.read_text(encoding="utf-8-sig"))
                if not isinstance(config, dict):
                    raise ValueError("vision/lab.json 的顶层应为对象")
                if config.get("calibration"):
                    self.calibration = str(local_file(project.root,config["calibration"]))
            except (OSError,ValueError,TypeError) as exc:
                self.status.setText(f"项目视觉标定未载入：{exc}")
        self.status.setWordWrap(True)
        main.addWidget(self.status)
        self.timer = C.QTimer(self,interval=15)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self._controls()

    def _controls(self):
        live = bool(self.proc) and not self.pending
        more = self.count is None or self.index+1 < self.count
        self.play.setEnabled(bool(self.proc) and self.count != 1)
        self.play.setText("暂停" if self.playing else "播放")
        self.step.setEnabled(live and more)
        self.slider.setEnabled(live and bool(self.count and self.count>1))
        self.save.setEnabled(live and self.index>=0)
        self.export.setEnabled(bool(self.result))
        self.plane_btn.setEnabled(not self.pending)

    def _stop(self):
        self.playing = self.pending = False
        if self.pipe is not None:
            try:
                self.pipe.send(("close",None))
            except (OSError,EOFError):
                pass
            self.pipe.close()
        if self.proc is not None:
            self.proc.join(.12)
            if self.proc.is_alive():
                self.proc.terminate()
                self.proc.join(.4)
            if not self.proc.is_alive():
                self.proc.close()
        self.pipe = self.proc = None
        self._controls()

    def _algorithm_changed(self):
        if self.source is not None:
            self.open_source(self.kind,self.source)

    def open_source(self,kind,source,algorithm=None):
        self._stop()
        self.kind,self.source = kind, source
        if algorithm is not None:
            self.algorithm.blockSignals(True)
            self.algorithm.setCurrentIndex(self.algorithm.findData(algorithm))
            self.algorithm.blockSignals(False)
        ctx = get_context("spawn")
        self.pipe, child = ctx.Pipe()
        use_sample_calibration = kind == "image" and Path(source).resolve() == POCKET_SAMPLE
        calibration = None if use_sample_calibration and self.algorithm.currentData()=="pocket" else self.calibration
        self.proc = ctx.Process(target=source_worker,
                                args=(child,kind,source,self.algorithm.currentData(),self.custom,calibration),daemon=True)
        self.proc.start()
        child.close()
        self.index, self.count, self.pending, self.result = -1,None,True,""
        self.measurements.clear()
        self.canvas.original = None
        self.canvas.clear()
        self.source_label.setText(f"DirectShow #{source}" if kind=="usb" else Path(source).name)
        self.status.setText("正在打开输入和处理器…")
        self.counter.clear()
        self._controls()

    def sample(self):
        self.open_file()

    def replay_sample(self):
        path = Path(__file__).resolve().parents[1]/"assets/replays/bench-push.zip"
        self.open_source("dataset",str(path),"tops")

    def open_calibration(self):
        from .calibration_ui import CalibrationDialog
        dialog=CalibrationDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def open_guided_calibration(self):
        from .live_calibration_ui import GuidedDialog
        was_playing = self.playing
        usb = self.source if self.kind == "usb" and self.proc is not None else None
        if usb is not None:
            # DirectShow 的同一台相机一次只交给一个采集进程。
            self._stop()
        else:
            # 保留当前文件、解码器和播放位置。标定完成后继续播放原媒体。
            self.playing = False
            self._controls()
        selected = None
        dialog = None
        try:
            dialog = GuidedDialog(self, self.project.root / "images",
                                  lambda path: self.install_calibration(path.read_bytes(), refresh=self.kind != "usb"),
                                  preferred_index=usb)
            if dialog.exec() == W.QDialog.DialogCode.Accepted:
                selected = dialog.camera_index
        except (OSError, RuntimeError, ValueError) as exc:
            self.status.setText(f"棋盘格自动标定未完成：{exc}")
        finally:
            if dialog is not None:
                dialog.deleteLater()
            if self.isVisible():
                if selected is not None and (self.source is None or self.kind == "usb") and selected != usb:
                    self.open_source("usb", selected, "undistort")
                    self.playing = True
                elif usb is not None:
                    self.open_source("usb", usb)
                    self.playing = was_playing
                elif self.proc is not None:
                    self.playing = was_playing
                self._controls()

    def open_plane(self):
        self.playing=False
        if self.proc and not self.pending and self.index>=0:
            self.pipe.send(("freeze_plane",None))
            self.pending=True
            self._controls()
        elif not self.pending:
            self.show_plane()

    def show_plane(self,image=None,source="",lens=None):
        from .plane_registration_ui import PlaneDialog
        dialog=PlaneDialog(self,image,source,lens)
        self.plane_window=dialog
        dialog.setAttribute(C.Qt.WA_DeleteOnClose)
        dialog.finished.connect(lambda *_:setattr(self,"plane_window",None))
        dialog.open()

    def install_calibration(self,raw,*,refresh=True):
        from .calibration import calibration_arrays
        calibration_arrays(json.loads(raw.decode("utf-8-sig")))
        rel = "vision/calibration-" + sha256(raw).hexdigest()[:12] + ".json"
        settings=json.loads(self.settings.read_text(encoding="utf-8-sig")) if self.settings.is_file() else {}
        if not isinstance(settings,dict):
            raise ValueError("vision/lab.json 的顶层应为对象")
        atomic_write(self.project.root/rel,raw)
        atomic_write(self.settings,json.dumps(dict(settings,calibration=rel),ensure_ascii=False,indent=2).encode("utf8"))
        self.calibration = str(self.project.root/rel)
        if refresh and self.source is not None and self.algorithm.currentData() in ("pocket","undistort"):
            self._algorithm_changed()
        self.status.setText(f"实拍标定已保存到项目 {rel}")
        return rel

    def select_calibration(self):
        path,_ = W.QFileDialog.getOpenFileName(self,"导入相机标定（OpenCV 内参、畸变、图像尺寸）",
                                               str(self.project.root),"JSON (*.json)")
        if not path:
            return
        try:
            self.install_calibration(Path(path).read_bytes())
        except (OSError,KeyError,TypeError,ValueError) as exc:
            self.status.setText(f"无法载入实拍标定：{exc}")

    def probe(self,x,y):
        if self.proc is None or self.pending or self.index<0:
            return
        self.playing = False
        self.pipe.send(("probe",(x,y)))
        self.pending = True
        self._controls()

    def open_file(self):
        path,_ = W.QFileDialog.getOpenFileName(self,"选择图像、视频或录像包",str(self.project.root),
                      "视觉输入 (*.png *.jpg *.jpeg *.bmp *.mp4 *.avi *.mov *.mkv *.zip);;所有文件 (*)")
        if path:
            suffix = Path(path).suffix.lower()
            kind = "dataset" if suffix==".zip" else ("image" if suffix in {".png",".jpg",".jpeg",".bmp"} else "video")
            self.open_source(kind,path,"raw")

    def open_dataset(self):
        path = W.QFileDialog.getExistingDirectory(self,"选择含 frames.jsonl 的采集目录",str(self.project.root/"runs"))
        if path:
            self.open_source("dataset",path,"raw")

    def open_camera(self):
        from cv2_enumerate_cameras import enumerate_cameras
        import cv2
        try:
            devices = list(enumerate_cameras(cv2.CAP_DSHOW))
        except Exception as exc:
            self.status.setText(f"DirectShow 枚举失败：{exc}")
            return
        if not devices:
            self.status.setText("当前没有枚举到 DirectShow 视频设备。Pocket3 请连接 USB 并启用摄像头模式。")
            return
        labels = [f"{d.index} · {d.name}" for d in devices]
        choice, ok = W.QInputDialog.getItem(self,"打开 USB 视频设备","摄像头",labels,0,False)
        if ok:
            self.open_source("usb",devices[labels.index(choice)].index,"raw")

    def load_processor(self):
        path,_ = W.QFileDialog.getOpenFileName(self,"选择含 process_frame(bgr, info) 的 Python 文件",
                                               str(self.project.root),"Python 文件 (*.py)")
        if path:
            self.custom = path
            i = self.algorithm.findData("custom")
            if i<0:
                self.algorithm.addItem("自定义处理器","custom")
                i = self.algorithm.count()-1
            self.algorithm.setItemText(i,Path(path).name)
            if self.algorithm.currentIndex()==i:
                self._algorithm_changed()
            else:
                self.algorithm.setCurrentIndex(i)

    def request_frame(self,index=None):
        if self.pending or self.proc is None:
            return
        self.pipe.send(("read",index))
        self.pending = True
        self._controls()

    def next_frame(self):
        self.playing = False
        self.request_frame()

    def toggle(self):
        self.playing = not self.playing
        if self.playing and self.count and self.index+1>=self.count and not self.pending:
            self.request_frame(0)
        self._controls()

    def poll(self):
        if self.proc is None:
            return
        try:
            if self.pipe.poll():
                kind,*args = self.pipe.recv()
                self.pending = False
                if kind=="ready":
                    self.count,self.rate = args
                    self.slider.setRange(0,max(0,(self.count or 1)-1))
                    self.request_frame(0)
                elif kind=="frame":
                    self.index,bgr,self.result = args
                    self.canvas.set_frame(bgr)
                    self.measurements.setPlainText(self.result)
                    self.slider.setValue(self.index)
                    self.counter.setText(f"帧 {self.index+1} / {self.count or '实时'}")
                    self.status.setText(f"{self.source_label.text()}   ·   {self.algorithm.currentText()}")
                    if self.count is not None and self.index+1>=self.count:
                        self.playing = False
                elif kind=="saved":
                    self.status.setText("已保存 "+args[0])
                elif kind=="probe":
                    self.status.setText(args[0])
                elif kind=="plane_frame":
                    image,camera,lens=args
                    name=str(self.source) if self.kind=="usb" else Path(self.source).name
                    source=f"{self.kind}:{name}"+(f"/{camera}" if camera else "")
                    self.show_plane(image,source,lens)
                elif kind=="end":
                    self.playing = False
                elif kind=="error":
                    self.status.setText("输入或处理器运行出错，可切换算法或重新打开")
                    self.measurements.setPlainText(args[0])
                    self._stop()
                self._controls()
            elif not self.proc.is_alive():
                raise EOFError("视觉进程已退出")
            if self.playing and not self.pending and monotonic()>=self.due:
                self.due = monotonic()+1/self.rate
                self.request_frame()
        except (EOFError,OSError,ValueError) as exc:
            self.status.setText(f"视觉输入已关闭：{exc}")
            self._stop()

    def save_image(self):
        self.playing = False
        path,_ = W.QFileDialog.getSaveFileName(self,"保存完整分辨率结果图",str(self.project.root/"images/frame.png"),"PNG (*.png)")
        if path:
            self.pipe.send(("save",path))
            self.pending = True
        self._controls()

    def export_json(self):
        path,_ = W.QFileDialog.getSaveFileName(self,"导出当前帧测量",str(self.project.root/"runs/measurement.json"),"JSON (*.json)")
        if path:
            try:
                atomic_write(path,(self.result+"\n").encode("utf8"))
            except OSError as exc:
                self.status.setText(str(exc))

    def hideEvent(self,event):
        self._stop()
        self.timer.stop()
        super().hideEvent(event)
