"""Arduino sketch workbench backed by the installed Arduino CLI toolchain."""
import codecs
import json
from pathlib import Path
import re
import sys
import tempfile

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .firmware import Sketchbook, UNO, find_cli, inside


class ArduinoWindow(W.QMainWindow):
    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.host = parent
        self.setWindowFlag(C.Qt.WindowType.Window, True)
        self.setAttribute(C.Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(920, 706)
        self.setWindowTitle('Arduino 固件工作台 · '+project.data['name'])
        self.book = Sketchbook(project)
        self.project = project
        self.encoder_pose = None
        self.cli, self.primary, self.source, self.active = find_cli(), None, None, None
        self.output_folder, self.stage, self.cancelled = None, None, False
        self.tool_ready = False
        self.operation = 'compile'
        self.monitor = None
        self._build()
        self.probe = C.QProcess(self)
        self.probe.finished.connect(self._probe_done)
        self.probe.errorOccurred.connect(self._probe_error)
        try:
            cfg = self.book.settings()
            self.boards.setCurrentText(cfg.get('fqbn', UNO))
            paths = self.book.projects()
            prior = cfg.get('sketch')
            if prior and inside(self.book.root/prior, self.book.root).is_file():
                self.load_sketch(self.book.root/prior)
            elif paths:
                self.load_sketch(paths[0])
        except Exception as exc:
            self._error(str(exc))
        self.refresh()

    def _build(self):
        widget=W.QWidget()
        self.setCentralWidget(widget)
        layout=W.QVBoxLayout(widget)
        bar=W.QHBoxLayout()
        layout.addLayout(bar)
        self.actions={}
        for name,title,fn in [('new','新建草图',self._new),('open','打开 / 导入',self._open),
                              ('save','保存',self.save),('verify','编译',self.compile),('cancel','取消编译',self.cancel)]:
            b=W.QPushButton(title)
            b.clicked.connect(lambda checked=False, func=fn: self._safe(func))
            self.actions[name]=b
            bar.addWidget(b)
        bar.addStretch()
        terminal=W.QPushButton('串口监视器')
        terminal.clicked.connect(lambda: self._safe(self.show_monitor))
        bar.addWidget(terminal)
        self.pose_btn=W.QPushButton('编码器姿态')
        self.pose_btn.setObjectName('encoderPoseButton')
        self.pose_btn.clicked.connect(lambda: self._safe(self.show_encoder_pose))
        bar.addWidget(self.pose_btn)
        self.install_btn=W.QPushButton('安装工具链…')
        self.install_btn.clicked.connect(lambda: self._safe(self.choose_install))
        bar.addWidget(self.install_btn)
        self.refresh_btn=W.QPushButton('刷新工具链')
        self.refresh_btn.clicked.connect(self.refresh)
        bar.addWidget(self.refresh_btn)
        self.tools=W.QLabel()
        self.tools.setWordWrap(True)
        layout.addWidget(self.tools)
        controls=W.QHBoxLayout()
        layout.addLayout(controls)
        self.files=W.QComboBox()
        self.files.setMinimumWidth(160)
        self.files.activated.connect(self._choose_source)
        controls.addWidget(W.QLabel('源文件'))
        controls.addWidget(self.files,1)
        controls.addWidget(W.QLabel('目标板 FQBN'))
        self.boards=W.QComboBox()
        self.boards.setEditable(True)
        self.boards.setInsertPolicy(W.QComboBox.InsertPolicy.NoInsert)
        self.boards.addItem(UNO)
        controls.addWidget(self.boards,2)
        splitter=W.QSplitter(C.Qt.Orientation.Vertical)
        layout.addWidget(splitter,1)
        self.editor=W.QPlainTextEdit()
        font=G.QFont('Consolas',11)
        self.editor.setFont(font)
        self.editor.setTabStopDistance(4*G.QFontMetricsF(font).horizontalAdvance(' '))
        self.editor.setLineWrapMode(W.QPlainTextEdit.LineWrapMode.NoWrap)
        self.editor.setPlaceholderText('新建草图，或打开草图文件夹中的主 .ino 文件。')
        self.editor.cursorPositionChanged.connect(self._cursor)
        splitter.addWidget(self.editor)
        self.output=W.QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(self.editor.font())
        self.output.setPlaceholderText('编译输出和文件路径将显示在这里。')
        splitter.addWidget(self.output)
        splitter.setSizes([380,180])
        bottom=W.QHBoxLayout()
        layout.addLayout(bottom)
        self.status=W.QLabel('就绪')
        self.location=W.QLabel()
        self.products=W.QPushButton('打开构建目录')
        self.products.clicked.connect(lambda: G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(self.output_folder))))
        bottom.addWidget(self.status,1)
        bottom.addWidget(self.location)
        bottom.addWidget(self.products)
        self.shortcut=G.QShortcut(G.QKeySequence.StandardKey.Save,self)
        self.shortcut.activated.connect(lambda:self._safe(self.save))
        self._enabled()

    def _enabled(self):
        running=self.active is not None
        for key in ('new','open'):
            self.actions[key].setEnabled(not running)
        self.actions['save'].setEnabled(bool(self.primary) and not running)
        self.actions['verify'].setEnabled(bool(self.primary and self.cli) and self.tool_ready and not running)
        self.actions['cancel'].setEnabled(running and not self.cancelled)
        self.products.setEnabled(self.output_folder is not None)
        self.editor.setReadOnly(not self.source or running)
        self.files.setEnabled(not running)
        self.boards.setEnabled(not running)
        self.refresh_btn.setEnabled(not running)
        self.install_btn.setEnabled(not running)
        self.actions['cancel'].setText('取消安装' if running and self.operation=='install' else '取消编译')

    def _cursor(self):
        c=self.editor.textCursor()
        self.location.setText(f'行 {c.blockNumber()+1}　列 {c.positionInBlock()+1}')

    def show_monitor(self):
        from .firmware_serial import SerialMonitor
        if self.monitor is None:
            self.monitor=SerialMonitor(self.book,self,lambda:getattr(self.host,"session",None))
        self.monitor.show()
        self.monitor.raise_()
        return self.monitor

    def show_encoder_pose(self):
        from .encoder_pose_ui import EncoderPoseWindow
        if self.encoder_pose is None:
            session=getattr(self.host,"session",None)
            self.encoder_pose=EncoderPoseWindow(self.project,getattr(session,"engine",None),self)
            self.encoder_pose.destroyed.connect(lambda: setattr(self,"encoder_pose",None))
            if self.monitor is not None and self.monitor.last_log:
                self.encoder_pose.load(self.monitor.last_log)
        self.encoder_pose.show()
        self.encoder_pose.raise_()
        return self.encoder_pose

    def choose_install(self):
        choices={'Arduino CLI':'cli','Arduino Uno · AVR 核心':'avr','Waveshare RP2040-Zero · R2 核心':'rp2040'}
        initial=2 if self.boards.currentText().startswith('rp2040:') else 1
        pick,ok=W.QInputDialog.getItem(self,'安装工具链','选择需要的工具，已安装版本会保留',list(choices),initial,False)
        if ok:
            self.install_tools(choices[pick])

    def install_tools(self,core):
        if self.active or core not in ('cli','avr','rp2040'):
            return
        self.operation='install'
        self.cancelled=False
        script=Path(__file__).resolve().parents[1]/'tools/setup-firmware.ps1'
        self.output.setPlainText(f'安装 / 检查工具链 · {core}\n')
        self.status.setText('正在安装工具链…')
        self._start_process(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(script),
                             '-Core',core,'-PythonExe',sys.executable])

    def _safe(self,func):
        try:
            return func()
        except Exception as exc:
            self._error(str(exc))

    def _error(self,message):
        self.status.setText('操作失败')
        self.output.appendPlainText(str(message))

    def refresh(self):
        if self.active or self.probe.state()!=C.QProcess.ProcessState.NotRunning:
            return
        self.cli=find_cli()
        self.tool_ready=False
        self._enabled()
        if not self.cli:
            self.tools.setText('未找到 Arduino CLI。运行 tools/setup-firmware.ps1 后点击刷新工具链。')
            return
        self.tools.setText('正在读取 CLI 版本与本机已安装的板卡…')
        self.probe.start(sys.executable,[str(Path(__file__).with_name('firmware_worker.py')),'--probe',str(self.cli)])

    def _probe_done(self,code,_):
        try:
            if code:
                raise ValueError(bytes(self.probe.readAllStandardError()).decode('utf8','replace'))
            d=json.loads(bytes(self.probe.readAllStandardOutput()))
            current=self.boards.currentText()
            self.boards.clear()
            self.boards.addItems(sorted(set(d['boards'])))
            self.boards.setCurrentText(current or UNO)
            self.tools.setText(f"{d['version']}  ·  "+', '.join(d['cores']))
            self.tools.setToolTip(str(self.cli))
            self.tool_ready=True
            if not d['cores']:
                self.tools.setText('CLI 可用，需要安装板卡核心。运行 tools/setup-firmware.ps1 后刷新。')
        except Exception as exc:
            self.tools.setText('工具链检查失败，请查看输出。')
            self._error(str(exc))
        self._enabled()

    def _probe_error(self,err):
        if err==C.QProcess.ProcessError.FailedToStart:
            self._error('无法启动工具链检查进程')

    def _can_leave(self):
        if not self.editor.document().isModified():
            return True
        buttons=W.QMessageBox.StandardButton
        pick=W.QMessageBox.question(self,'草图已修改','保存当前源文件的修改？',
                                    buttons.Save|buttons.Discard|buttons.Cancel,buttons.Save)
        if pick==buttons.Cancel:
            return False
        if pick==buttons.Save:
            return self._safe(self.save) is True
        return True

    def _new(self):
        if self._can_leave():
            name,ok=W.QInputDialog.getText(self,'新建 Arduino 草图','草图英文名',text='ArmControl')
            if ok:
                self.load_sketch(self.book.create(name.strip()))

    def _open(self):
        if self._can_leave():
            path,_=W.QFileDialog.getOpenFileName(self,'选择与文件夹同名的草图主文件',str(self.book.root),'Arduino 草图 (*.ino)')
            if path:
                self.load_sketch(self.book.open_or_import(path))

    def load_sketch(self,path):
        primary=inside(path,self.book.root)
        files=self.book.sources(primary)
        self.on_disk=primary.read_bytes()
        text=self.on_disk.decode('utf-8-sig')
        self.primary, self.source=primary, primary
        self.files.clear()
        for f in files:
            self.files.addItem(f.relative_to(primary.parent).as_posix(),str(f))
        self.editor.setPlainText(text)
        self.editor.setExtraSelections([])
        self.editor.document().setModified(False)
        self.output_folder=None
        self.book.remember(primary,self.boards.currentText())
        self.status.setText('已打开 '+primary.name)
        self._enabled()

    def _choose_source(self,index):
        if not self._can_leave():
            self.files.setCurrentIndex(self.files.findData(str(self.source)))
            return
        try:
            self._read_source(Path(self.files.itemData(index)))
        except Exception as exc:
            self.files.setCurrentIndex(self.files.findData(str(self.source)))
            self._error(str(exc))

    def _read_source(self,source):
        source=inside(source,self.primary.parent)
        self.on_disk=source.read_bytes()
        self.editor.setPlainText(self.on_disk.decode('utf-8-sig'))
        self.editor.setExtraSelections([])
        self.source=source
        self.editor.document().setModified(False)

    def save(self):
        if not self.source:
            return False
        if self.editor.document().isModified():
            if self.source.read_bytes()!=self.on_disk:
                answer=W.QMessageBox.question(self,'文件已更改','用编辑器内容覆盖磁盘上的新版本？')
                if answer!=W.QMessageBox.StandardButton.Yes:
                    return False
            self.book.save_source(self.primary,self.source,self.editor.toPlainText())
            self.on_disk=self.source.read_bytes()
        elif self.source.read_bytes()!=self.on_disk:
            self._read_source(self.source)
        self.book.remember(self.primary,self.boards.currentText().strip())
        self.editor.document().setModified(False)
        self.status.setText('已保存 '+self.source.name)
        return True

    def compile(self):
        if self.active or not self.primary or not self.cli:
            return
        fqbn=self.boards.currentText().strip()
        if len(fqbn.split(':')) < 3 or fqbn.startswith('-') or any(c.isspace() for c in fqbn):
            raise ValueError('请输入完整目标板标识，例如 arduino:avr:uno')
        if not self.save():
            return
        self.output_folder=None
        self.stage=tempfile.TemporaryDirectory(prefix='armstudio-fw-')
        self.operation='compile'
        self.cancelled=False
        args=['compile','--no-color','--jobs','4','--fqbn',fqbn,'--output-dir',self.stage.name,str(self.primary.parent)]
        self.output.setPlainText(f'arduino-cli compile  ·  {self.primary.stem}  ·  {fqbn}\n')
        self.status.setText('正在编译…')
        self._start_process([str(self.cli),*args])

    def _start_process(self,args):
        self.decoder=codecs.getincrementaldecoder('utf8')('replace')
        proc=C.QProcess(self)
        proc.setProcessChannelMode(C.QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(self._drain)
        proc.finished.connect(self._finished)
        proc.errorOccurred.connect(lambda err: self._launch_error(proc,err))
        self.active=proc
        self._enabled()
        proc.start(sys.executable,[str(Path(__file__).with_name('firmware_worker.py')),*args])

    def _launch_error(self,proc,err):
        if err==C.QProcess.ProcessError.FailedToStart and self.active is proc:
            self._error(proc.errorString())
            self._finished(-1,None)

    def _drain(self):
        if self.active:
            fragment=self.decoder.decode(bytes(self.active.readAllStandardOutput()))
            cursor=self.output.textCursor()
            cursor.movePosition(G.QTextCursor.MoveOperation.End)
            cursor.insertText(fragment)
            self.output.setTextCursor(cursor)

    def _finished(self,code,_):
        if not self.active:
            return
        self._drain()
        try:
            if self.operation=='install':
                self.status.setText('安装已取消' if self.cancelled else '工具链已就绪' if not code else f'安装失败 · 退出码 {code}')
            elif self.cancelled:
                self.status.setText('已取消编译')
            elif code:
                self.status.setText(f'编译失败 · 退出码 {code}')
                self._goto_error()
            else:
                self.output_folder=self.book.export(self.primary,self.boards.currentText().strip(),
                                                   Path(self.stage.name),self.output.toPlainText())
                files=[p for p in sorted(self.output_folder.rglob('*')) if p.is_file() and p.suffix!='.txt']
                self.output.appendPlainText('构建目录 '+self.output_folder.relative_to(self.book.root.parent).as_posix()+'\n'
                                            +'\n'.join(f'{p.name}   {p.stat().st_size:,} B' for p in files))
                self.status.setText('编译成功')
        except Exception as exc:
            self._error(str(exc))
        finally:
            self.active.deleteLater()
            self.active=None
            if self.stage:
                self.stage.cleanup()
            self.stage=None
            self._enabled()
            if self.operation=='install':
                self.refresh()

    def _goto_error(self):
        for line in self.output.toPlainText().splitlines():
            match=re.match(r'^(.+?):(\d+)(?::(\d+))?:\s*(?:fatal )?error:',line)
            if not match:
                continue
            filename,row,col=match.groups()
            candidates=[p for p in self.book.sources(self.primary) if p.name==Path(filename).name]
            exact=Path(filename).resolve()
            file=exact if exact in candidates else candidates[0] if len(candidates)==1 else None
            if not file:
                continue
            self._read_source(file)
            self.files.setCurrentIndex(self.files.findData(str(file)))
            block=self.editor.document().findBlockByNumber(int(row)-1)
            if block.isValid():
                cursor=G.QTextCursor(block)
                highlight=W.QTextEdit.ExtraSelection()
                highlight.cursor=G.QTextCursor(block)
                highlight.format.setBackground(G.QColor('#ffdcd5'))
                highlight.format.setProperty(G.QTextFormat.Property.FullWidthSelection,True)
                self.editor.setExtraSelections([highlight])
                cursor.movePosition(G.QTextCursor.MoveOperation.Right,G.QTextCursor.MoveMode.MoveAnchor,
                                    min(int(col or 1)-1,len(block.text())))
                self.editor.setTextCursor(cursor)
                self.editor.centerCursor()
            break

    def cancel(self):
        if self.active:
            self.cancelled=True
            self.status.setText('正在取消…')
            self._enabled()
            self.active.kill()

    def closeEvent(self,event):
        if not self._can_leave():
            event.ignore()
            return
        if self.monitor is not None and not self.monitor.close():
            event.ignore()
            return
        if self.encoder_pose is not None and not self.encoder_pose.close():
            event.ignore()
            return
        if self.active:
            self.cancel()
            if not self.active.waitForFinished(3000):
                event.ignore()
                return
        if self.probe.state()!=C.QProcess.ProcessState.NotRunning:
            self.probe.kill()
            self.probe.waitForFinished(1500)
        if self.primary:
            self._safe(lambda:self.book.remember(self.primary,self.boards.currentText().strip()))
        event.accept()

