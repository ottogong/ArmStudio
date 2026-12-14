"""当前工作台的本机方块入口。锁文件仅用于发现窗口，方块只走同一用户的 Qt 本机管道。"""
import json
import os
from uuid import uuid4

from PySide6 import QtCore as C, QtWidgets as W, QtNetwork as N

from .example_workspace import settings_directory

MAX_PACKET = 65536
PREFIX = "ArmStudio-blocks-"


def directory():
    return settings_directory() / "block-receivers"


def encode(record):
    data = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    if len(data) > MAX_PACKET:
        raise ValueError("方块数据超出单帧上限")
    return data


def packets(peer):
    while peer.canReadLine():
        data = bytes(peer.readLine(MAX_PACKET + 1))
        if len(data) > MAX_PACKET or not data.endswith(b"\n"):
            raise ValueError("方块数据过长")
        obj = json.loads(data)
        if not isinstance(obj, dict):
            raise ValueError("无效的方块消息")
        yield obj
    if peer.bytesAvailable() >= MAX_PACKET:
        raise ValueError("未完成的方块消息过长")


class BlockReceiver(C.QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.clients = set()
        self.name = PREFIX + uuid4().hex
        self.server = N.QLocalServer(self)
        self.server.setSocketOptions(N.QLocalServer.UserAccessOption)
        self.server.newConnection.connect(self.accept)
        directory().mkdir(parents=True, exist_ok=True)
        self.lock = C.QLockFile(str(directory() / (self.name + ".lock")))
        if not self.server.listen(self.name):
            raise OSError(self.server.errorString())
        if not self.lock.tryLock(0):
            self.server.close()
            raise OSError("无法登记本机方块接收窗口")
        self.root = None
        self.describe()
        window.windowTitleChanged.connect(self.describe)
        self.poll = C.QTimer(self, interval=1500)
        self.poll.timeout.connect(self.describe)
        self.poll.start()
        W.QApplication.instance().aboutToQuit.connect(self.close)

    def close(self):
        self.poll.stop()
        self.server.close()
        if self.lock.isLocked():
            self.lock.unlock()
        for peer in list(self.clients):
            peer.abort()

    def describe(self):
        root = str(self.window.project.root)
        if root == self.root:
            return
        self.root = root
        self.token = uuid4().hex
        self.hello = encode(dict(type="desk-v1", token=self.token, pid=os.getpid(), project=root,
                                 name=self.window.project.data.get("name", self.window.project.root.name)))
        for peer in list(self.clients):
            peer.write(self.hello)

    def accept(self):
        self.describe()
        while self.server.hasPendingConnections():
            peer = self.server.nextPendingConnection()
            if len(self.clients) >= 8:
                peer.abort()
                peer.deleteLater()
                continue
            peer.setReadBufferSize(MAX_PACKET+1)
            self.clients.add(peer)
            peer.disconnected.connect(lambda p=peer: self.clients.discard(p))
            peer.disconnected.connect(peer.deleteLater)
            peer.readyRead.connect(lambda p=peer: self.receive(p))
            peer.write(self.hello)

    def receive(self, peer):
        try:
            for msg in packets(peer):
                self.describe()
                try:
                    if msg.get("type") != "replace-blocks-v1" or msg.get("token") != self.token:
                        raise ValueError("目标工程已变化，请核对后重新冻结")
                    if not self.window.isVisible() or W.QApplication.activeModalWidget() is not None:
                        raise RuntimeError("请先返回 ArmStudio 主窗口并完成当前对话框")
                    from .block_sync import apply_blocks
                    count = apply_blocks(self.window, msg["rows"])
                    peer.write(encode(dict(type="result", count=count)))
                except Exception as exc:
                    peer.write(encode(dict(type="result", error=str(exc)[:400] or "同步失败")))
        except (ValueError, RecursionError):
            peer.abort()


def enable_block_sync(window):
    """可从工作台启动或稍后打开的视觉工具接入，同一窗口只登记一次。"""
    if getattr(window, "block_receiver", None) is None:
        try:
            window.block_receiver = BlockReceiver(window)
        except OSError as exc:
            window.statusBar().showMessage(f"方块接收未启用 · {exc}", 12000)
