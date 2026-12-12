"""Select whether an open monitor is allowed to share its passive stream with this session."""
from pathlib import Path

from PySide6 import QtCore as C, QtWidgets as W

from .encoder_pose import calibration_model, load_profile


class BoardSharePanel(W.QGroupBox):
    def __init__(self, session_provider, parent):
        super().__init__("板载编码器 · 工程 Python", parent)
        self.get_session = session_provider
        self.feed = self.bound = None
        layout = W.QGridLayout(self)
        self.share = W.QCheckBox("共享给本工程 F5")
        self.share.setObjectName("shareBoardEncoders")
        self.share.setToolTip("让当前工程脚本用 arm.board_encoders() 读取这个连接的 MT6701 反馈")
        self.assembly = W.QLineEdit()
        self.assembly.setPlaceholderText("标定文件中的装配标识")
        self.profile = W.QPushButton("选择角度标定…")
        self.clear = W.QPushButton("清除标定")
        self.status = W.QLabel()
        self.status.setWordWrap(True)
        for column, widget in enumerate((self.share,self.assembly,self.profile,self.clear)):
            layout.addWidget(widget,0,column)
        layout.addWidget(self.status,1,0,1,4)
        self.share.toggled.connect(self.toggle)
        self.assembly.textChanged.connect(self.clear_profile)
        self.profile.clicked.connect(self.choose)
        self.clear.clicked.connect(self.clear_profile)
        self.timer = C.QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def new_connection(self, feed):
        self.share.setChecked(False)
        self.feed = feed
        self.assembly.clear()
        self.refresh()

    def toggle(self, enabled):
        if self.bound is not None and self.bound.board_feed is self.feed:
            self.bound.board_feed = None
        if self.bound is not None and self.feed:
            self.feed.set_calibration()
        self.bound = None
        session = self.get_session()
        if enabled and self.feed and self.feed.connected and session is not None:
            self.bound = session
            session.board_feed = self.feed
        elif enabled:
            self.share.setChecked(False)
        self.refresh()

    def clear_profile(self):
        if self.feed:
            self.feed.set_calibration()
        self.refresh()

    def choose(self):
        if self.bound is not None:
            path,_ = W.QFileDialog.getOpenFileName(self,"选择本装配的编码器标定",str(self.bound.project.root),"JSON (*.json)")
            if path:
                self.apply_profile(Path(path))

    def apply_profile(self, path):
        self.refresh()
        if self.bound is None or not self.feed or not self.feed.connected:
            return
        try:
            model = calibration_model(self.bound.engine)
            axes = load_profile(path,model,self.feed,self.assembly.text())
            self.feed.set_calibration(axes,model.limits,model_sha256=model.sha256,assembly=self.assembly.text().strip())
        except (ValueError,OSError) as exc:
            self.feed.set_calibration(error=str(exc))
        self.refresh()

    def refresh(self):
        session = self.get_session()
        if self.bound is not None and self.bound is not session:
            self.share.setChecked(False)
        connected = bool(self.feed and self.feed.connected)
        self.share.setEnabled((session is not None and connected) or self.share.isChecked())
        for w in (self.assembly,self.profile,self.clear):
            w.setEnabled(self.bound is not None and connected)
        if self.bound is None:
            self.status.setText("连接后勾选共享，脚本即可读取原码。需要模型关节角时再选择角度标定。")
            return
        data = self.feed.snapshot()
        state = data["reason"] or f"板时钟 {data['board_ms']} ms，帧 {data['seq']}"
        calibration = data["calibration_reason"] or "已载入轴标定"
        self.status.setText(f"{self.feed.port} · {state} · {calibration}")
