"""Explicitly connected serial terminal, with a labelled local loopback."""
import base64
import codecs
from datetime import datetime, timezone
import json
from pathlib import Path
import queue
import shutil
import tempfile
import threading
from time import monotonic
from uuid import uuid4

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
import serial
from serial.tools.list_ports import comports

from .firmware import inside
from .board_feedback import BoardFeed
from .board_feedback_ui import BoardSharePanel
from .hardware.ports import PortLease


class Reader(C.QThread):
    opened=C.Signal()
    packet=C.Signal(str,bytes)
    failed=C.Signal(str)

    def __init__(self,port,baud,parent,*,receive_only=False):
        super().__init__(parent)
        self.port=port
        self.baud=baud
        self.feed=BoardFeed(port)
        self.feed.baud=baud
        self.stop_event=threading.Event()
        self.pending=None if receive_only else queue.Queue(maxsize=100)

    def run(self):
        handle=None
        lease=PortLease(self.port)
        try:
            lease.acquire()
            handle=serial.serial_for_url(self.port,self.baud,timeout=.035,write_timeout=.25,do_not_open=True)
            handle.dtr=False
            handle.rts=False
            if self.stop_event.is_set():
                return
            handle.open()
            if self.stop_event.is_set():
                return
            self.feed.open()
            self.opened.emit()
            while not self.stop_event.is_set():
                try:
                    outgoing=self.pending.get_nowait() if self.pending is not None else None
                except queue.Empty:
                    outgoing=None
                if outgoing is not None:
                    count=handle.write(outgoing)
                    self.packet.emit('tx',outgoing[:count])
                    if count!=len(outgoing):
                        raise serial.SerialTimeoutException('仅发送了部分字节')
                data=handle.read(min(32768,handle.in_waiting) or 1)
                if data:
                    self.feed.receive(data,monotonic())
                    self.packet.emit('rx',data)
        except Exception as exc:
            self.feed.close(str(exc))
            self.failed.emit(str(exc))
        finally:
            if self.feed.connected:
                self.feed.close()
            try:
                if handle is not None:
                    handle.close()
            finally:
                lease.release()


