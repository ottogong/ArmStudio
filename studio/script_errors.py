"""短命脚本子进程内保存工程源码，以异常 traceback 的真实帧选择文件与行。"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
import tokenize
from types import CodeType


class FailureSources:
    """只观察编译/执行模块的事件，不跟踪函数、逐行执行或用户变量。"""
    limit = 1024 * 1024

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.sources = {}
        self.remaining = 4 * self.limit
        self.enabled = True

    def local(self, filename):
        if not isinstance(filename, str) or not filename.lower().endswith((".py", ".pyw")):
            return None
        path = Path(filename)
        if not path.is_absolute() or not path.is_relative_to(self.root):
            return None
        try:
            path = path.resolve()
        except (OSError, ValueError, RuntimeError):
            return None
        return str(path) if path.is_relative_to(self.root) else None

    def audit(self, event, args):
        if not self.enabled or event not in ("compile", "exec"):
            return
        try:
            if event == "compile":
                source, filename = args
                if not isinstance(source, (bytes, str)):
                    return
            else:
                code = args[0]
                if not isinstance(code, CodeType) or code.co_name != "<module>":
                    return
                filename, source = code.co_filename, None
            path = self.local(filename)
            if not path or path in self.sources or len(self.sources) >= 128:
                return
            from_file = source is None
            if from_file:
                with open(path, "rb") as f:
                    source = f.read(min(self.limit, self.remaining) + 1)
            if len(source) > min(self.limit, self.remaining):
                return
            if isinstance(source, str):
                raw, text = source.encode("utf8"), source
            else:
                raw = source
                encoding, _ = tokenize.detect_encoding(BytesIO(raw).readline)
                text = raw.decode(encoding)
            if len(raw) <= self.remaining:
                self.sources[path] = (text, sha256(raw).hexdigest(), from_file)
                self.remaining -= len(raw)
        except (OSError, ValueError, UnicodeError, SyntaxError, RuntimeError):
            # A source snapshot is optional. The originating Python operation must still proceed.
            return

    @staticmethod
    def matches(code, compiled):
        todo = [compiled]
        while todo:
            candidate = todo.pop()
            if candidate == code and candidate.co_linetable == code.co_linetable:
                return True
            todo.extend(c for c in candidate.co_consts if isinstance(c, CodeType))
        return False

    def report(self, error):
        self.enabled = False
        frames, sources, seen = [], {}, set()
        while error is not None and id(error) not in seen and len(frames) < 48:
            seen.add(id(error))
            trace = error.__traceback__
            current = []
            while trace:
                code = trace.tb_frame.f_code
                path = self.local(code.co_filename)
                if path:
                    current.append((path, trace.tb_lineno, code.co_name, code))
                trace = trace.tb_next
            if isinstance(error, SyntaxError):
                path = self.local(error.filename)
                if path and error.lineno:
                    current.append((path, error.lineno, "语法检查", None))
            for path, line, name, code in reversed(current):
                if len(frames) >= 48:
                    break
                frames.append(dict(file=path, line=line, function=name))
                snap = self.sources.get(path)
                if path in sources or not snap:
                    continue
                text, digest, from_file = snap
                if from_file and code is not None:
                    # Cached bytecode may outlive its original .py. Verify code and line mapping.
                    try:
                        compiled = compile(text, path, "exec", dont_inherit=True, optimize=sys.flags.optimize)
                    except (SyntaxError, ValueError):
                        continue
                    if not self.matches(code, compiled):
                        continue
                sources[path] = dict(text=text, sha256=digest)
            error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
        return dict(frames=frames, sources=sources)
