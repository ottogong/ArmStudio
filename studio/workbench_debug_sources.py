"""显示运行时的工程源码和调用栈，保持原编辑文档和撤销记录。"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import tokenize

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W


class DebugSources:
    def __init__(self, editor):
        self.editor=editor
        self.stack=W.QStackedWidget()
        self.stack.addWidget(editor.code)
        self.frames=W.QComboBox()
        self.frames.setAccessibleName("工程调用栈，从最近的函数开始")
        self.frames.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.frames.currentIndexChanged.connect(self.show_frame)
        self.helper=None
        self.helper_path=self.signature=None

    @staticmethod
    def clear_line(view):
        marker=G.QTextFormat.Property.UserProperty
        view.setExtraSelections([s for s in view.extraSelections() if not s.format.property(marker)])
        view.paused_line=None
        view.gutter.update()

    def update(self,pause):
        e=self.editor
        self.clear_line(e.code)
        if self.helper:
            self.clear_line(self.helper)
        if pause is None:
            self.stack.setCurrentWidget(e.code)
            self.signature=None
            e.debug_location.clear()
            e.debug_vars.clear()
            if e.preview:
                e.preview.set_preview(None)
            return
        frames=pause.get("stack") or [pause]
        with C.QSignalBlocker(self.frames):
            self.frames.clear()
            for frame in frames:
                ref=Path(frame["file"]).resolve().relative_to(e.host.project.root)
                self.frames.addItem(f"{ref.as_posix()}:{frame['line']}    {frame['function']}")
                self.frames.setItemData(self.frames.count()-1,str(ref),C.Qt.ItemDataRole.ToolTipRole)
        self.frames.setVisible(len(frames)>1)
        self.show_frame(0)

    def view_for(self,path,snapshot=None):
        e=self.editor
        snap=snapshot if snapshot is not None else getattr(e.host.runner,"debug_sources",{}).get(str(path),{})
        if path==e.path and not e.code.document().isModified() and (
                snapshot is None and not snap.get("sha256") or
                e.on_disk is not None and sha256(e.on_disk).hexdigest()==snap.get("sha256")):
            self.stack.setCurrentWidget(e.code)
            return e.code
        if self.helper is None:
            from .workbench_editor import PythonInput,PythonColors
            self.helper=PythonInput()
            self.helper.setObjectName("debugProjectSource")
            self.helper.setFont(e.code.font())
            self.helper.setStyleSheet(e.code.styleSheet())
            self.helper.setTabStopDistance(e.code.tabStopDistance())
            self.helper.setLineWrapMode(W.QPlainTextEdit.LineWrapMode.NoWrap)
            self.helper.setReadOnly(True)
            self.helper.cursorPositionChanged.connect(e._cursor)
            self.helper.breakpointRequested.connect(e.toggle_breakpoint)
            self.helper.conditionRequested.connect(e.debug_tools.edit_condition)
            e.debug_tools.localize()
            self.colors=PythonColors(self.helper.document())
            self.colors.colors = e.coloring.colors
            self.stack.addWidget(self.helper)
        signature=(path,snap.get("sha256"))
        if signature!=self.signature:
            source=snap.get("text")
            if source is None and snap.get("sha256"):
                try:
                    raw=path.read_bytes()
                    if sha256(raw).hexdigest()==snap["sha256"]:
                        encoding,_=tokenize.detect_encoding(BytesIO(raw).readline)
                        source=raw.decode(encoding)
                except (OSError,UnicodeError,SyntaxError):
                    pass
            self.helper_path=path if source is not None else None
            self.helper.setPlainText(source if source is not None else "当前磁盘文件与运行时版本无法核对。")
            self.signature=signature
        self.helper.restore_breakpoints(e._saved_marks.get(path,()) if self.helper_path else ())
        self.stack.setCurrentWidget(self.helper)
        e._title()
        return self.helper if self.helper_path else None

    def show_frame(self,index):
        e=self.editor
        pause=e._pause()
        frames=(pause.get("stack") or [pause]) if pause else []
        if not 0<=index<len(frames):
            return
        frame=frames[index]
        path=Path(frame["file"]).resolve()
        line=frame["line"]
        view=self.view_for(path)
        ref=path.relative_to(e.host.project.root).as_posix()
        e.debug_location.setText(f"{'暂停于' if index==0 else '调用于'} {ref} · 第 {line} 行\n{frame['function']}")
        e.debug_vars.setPlainText("\n".join(f"{name} = {value}" for name,value in frame["locals"].items()))
        e.debug_tools.show_frame(index)
        if e.preview is None:
            from .debug_preview import DebugImageView
            e.preview=DebugImageView(e.debug_panel)
            e.inspection.addWidget(e.preview,1)
        image=pause.get("preview") if index==0 else None
        e.preview.set_preview(image)
        e.preview.setVisible(image is not None)
        if view:
            self.clear_line(view)
            block=view.document().findBlockByNumber(line-1)
            if block.isValid():
                cur=G.QTextCursor(block)
                mark=W.QTextEdit.ExtraSelection()
                mark.cursor=cur
                mark.format.setBackground(G.QColor("#ffe4a2"))
                mark.format.setProperty(G.QTextFormat.Property.UserProperty,True)
                mark.format.setProperty(G.QTextFormat.Property.FullWidthSelection,True)
                view.setExtraSelections(view.extraSelections()+[mark])
                view.paused_line=line
                view.setTextCursor(cur)
                view.centerCursor()
                view.gutter.update()