class SerialMonitor(W.QDialog):
    def __init__(self,book,parent=None,session_provider=lambda:None):
        super().__init__(parent)
        self.setWindowTitle('串口监视器 · ArmStudio')
        self.resize(810,480)
        self.book=book
        self.reader=None
        self.opened=False
        self.capture=tempfile.TemporaryFile()
        self.last_log=None
        layout=W.QVBoxLayout(self)
        top=W.QHBoxLayout()
        layout.addLayout(top)
        self.port=W.QComboBox()
        self.baud=W.QComboBox()
        self.baud.addItem('选择波特率',None)
        for rate in (9600,19200,38400,57600,115200,230400,460800,921600):
            self.baud.addItem(str(rate),rate)
        self.refresh_btn=W.QPushButton('刷新')
        self.refresh_btn.clicked.connect(self.refresh)
        self.connect_btn=W.QPushButton('连接')
        self.connect_btn.clicked.connect(self.toggle)
        for w in (self.port,self.baud,self.refresh_btn,self.connect_btn):
            top.addWidget(w)
        self.view=W.QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.document().setMaximumBlockCount(3000)
        self.view.setPlaceholderText('选择端口与波特率，然后连接。')
        layout.addWidget(self.view,1)
        self.board=BoardSharePanel(session_provider,self)
        layout.addWidget(self.board)
        row=W.QHBoxLayout()
        layout.addLayout(row)
        self.send_text=W.QLineEdit()
        self.send_text.setPlaceholderText('发送 UTF-8 文本')
        self.endings=W.QComboBox()
        for label,term in [('LF','\n'),('CRLF','\r\n'),('CR','\r'),('无换行','')]:
            self.endings.addItem(label,term)
        self.send_btn=W.QPushButton('发送')
        self.send_btn.clicked.connect(self.send)
        self.send_text.returnPressed.connect(self.send)
        row.addWidget(self.send_text,1)
        row.addWidget(self.endings)
        row.addWidget(self.send_btn)
        self.save_btn=W.QPushButton('保存会话日志')
        self.save_btn.clicked.connect(self.save_log)
        row.addWidget(self.save_btn)
        self.status=W.QLabel('未连接')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.port.currentIndexChanged.connect(self.controls)
        self.baud.currentIndexChanged.connect(self.controls)
        self.refresh()
        self.controls()

    def refresh(self):
        prev=self.port.currentData()
        self.port.clear()
        self.port.addItem('选择端口',None)
        self.port.addItem('本机软件回环（loop://）','loop://')
        try:
            for item in sorted(comports()):
                self.port.addItem(f'{item.device} · {item.description}',item.device)
        except Exception as exc:
            self.status.setText(str(exc))
        self.port.setCurrentIndex(max(0,self.port.findData(prev)))

    def controls(self,*_):
        busy=self.reader is not None
        for widget in (self.port,self.baud,self.refresh_btn):
            widget.setEnabled(not busy)
        self.connect_btn.setEnabled(busy or bool(self.port.currentData() and self.baud.currentData()))
        self.connect_btn.setText('断开' if busy else '连接')
        self.send_btn.setEnabled(self.opened)
        self.send_text.setEnabled(self.opened)

    def toggle(self):
        if self.reader is not None:
            self.opened=False
            self.reader.feed.close()
            self.reader.stop_event.set()
            self.status.setText('正在断开…')
            self.controls()
            return
        port,baud=self.port.currentData(),self.baud.currentData()
        if not port or not baud:
            return
        self.decoder=codecs.getincrementaldecoder('utf8')('replace')
        self.reader=Reader(port,baud,self)
        self.board.new_connection(self.reader.feed)
        self.reader.opened.connect(self._connected)
        self.reader.packet.connect(self._packet)
        self.reader.failed.connect(self._failed)
        self.reader.finished.connect(self._finished)
        self.status.setText('正在连接…')
        self.controls()
        self.reader.start()

    def _log(self,event,**fields):
        entry=dict(timestamp=datetime.now(timezone.utc).isoformat(timespec='milliseconds'),event=event,**fields)
        self.capture.write((json.dumps(entry,ensure_ascii=False)+'\n').encode('utf8'))

    def _connected(self):
        self.opened=not self.reader.stop_event.is_set()
        port,baud=self.reader.port,self.reader.baud
        self._log('open',port=port,baud=baud,source='software_loopback' if port=='loop://' else 'serial_device')
        self.status.setText(f'已连接 {port} · {baud} baud · 8N1')
        self.controls()
        self.board.refresh()

    def _append(self,text):
        cursor=self.view.textCursor()
        cursor.movePosition(G.QTextCursor.MoveOperation.End)
        cursor.insertText(text)
        self.view.setTextCursor(cursor)
        # Unframed binary streams can otherwise become one arbitrarily large text block.
        if self.view.document().characterCount()>300000:
            cursor.setPosition(0)
            cursor.setPosition(100000,G.QTextCursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()

    def _packet(self,direction,data):
        self._log(direction,base64=base64.b64encode(data).decode('ascii'))
        if direction=='tx':
            self._append('\n[发送] '+data.decode('utf8','replace').rstrip('\r\n')+'\n')
        else:
            self._append(self.decoder.decode(data))

    def _failed(self,message):
        self._log('error',message=message)
        self._append('\n[串口错误] '+message+'\n')

    def _finished(self):
        self.opened=False
        self._append(self.decoder.decode(b'',final=True))
        self._log('closed')
        self.reader.deleteLater()
        self.reader=None
        self.status.setText('未连接')
        self.controls()
        self.board.refresh()

    def send(self):
        if not self.opened or self.reader is None:
            return
        data=(self.send_text.text()+self.endings.currentData()).encode('utf8')
        if len(data)>4096:
            self.status.setText('每条消息最多 4096 字节')
            return
        try:
            self.reader.pending.put_nowait(data)
            self.send_text.clear()
        except queue.Full:
            self.status.setText('发送队列已满，请等待串口写入')

    def save_log(self):
        try:
            group=inside(self.book.root/'logs',self.book.root)
            group.mkdir(exist_ok=True)
            dest=group/(datetime.now().strftime('serial-%Y%m%d-%H%M%S-')+uuid4().hex[:6]+'.jsonl')
            self.capture.flush()
            self.capture.seek(0)
            try:
                with dest.open('xb') as out:
                    shutil.copyfileobj(self.capture,out)
            finally:
                self.capture.seek(0,2)
            self.last_log=dest
            self.status.setText('日志已保存到 '+str(dest))
        except OSError as exc:
            self.status.setText(str(exc))

    def closeEvent(self,event):
        if self.reader:
            self.reader.feed.close()
            self.reader.stop_event.set()
            if not self.reader.wait(1200):
                self.status.setText('正在等待串口释放，请稍后关闭')
                event.ignore()
                return
        super().closeEvent(event)

