"""脚本读标准输入时，在现有输出区下方接受一行或文件结束。"""
from PySide6 import QtWidgets as W


class ScriptInputBar(W.QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.request = None
        row = W.QHBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 0)
        row.addWidget(W.QLabel("标准输入"))
        self.field = W.QLineEdit()
        self.field.setAccessibleName("脚本标准输入")
        self.field.setClearButtonEnabled(True)
        self.field.returnPressed.connect(self.submit)
        row.addWidget(self.field, 1)
        self.send = W.QPushButton("发送")
        self.send.setToolTip("Enter 发送本行，留空可发送空行")
        self.send.clicked.connect(self.submit)
        row.addWidget(self.send)
        self.eof = W.QPushButton("结束输入")
        self.eof.setToolTip("向当前脚本发送 EOF")
        self.eof.clicked.connect(lambda:self.submit(eof=True))
        row.addWidget(self.eof)
        self.hide()

    def sync(self):
        runner = self.host.runner
        request = getattr(runner, "input_request", None)
        identity = (runner, request[0]) if request is not None else None
        if self.request == identity:
            return
        self.request = identity
        self.field.clear()
        if request is not None:
            self.field.setPlaceholderText(request[1] or "输入一行，按 Enter 发送")
        self.setVisible(request is not None)

    def submit(self, checked=False, *, eof=False):
        if self.request:
            runner, token = self.request
            text = self.field.text()
            if runner is self.host.runner and runner.send_input(token, None if eof else text):
                self.host.log("标准输入已结束 (EOF)" if eof else "输入 › " + (text or "［空行］"))
