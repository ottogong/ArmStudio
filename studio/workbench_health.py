"""User-initiated window diagnostics and local Windows session notifications."""
from datetime import datetime
import json
from pathlib import Path
import sys
from time import monotonic
from uuid import uuid4

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W


def summary(path):
    rows=[]
    with Path(path).open(encoding="utf8") as f:
        for line in f:
            try:
                rows.append(json.loads(line))
            except ValueError:
                break  # A still-running helper may be between writes.
    end=next((r for r in reversed(rows) if r.get("event")=="end"),{})
    samples=[r for r in rows if r.get("event")=="sample"]
    parts=[]
    for name,title in (("main","主窗口"),("gamepad","独立手柄")):
        probes=[(r["elapsed_s"],r["windows"][name]) for r in samples if name in r.get("windows",{})]
        if not probes:
            continue
        fails=[t for t,p in probes if not p["responded"]]
        icon=sum(p["minimized"] for _,p in probes)
        parts.append(f"{title}共探测 {len(probes)} 次，其中 {icon} 次已最小化。"
                     f"超时 {len(fails)} 次，最长探测 {max(p['ms'] for _,p in probes):.0f} ms。")
        if fails:
            parts.append(f"第一次超时在记录开始后 {fails[0]:.2f} s。")
    if end:
        reasons={"duration":"已达到记录时长","user":"用户结束","project_changed":"工程切换",
                 "closing":"已关闭工作台","input_closed":"工作台连接已关闭","parent_exited":"工作台已退出"}
        parts.append("结束原因 · "+reasons.get(end["reason"],end["reason"]))
    elif samples:
        parts.append("报告暂时没有结束标记，以上统计来自已写入的样本。")
    for row in rows:
        if row.get("event")=="session" and row.get("state") in ("locked","unlocked"):
            state="锁定" if row["state"]=="locked" else "解锁"
            parts.append(f"{row['elapsed_s']:.2f} s · 收到会话{state}通知")
    return "\n".join(parts) or "等待观察进程写入首个窗口样本。"


class HealthDialog(W.QDialog):
    def __init__(self,monitor):
        super().__init__(monitor.host,C.Qt.WindowType.Window)
        self.m=monitor
        self.setWindowTitle("手柄窗口响应诊断")
        self.resize(min(520,self.screen().availableGeometry().width()-25),360)
        box=W.QVBoxLayout(self)
        guide=W.QLabel("需要复查最小化卡顿时，先开始一段记录，然后回到主窗口或独立手柄窗口操作。"
                       "观察进程只探测本次 ArmStudio 的窗口，不读取按键、摇杆数值或其他程序，也不会接管手柄。")
        guide.setWordWrap(True)
        box.addWidget(guide)
        row=W.QHBoxLayout()
        self.duration=W.QComboBox()
        for s in (30,90,180):
            self.duration.addItem(f"{s} 秒",s)
        self.duration.setCurrentIndex(1)
        row.addWidget(self.duration)
        self.begin=W.QPushButton("开始记录")
        self.begin.clicked.connect(lambda:monitor.start(self.duration.currentData()))
        row.addWidget(self.begin)
        self.end=W.QPushButton("结束记录")
        self.end.clicked.connect(lambda:monitor.stop("user"))
        row.addWidget(self.end)
        row.addStretch()
        box.addLayout(row)
        self.status=W.QLabel()
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        self.info=W.QPlainTextEdit()
        self.info.setReadOnly(True)
        self.info.setAccessibleName("窗口响应报告摘要")
        box.addWidget(self.info)
        self.file=W.QLineEdit()
        self.file.setReadOnly(True)
        self.file.setAccessibleName("当前报告位置")
        self.file.setPlaceholderText("报告将保存在当前工程的 experiments/窗口诊断")
        box.addWidget(self.file)
        row=W.QHBoxLayout()
        self.folder=W.QPushButton("打开报告目录")
        self.folder.clicked.connect(monitor.open_folder)
        row.addWidget(self.folder)
        row.addStretch()
        hide=W.QPushButton("收起")
        hide.setToolTip("记录可在后台继续，达到时长后自动结束")
        hide.clicked.connect(self.hide)
        row.addWidget(hide)
        box.addLayout(row)
        self.refresh()

    def refresh(self):
        m=self.m
        self.begin.setEnabled(m.process is None)
        self.end.setEnabled(m.process is not None and not m.stopping)
        self.duration.setEnabled(self.begin.isEnabled())
        self.folder.setEnabled(bool(m.path and m.path.is_file()))
        self.status.setText(m.notice)
        self.file.setText(str(m.path) if m.path else "")
        self.file.setCursorPosition(0)
        self.info.setPlainText(m.brief)


