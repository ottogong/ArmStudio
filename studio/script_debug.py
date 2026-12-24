"""调试子进程的行跟踪与有界变量摘要；仅在用户给出断点时加载。"""
from itertools import islice
import hashlib
from pathlib import Path
import sys
import tokenize

import numpy as np

from .debug_expressions import ExpressionError, evaluate, scope_items, validate, validate_watches


def breakpoint_lines(lines):
    result = set()
    for line in lines:
        if type(line) is not int or line < 1:
            raise ValueError("断点必须使用从 1 开始的整数行号")
        result.add(line)
    return frozenset(result)


def breakpoint_map(spec, entry, root):
    """旧调用仍可只传入口文件的行号列表。新调用按项目源文件保存。"""
    root=Path(root).resolve()
    grouped=spec if isinstance(spec,dict) else {entry:spec}
    result={}
    for ref,lines in grouped.items():
        path=(root/Path(ref)).resolve()
        if not path.is_relative_to(root) or path.suffix.lower() not in (".py",".pyw"):
            raise ValueError("断点文件须是当前工程内的 Python 源文件")
        keep=breakpoint_lines(lines)
        if keep:
            if isinstance(lines, dict):
                keep = {n: validate(lines[n]) if lines[n] != "" else "" for n in keep}
            result[str(path)]=keep
    return result


def _brief(value, level=0):
    # 使用精确类型，避免触发用户对象/容器子类的 repr、迭代器、属性或 __len__。
    t = type(value)
    if value is None or t is bool or t is float or t is complex:
        return repr(value)
    if t is int:
        return repr(value) if value.bit_length() <= 256 else f"<int {value.bit_length()} bits>"
    if t is str:
        return repr(value[:120]) + ("…" if len(value) > 120 else "")
    if t is bytes or t is bytearray:
        return f"<{t.__name__} {len(value)} bytes>"
    if t is np.ndarray:
        return f"ndarray(shape={value.shape}, dtype={value.dtype.name})"
    if t is dict or t is list or t is tuple:
        if level >= 2:
            return f"<{t.__name__} len={len(value)}>"
        if t is dict:
            pieces = [f"{_brief(k, level+1)}: {_brief(v, level+1)}"
                      for k,v in islice(value.items(), 5)]
            left,right = "{","}"
        else:
            pieces = [_brief(v, level+1) for v in value[:5]]
            left,right = ("[","]") if t is list else ("(",")")
        if len(value) > 5:
            pieces.append("…")
        return left + ", ".join(pieces)[:220] + right
    # 通过 type 自身的内置描述符读取类名，避开用户定义的元类属性。
    name = type.__dict__["__name__"].__get__(t, type)
    return "<" + str.__getitem__(name, slice(64)) + ">"


def _pause_info(frame,preview_image=True):
    # 变量名和采样个数均有上限；只展开内置容器的前几项。
    visible = {}
    try:
        for name,value in scope_items(frame.f_locals, 256):
            if type(name) is str and len(name) <= 256 and not name.startswith("__"):
                visible[name] = value
                if len(visible) == 32:
                    break
    except (ExpressionError, RuntimeError):
        # Do not dispatch to a custom namespace or block on concurrent changes.
        visible.clear()
    result = dict(file=frame.f_code.co_filename, line=frame.f_lineno,
                  function=frame.f_code.co_name,
                  locals={name[:96]:_brief(value)[:256] for name,value in visible.items()})
    if preview_image:
        from .debug_frame import encode_frame_preview
        preview = encode_frame_preview(visible)
        if preview is not None:
            result["preview"] = preview
    return result


def watch_values(frame, sources):
    rows = []
    for source in validate_watches(sources):
        try:
            rows.append({"value": _brief(evaluate(source, frame))[:256]})
        except ExpressionError as exc:
            rows.append({"error": exc.code})
        except Exception:
            rows.append({"error": "changed"})
    return rows


class ScriptTrace:
    def __init__(self, pipe, filename, lines, project_root=None):
        self.pipe = pipe
        self.root=Path(project_root or Path(filename).parent).resolve()
        self.filename = str(Path(filename).resolve())
        self.lines = breakpoint_map(lines,self.filename,self.root)
        self.step_frame = None
        self.mode = "continue"
        self.files = {}
        self.sources = {}
        self.sent = set()

    def source(self,frame):
        ref=frame.f_code.co_filename
        if ref not in self.files:
            local=None
            if ref.lower().endswith((".py",".pyw")) and not ref.startswith("<"):
                path=Path(ref).resolve()
                if path.is_relative_to(self.root):
                    local=str(path)
                    if local not in self.sources:
                        try:
                            with path.open("rb") as f:
                                raw=f.read(1024*1024+1)
                                digest=hashlib.sha256(raw)
                                if len(raw)>1024*1024:
                                    while chunk:=f.read(1024*1024):
                                        digest.update(chunk)
                            if len(raw)<=1024*1024:
                                from io import BytesIO
                                encoding,_=tokenize.detect_encoding(BytesIO(raw).readline)
                                self.sources[local]={"text":raw.decode(encoding),"sha256":digest.hexdigest()}
                            else:
                                self.sources[local]={"sha256":digest.hexdigest()}
                        except (OSError,UnicodeError,SyntaxError):
                            self.sources[local]={}
            self.files[ref]=local
        return self.files[ref]

    def parent(self,frame):
        current=frame.f_back
        while current is not None and self.source(current) is None:
            current=current.f_back
        return current

    def call(self, frame, event, arg):
        if self.source(frame) is not None:
            return self.trace
        return None

    def trace(self, frame, event, arg):
        if event == "return" and self.step_frame is frame:
            self.step_frame = self.parent(frame)
        elif event == "line":
            filename=self.source(frame)
            marks = self.lines.get(filename, ())
            error = None
            hit = frame.f_lineno in marks
            condition = marks.get(frame.f_lineno) if isinstance(marks, dict) else None
            if condition:
                try:
                    hit = evaluate(condition, frame, condition=True)
                except ExpressionError as exc:
                    # A broken condition must remain discoverable and editable.
                    error = exc.code
            should_stop = self.mode == "into" or self.step_frame is frame or hit
            if should_stop:
                report=_pause_info(frame)
                stack=[{k:v for k,v in report.items() if k!="preview"}]
                frames = [frame]
                parent=self.parent(frame)
                while parent is not None and len(stack)<24:
                    stack.append(_pause_info(parent,False))
                    frames.append(parent)
                    parent=self.parent(parent)
                report["stack"]=stack
                if condition:
                    report["condition"] = condition
                    report["condition_error"] = error
                report["sources"]={}
                for item in stack:
                    absolute=self.files.get(item["file"])
                    if absolute and absolute not in self.sent:
                        report["sources"][absolute]=self.sources.get(absolute,{})
                        self.sent.add(absolute)
                def inspect(index, sources):
                    return watch_values(frames[index], sources)
                command, mode, lines = self.pipe.request(("debug_pause", report), watch=inspect)
                if command != "debug_resume" or mode not in ("continue","next","into","out"):
                    raise RuntimeError("无效的调试恢复命令")
                if lines is not None:
                    self.lines = lines
                self.mode=mode
                self.step_frame=frame if mode=="next" else self.parent(frame) if mode=="out" else None
        return self.trace

    def __enter__(self):
        self.previous = sys.gettrace()
        sys.settrace(self.call)
        return self

    def __exit__(self, *_):
        sys.settrace(self.previous)
        self.step_frame = None
