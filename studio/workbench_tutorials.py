"""内嵌播放随安装附带的 V2 操作影片。"""
from bisect import bisect_right
import json
from pathlib import Path
from time import monotonic

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .workbench_examples import ScenePreview


MOVIES = (("v2-waypoints","拖动末端与整段试走"),("v2-gamepad","屏幕手柄与示教复演"),
          ("v2-cspace","端面圆弧与双轴构型空间"),("v2-compare","同起终点的两种直线"),
          ("v2-tangent","沿构型横线走，圆弧切向怎样转"),("v2-recovery","手柄窗最小化后，怎样找回和留记录"))


class TutorialWindow(W.QDialog):
    def __init__(self,parent):
        super().__init__(parent)
        self.folder=Path(__file__).resolve().parents[1]/"assets"/"tutorials"
        self.reader=None
        self.timer=C.QTimer(self)
        self.timer.setTimerType(C.Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.advance)
        self.setObjectName("tutorialWindow")
        self.setWindowTitle("V2 操作短片 · ArmStudio")
        self.setSizeGripEnabled(True)
        area=self.screen().availableGeometry()
        self.resize(min(880,area.width()-32),min(640,area.height()-64))
        outer=W.QVBoxLayout(self)
        self.pick=W.QComboBox()
        self.pick.setObjectName("tutorialSelect")
        self.pick.setAccessibleName("操作短片")
        for name,title in MOVIES:
            self.pick.addItem(title,name)
        outer.addWidget(self.pick)
        self.image=ScenePreview()
        self.image.empty_text="影片封面未安装"
        self.image.setObjectName("tutorialFrame")
        self.image.setMinimumSize(150,80)
        self.image.setMaximumHeight(16777215)
        outer.addWidget(self.image,1)
        self.caption=W.QLabel()
        self.caption.setObjectName("tutorialCaption")
        self.caption.setWordWrap(True)
        self.caption.setTextFormat(C.Qt.TextFormat.PlainText)
        self.caption.setMinimumHeight(self.fontMetrics().lineSpacing()*2)
        outer.addWidget(self.caption)
        transport=W.QHBoxLayout()
        self.play=W.QPushButton("播放")
        self.play.setObjectName("tutorialPlay")
        self.play.setAutoDefault(False)
        self.play.setStyleSheet("QPushButton:enabled {background:#145da5;color:white;border-color:#104f8f;}")
        self.play.clicked.connect(self.toggle)
        transport.addWidget(self.play)
        self.seek=W.QSlider(C.Qt.Orientation.Horizontal)
        self.seek.setObjectName("tutorialSeek")
        self.seek.setAccessibleName("影片进度")
        self.seek.sliderPressed.connect(self.pause)
        self.seek.valueChanged.connect(self.scrub)
        transport.addWidget(self.seek,1)
        self.clock=W.QLabel()
        transport.addWidget(self.clock)
        outer.addLayout(transport)
        files=W.QHBoxLayout()
        self.external=W.QPushButton("用系统播放器打开")
        self.external.setObjectName("tutorialExternal")
        self.external.clicked.connect(lambda:self.open_local(self.file))
        self.folder_button=W.QPushButton("所在文件夹")
        self.folder_button.setObjectName("tutorialFolder")
        self.folder_button.clicked.connect(lambda:self.open_local(self.folder))
        for b in (self.external,self.folder_button):
            b.setAutoDefault(False)
            files.addWidget(b)
        files.addStretch()
        outer.addLayout(files)
        self.notice=W.QLabel()
        self.notice.setTextFormat(C.Qt.TextFormat.PlainText)
        self.notice.setWordWrap(True)
        self.notice.hide()
        outer.addWidget(self.notice)
        self.path=W.QLineEdit()
        self.path.setObjectName("tutorialFilePath")
        self.path.setAccessibleName("影片原文件路径，可复制")
        self.path.setReadOnly(True)
        self.path.hide()
        outer.addWidget(self.path)
        self.pick.currentIndexChanged.connect(self.select)
        self.select()

    def pause(self):
        self.timer.stop()
        self.play.setText("播放")

    def release(self):
        self.pause()
        if self.reader:
            self.reader.close()
            self.reader=None

    def select(self):
        self.release()
        self.cover=True
        self.file=self.folder/(self.pick.currentData()+".mp4")
        self.image.frame=G.QPixmap(str(self.file.with_suffix(".jpg")))
        self.image.update()
        self.path.setText(str(self.file))
        self.path.setCursorPosition(0)
        self.path.hide()
        self.notice.hide()
        self.external.setEnabled(self.file.is_file())
        self.external.setToolTip(str(self.file))
        self.folder_button.setEnabled(self.folder.is_dir())
        self.folder_button.setToolTip(str(self.folder))
        self.play.setEnabled(self.file.is_file())
        self.index,self.frames,self.fps=0,0,15.
        self.starts,self.titles=[],[]
        try:
            info=json.loads(self.file.with_suffix(".json").read_bytes())
            fps,count=float(info["fps"]),int(info["frames"])
            if 0<fps<=240 and 0<count<2**31:
                chapters=sorted((int(item["frame"]),str(item["caption"])) for item in info["chapters"])
                self.frames,self.fps=count,fps
                self.starts=[frame for frame,_ in chapters]
                self.titles=[text for _,text in chapters]
        except (OSError,ValueError,TypeError,KeyError,OverflowError):
            pass  # The MP4 also has its own timing; the chapter list is optional.
        self.controls()
        self.readout()
        if not self.file.is_file():
            self.feedback("未找到这部影片。安装资源中应包含下方的 MP4。")

    def controls(self):
        with C.QSignalBlocker(self.seek):
            self.seek.setRange(0,max(0,self.frames-1))
            self.seek.setValue(self.index)
        self.seek.setEnabled(self.frames>1 and self.play.isEnabled())

    def readout(self):
        def clock(seconds):
            return f"{int(seconds)//60}:{int(seconds)%60:02d}"
        total=clock(self.frames/self.fps) if self.frames else "—"
        self.clock.setText(f"封面 · {total}" if self.cover else f"{clock(self.index/self.fps)} / {total}")
        chapter=bisect_right(self.starts,self.index)-1
        self.caption.setText(self.titles[chapter] if chapter>=0 else "")
        self.caption.setVisible(not self.cover and self.width()<760 and chapter>=0)

    def feedback(self,message):
        self.notice.setText(message)
        self.notice.show()
        self.path.show()
        self.path.setToolTip(self.path.text())

    def open_local(self,path):
        self.pause()
        if path.exists() and G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(path))):
            self.path.show()
            return
        msg=("系统未能打开影片。可在这里点「播放」，或到所在文件夹打开原文件。"
             if path==self.file else "系统未能打开文件夹。可复制下方原文件路径。")
        self.feedback(msg)
        self.path.setFocus()
        self.path.selectAll()

    def frame(self,index):
        try:
            if self.reader is None:
                from .vision_source import Input
                self.reader=Input("video",self.file)
                if not self.reader.count or self.reader.count<=0:
                    raise ValueError("无法读取影片帧数")
                self.frames,self.fps=self.reader.count,self.reader.fps
                self.controls()
            index=max(0,min(index,self.frames-1))
            result=self.reader.read(index)
            if result is None:
                raise ValueError("无法解码此帧")
            bgr=result["bgr"]
            h,w=bgr.shape[:2]
            qimage=G.QImage(bgr.data,w,h,bgr.strides[0],G.QImage.Format.Format_BGR888)
            self.image.frame=G.QPixmap.fromImage(qimage)
            self.image.update()
        except Exception as exc:
            self.release()
            self.play.setEnabled(False)
            self.seek.setEnabled(False)
            self.feedback(f"内嵌播放不可用，可打开原文件。{exc}")
            return False
        self.index=index
        self.cover=False
        with C.QSignalBlocker(self.seek):
            self.seek.setValue(index)
        self.readout()
        return True

    def scrub(self,index):
        self.pause()
        self.frame(index)

    def toggle(self):
        if self.timer.isActive():
            self.pause()
            return
        if not self.frame(0 if self.index>=self.frames-1 else self.index):
            return
        self.notice.hide()
        self.path.hide()
        self.origin=monotonic()-self.index/self.fps
        self.play.setText("暂停")
        self.timer.start(max(1,round(1000/self.fps)))

    def advance(self):
        if self.isMinimized() or self.parentWidget().isMinimized() or not self.isVisible():
            self.pause()
            return
        index=min(self.frames-1,int((monotonic()-self.origin)*self.fps))
        if index!=self.index:
            self.frame(index)
        if self.index==self.frames-1:
            self.pause()

    def hideEvent(self,event):
        self.release()
        super().hideEvent(event)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,"cover"):
            self.readout()
