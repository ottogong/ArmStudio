"""Reviewable project-only edits. No filesystem changes until the user accepts a preview."""

from contextlib import ExitStack
from dataclasses import dataclass
from difflib import SequenceMatcher, unified_diff
from io import StringIO
from keyword import iskeyword
from pathlib import Path
from unicodedata import normalize
import ast
import tokenize

from ..project import atomic_write
from ..run_sources import decode, editor_bytes
from .language_workspace import allowed_source


def normalized(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _path(root, name):
    path = Path(name).absolute()
    if path.suffix.lower() != ".py" or not allowed_source(root, path):
        raise ValueError(f"仅能修改当前工程的可见 Python 源文件，不支持链接、嵌套工程或归档目录 · {name}")
    if not path.is_file() or path.resolve(strict=True) != path:
        raise ValueError(f"源文件已移动或尚未保存 · {path.name}")
    return path


def valid_name(name):
    # ast.parse accepts assignment to __debug__, but Python rejects it at compilation.
    return (
        isinstance(name, str)
        and name.isidentifier()
        and not iskeyword(name)
        and normalize("NFKC", name) != "__debug__"
    )


def _identifiers(text):
    return {
        t.string for t in tokenize.generate_tokens(StringIO(text).readline) if t.type == tokenize.NAME
    }


@dataclass(frozen=True)
class Change:
    path: Path
    before: bytes
    after: bytes

    def reverse(self):
        return Change(self.path, self.after, self.before)

    def diff(self, root):
        name = self.path.relative_to(root).as_posix()
        return "\n".join(
            unified_diff(
                decode(self.before).splitlines(),
                decode(self.after).splitlines(),
                name,
                name,
                n=2,
                lineterm="",
            )
        )


def prepare(root, edits, old_name, new_name):
    """Match the LSP source text to disk and preserve source encodings and line endings."""
    if not valid_name(new_name) or old_name == new_name:
        raise ValueError("请使用不同且合法的 Python 标识符")
    root = Path(root).resolve(strict=True)
    changes, collisions = {}, []
    for name, (before, after) in edits.items():
        path = _path(root, name)
        raw = path.read_bytes()
        before, after = normalized(before), normalized(after)
        if normalized(decode(raw)) != before:
            raise ValueError(f"{path.name} 与分析时不同，请保存或重新打开后重试")
        if before == after:
            continue
        if path in changes or old_name not in before or new_name not in after:
            raise ValueError(f"请重新核对重命名范围 · {path.name}")
        ast.parse(after, filename=path.name)
        if new_name in _identifiers(before):
            collisions.append(path.name)
        changes[path] = Change(path, raw, editor_bytes(after, raw))
    if not changes:
        raise ValueError("未找到可重命名的定义或引用")
    return tuple(changes.values()), collisions


def apply(root, changes, *, write=atomic_write):
    """Lock in stable order and recheck the entire set before changing the first file."""
    root = Path(root).resolve(strict=True)
    changes = tuple(changes)
    dirs = sorted({_path(root, c.path).parent for c in changes})
    if len({c.path for c in changes}) != len(changes):
        raise ValueError("同一文件存在重复修改")
    from ..editor_storage import write_lock
    from ..editor_project_sources import invalidate_timestamp_cache

    with ExitStack() as locks:
        for directory in dirs:
            locks.enter_context(write_lock(directory / ".armstudio-editor-source.lock"))
        for c in changes:
            if _path(root, c.path).read_bytes() != c.before:
                raise ValueError(f"{c.path.name} 在预览后已改变，已取消整组修改")
        written = []
        try:
            for c in changes:
                if _path(root, c.path).read_bytes() != c.before:
                    raise ValueError(f"保存期间源文件改变 · {c.path.name}")
                write(c.path, c.after)
                written.append(c)
                invalidate_timestamp_cache(c.path, root)
        except Exception as error:
            failures = []
            for c in reversed(written):
                try:
                    if _path(root, c.path).read_bytes() != c.after:
                        raise ValueError
                    atomic_write(c.path, c.before)
                    invalidate_timestamp_cache(c.path, root)
                except (OSError, ValueError):
                    failures.append(c.path.name)
            if failures:
                raise RuntimeError(
                    "操作中断，以下文件无法自动还原，请核对 " + ", ".join(failures)
                ) from error
            raise
    return tuple(c.reverse() for c in changes)


def format_edits(before, after):
    """Yield disjoint edits from end to start, in zero-based Python character offsets."""
    from itertools import accumulate

    old, new = before.splitlines(keepends=True), after.splitlines(keepends=True)
    offsets = list(accumulate(map(len, old), initial=0))
    for tag, a, b, x, y in reversed(SequenceMatcher(None, old, new).get_opcodes()):
        if tag == "equal":
            continue
        # Keep unchanged parts of individual lines in place. Qt anchors breakpoints
        # to text cursors, which otherwise collapse together on document replacement.
        groups = ((a, b, x, y),)
        if b - a == y - x:
            groups = ((a + i, a + i + 1, x + i, x + i + 1) for i in reversed(range(b - a)))
        for start, end, left, right in groups:
            prior = before[offsets[start] : offsets[end]]
            updated = "".join(new[left:right])
            if prior == updated:
                continue
            limit = min(len(prior), len(updated))
            lo = tail = 0
            while lo < limit and prior[lo] == updated[lo]:
                lo += 1
            while lo + tail < limit and prior[-1 - tail] == updated[-1 - tail]:
                tail += 1
            yield offsets[start] + lo, offsets[end] - tail, updated[lo : len(updated) - tail]
