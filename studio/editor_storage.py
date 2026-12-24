"""短时协调同一项目的脚本写回、导入和清单登记。确认对话框不持锁。"""
from contextlib import contextmanager
import json
from pathlib import Path

from PySide6.QtCore import QLockFile

from .project import _save_manifest, atomic_write, merge_refs, save_checked


@contextmanager
def write_lock(path):
    lock = QLockFile(str(path))
    lock.setStaleLockTime(0)
    if not lock.tryLock(1000):
        raise OSError("另一个窗口正在写入，或工程目录不可写。请稍后重试。")
    try:
        yield
    finally:
        lock.unlock()


def read_optional(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def write_source(path, expected, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    with write_lock(path.parent / ".armstudio-editor-source.lock"):
        current = read_optional(path)
        if current == raw:
            return
        if current != expected:
            raise ValueError(f"{path.name} 在确认后又被修改。当前草稿已保留，请再次保存。")
        atomic_write(path, raw, overwrite=expected is not None)


def save_with_registry(project, known):
    """桌面锁与清单校验分开，命令行服务也可复用后者。"""
    with write_lock(project.root / ".armstudio-example-import.lock"):
        save_checked(project, known)


def register_script(project, path):
    """仅向最新脚本清单添加当前文件，同时保留其它窗口登记的脚本及磁盘工程字段。"""
    src = Path(path).resolve(strict=True)
    if src.suffix.lower() != ".py":
        raise ValueError("请选择 .py 脚本")
    root = project.root
    if src.is_relative_to(root) and src.relative_to(root).as_posix() in project.data["scripts"]:
        return src
    # Shared with the existing example importer, which can also append a script.
    with write_lock(root / ".armstudio-example-import.lock"):
        dest = src
        if not src.is_relative_to(root):
            raw = src.read_bytes()
            folder = (root / "scripts").resolve()
            if not folder.is_relative_to(root):
                raise ValueError("脚本目录不在工程内")
            number = 1
            while True:
                dest = folder / (src.name if number==1 else f"{src.stem}_{number}.py")
                try:
                    atomic_write(dest, raw, overwrite=False)
                except FileExistsError:
                    if read_optional(dest) == raw:
                        break
                    number += 1
                else:
                    break
        ref = dest.relative_to(root).as_posix()
        manifest = root / "project.json"
        original = manifest.read_bytes()
        data = json.loads(original)
        refs = data["scripts"]
        if ref not in refs:
            refs.append(ref)
            _save_manifest(root, data, original)
        project.data["scripts"] = list(refs)
        return dest