class WindowHealth(C.QObject):
    def __init__(self,host):
        super().__init__(host)
        self.host=host
        self.process=self.dialog=self.path=None
        self.notice="未开始。打开手柄窗口后即可记录。"
        self.brief="记录每次消息探测是否得到回应、窗口是否最小化、控制来源和仿真秒。单次超时也可能来自短暂的系统繁忙。"
        self.stopping=False
        self.session_watch=None
        self.session_lock="unknown"
        self.pulse=C.QTimer(self,interval=250)
        self.pulse.timeout.connect(self.beat)

    def open(self):
        if not self.dialog:
            self.dialog=HealthDialog(self)
        if not self.process and self.path and not self.path.is_relative_to(self.host.project.root):
            self.path=None
            self.notice="未开始。打开手柄窗口后即可记录。"
            self.brief="当前工程没有进行中的记录。"
        if not self.process and not self.path:
            folder=self.host.project.root/"experiments"/"窗口诊断"
            recent=max(folder.glob("响应-*.jsonl"),default=None) if folder.is_dir() else None
            if recent:
                self.path=recent
                self.refresh_report()
        self.dialog.refresh()
        self.dialog.setWindowState(self.dialog.windowState() & ~C.Qt.WindowState.WindowMinimized)
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
        return self.dialog

    def watch_session(self):
        if self.session_watch is None and W.QApplication.platformName()=="windows":
            from .gamepad_session import SessionNotifications
            self.session_watch=SessionNotifications(self.host,self.on_session_change)
            if not self.session_watch.registered:
                self.session_lock="unavailable"

    def on_session_change(self,locked):
        state="locked" if locked else "unlocked"
        if self.session_lock==state:
            return
        self.session_lock=state
        pad=self.host.workbenches.get("gamepad")
        if pad is not None:
            if locked:
                pad.release_control()
            else:
                pad._controls()
            notice="Windows 会话已锁定，手柄控制已停用。" if locked else "Windows 会话已解锁。请重新启用、松开使能并回中。"
            pad.status.setText(notice)
            self.host.log(notice)
        if self.process and not self.stopping:
            self.process.write((json.dumps({"session":state})+"\n").encode())

    def open_folder(self):
        if self.path and self.path.is_file():
            G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(self.path.parent)))

    def refresh_report(self):
        if self.path and self.path.is_file():
            try:
                self.brief=summary(self.path)
            except (OSError,ValueError,KeyError,TypeError) as exc:
                self.brief="暂时无法读报告 · "+str(exc)

    def start(self,seconds=90):
        if self.process:
            return
        if sys.platform!="win32" or W.QApplication.platformName()!="windows":
            self.notice="此项探测需要 Windows 原生 Qt 窗口。"
            if self.dialog:
                self.dialog.refresh()
            return
        if not 4<=seconds<=300:
            raise ValueError("记录时长须在 4 至 300 秒")
        folder=self.host.project.root/"experiments"/"窗口诊断"
        try:
            folder.mkdir(parents=True,exist_ok=True)
        except OSError as exc:
            self.notice=f"报告目录不可写 · {exc}"
            if self.dialog:
                self.dialog.refresh()
            return
        self.path=folder/(datetime.now().strftime("响应-%Y%m%d-%H%M%S-")+uuid4().hex[:8]+".jsonl")
        # The Windows venv redirector starts a second Python process. Use the
        # underlying interpreter here so the observer can verify its direct parent.
        exe=Path(getattr(sys,"_base_executable",sys.executable)).with_name("pythonw.exe")
        proc=self.process=C.QProcess(self)
        proc.setProgram(str(exe))
        proc.setArguments(["-I","-B","-X","utf8",str(Path(__file__).with_name("window_health_worker.py")),
                           str(self.path),str(seconds)])
        proc.setProcessChannelMode(C.QProcess.ProcessChannelMode.MergedChannels)
        self.stopping=False
        self.seq=0
        self.origin=monotonic()
        self.duration=seconds
        self.notice="启动本地观察进程…"
        self.brief="此窗口可以收起。可按平常方式最小化、恢复或切换手柄面板。"
        proc.started.connect(self.started)
        proc.errorOccurred.connect(lambda error,p=proc:self.failed(p,error))
        proc.finished.connect(lambda code,_,p=proc:self.finished(p,code))
        proc.start()
        if self.dialog:
            self.dialog.refresh()

    def started(self):
        if self.process and not self.stopping:
            self.pulse.start()
            self.beat()
            self.host.log("已开始手柄窗口响应诊断。报告 · "+str(self.path))

    def beat(self):
        proc=self.process
        if proc is None or self.stopping or proc.state()!=C.QProcess.ProcessState.Running:
            return
        self.seq+=1
        pad=self.host.workbenches.get("gamepad")
        handle=0
        layout="closed"
        source=phase="none"
        if pad is not None and (pad.isVisible() or pad.isMinimized() or pad.embedded):
            layout="docked" if pad.embedded else "window"
            choice=pad.source.currentData()
            source="xinput" if type(choice) is int else "external" if choice=="snapshot" else "screen"
            phase=pad.jog.phase
            if not pad.embedded and pad.testAttribute(C.Qt.WidgetAttribute.WA_WState_Created):
                handle=int(pad.winId())
        if proc.bytesToWrite()<2048:
            payload=dict(main=int(self.host.winId()),gamepad=handle,source=source,control=phase,layout=layout,
                         sim=self.host.session.status,step_s=round(self.host.session.clock,6),seq=self.seq,
                         sent=monotonic(),render_error=self.host._render_failed,session_lock=self.session_lock)
            proc.write((json.dumps(dict(state=payload))+"\n").encode())
        if self.seq%4==1:
            remaining=max(0,round(self.duration-(monotonic()-self.origin)))
            self.notice=f"正在记录，约剩 {remaining} 秒。收起此窗口可继续操作。"
            if self.dialog and self.dialog.isVisible():
                self.dialog.refresh()

    def stop(self,reason="user"):
        if self.process is None or self.stopping:
            return
        self.pulse.stop()
        self.stopping=True
        self.notice="正在收尾…"
        self.process.write((json.dumps(dict(end=reason))+"\n").encode())
        self.process.closeWriteChannel()
        if self.dialog:
            self.dialog.refresh()

    def failed(self,proc,error):
        if proc is self.process and error==C.QProcess.ProcessError.FailedToStart:
            self.finished(proc,-1)

    def finished(self,proc,code):
        if proc is not self.process:
            return
        self.pulse.stop()
        self.process=None
        self.stopping=False
        self.notice="报告已写入工程。" if code==0 else f"观察进程退出，代码 {code}。"
        if code:
            self.brief=bytes(proc.readAllStandardOutput()).decode("utf8","replace")[-1200:] or proc.errorString()
        else:
            self.refresh_report()
        self.host.log(self.notice+" "+str(self.path))
        if self.dialog:
            self.dialog.refresh()
        proc.deleteLater()

    def shutdown(self):
        if self.session_watch:
            self.session_watch.shutdown()
        proc=self.process
        if proc:
            self.stop("closing")
            # The observer has at most two bounded WM_NULL probes in flight. This
            # only runs when closing the application, never on minimize or hide.
            if not proc.waitForFinished(1500):
                proc.kill()
                proc.waitForFinished(250)
