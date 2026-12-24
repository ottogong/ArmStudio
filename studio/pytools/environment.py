"""Per-project local Python selections. No project files are written here."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sys
from tempfile import mkdtemp

from ..example_workspace import settings_directory
from ..project import atomic_write


def project_root(root):
    root = Path(root).expanduser().resolve(strict=True)
    if not root.is_dir() or not (root/"project.json").is_file():
        raise ValueError("请选择包含 project.json 的已保存工程")
    return root


def _key(root):
    return sha256(os.fsencode(os.path.normcase(project_root(root)))).hexdigest()[:24]


def _settings(root):
    return settings_directory()/"python-tools"/(_key(root)+".json")


def _venvs():
    return settings_directory()/"python-tools"/"envs"


def executable(path):
    """Resolve the directory, but keep a POSIX venv's final interpreter symlink."""
    path = Path(path).expanduser()
    if not path.is_absolute():
        raise ValueError("解释器需要绝对路径")
    path = path.parent.resolve(strict=True)/path.name
    pattern = r"python(?:\d+(?:\.\d+)*)?w?" + (r"\.exe" if os.name == "nt" else "")
    if not re.fullmatch(pattern, path.name, re.I) or not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError(f"需要可执行的 Python 解释器 · {path}")
    if path.name.lower() == "pythonw.exe" and path.with_name("python.exe").is_file():
        path = path.with_name("python.exe")
    return path


def interpreter_for(root):
    """Return the explicitly selected executable if it still exists. Never launch it."""
    try:
        data = json.loads(_settings(root).read_text(encoding="utf8"))
        if Path(data["root"]) == project_root(root):
            return executable(data["python"])
    except (KeyError, ValueError, TypeError, OSError, RuntimeError):
        pass
    return None


def select(root, path):
    root = project_root(root)
    interpreter = executable(path)
    contents = json.dumps(dict(root=str(root), python=str(interpreter)), ensure_ascii=False)
    atomic_write(_settings(root), contents.encode("utf8"))
    return interpreter


def active(root):
    return interpreter_for(root) or executable(sys.executable)


class InterpreterChanged(ValueError):
    """The requested task belongs to a different interpreter than the current one."""


def require_active(root, expected=None):
    """Pin one executable and reject an outdated UI selection before any launch."""
    path = active(root)
    if expected is not None and path != Path(expected):
        raise InterpreterChanged("工程解释器已更改，请核对当前解释器后重新执行")
    return path


def _owned_parent():
    base = _venvs()
    if base.resolve() != base:
        raise ValueError("受管环境目录不能使用重定向或符号链接")
    return base


def allocate(root):
    key = _key(root)
    base = _owned_parent()
    base.mkdir(exist_ok=True, parents=True)
    return Path(mkdtemp(prefix=key+"-", dir=base))


def discard_unfinished(root, directory):
    """Only a newly allocated, unpublished workspace can be removed after failed creation."""
    if (directory.parent == _owned_parent() and directory.name.startswith(_key(root)+"-")
            and directory.resolve() == directory and not (directory/".armstudio-env").exists()):
        shutil.rmtree(directory, ignore_errors=True)


def venv_python(directory):
    return directory/("Scripts/python.exe" if os.name == "nt" else "bin/python")


def finish(root, directory):
    path = executable(venv_python(directory))
    if path != venv_python(directory) or directory.parent != _owned_parent():
        raise ValueError("独立环境解释器目录无效")
    atomic_write(directory/".armstudio-env", _key(root).encode("ascii"), overwrite=False)
    return select(root, path)


def managed(root, path):
    """Match a local provisioned venv, not just a folder containing pyvenv.cfg."""
    try:
        path = executable(path)
        directory = path.parent.parent
        key = _key(root)
        if (path != venv_python(directory) or directory.parent != _owned_parent()
                or not directory.name.startswith(key+"-") or directory == Path(sys.prefix).resolve()
                or directory == Path(sys.base_prefix).resolve()):
            return False
        marker = directory/".armstudio-env"
        config = directory/"pyvenv.cfg"
        if (marker.resolve() != marker or config.resolve() != config
                or marker.read_text("ascii") != key):
            return False
        options = dict(tuple(s.strip().lower() for s in line.split("=", 1))
                       for line in config.read_text(encoding="utf8").splitlines() if "=" in line)
        return options.get("include-system-site-packages") == "false"
    except (ValueError, TypeError, OSError, RuntimeError):
        return False


def inside(root, value, *, script=False):
    root = project_root(root)
    path = (root/Path(value)).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError("文件或目录必须位于当前工程内")
    if script and (not path.is_file() or path.suffix.lower() != ".py"):
        raise ValueError("请选择工程内的 .py 脚本")
    if not script and not path.is_dir():
        raise ValueError("请选择工程内测试目录")
    return path


def package_request(action, value):
    if action not in ("install", "uninstall") or not isinstance(value, (str, Path)):
        raise ValueError("请输入有效的软件包名")
    value = str(value).strip()
    if action == "install" and value.lower().endswith(".whl"):
        path = Path(value)
        if not path.is_absolute() or not path.is_file() or path.resolve().suffix.lower() != ".whl":
            raise ValueError("请指定已有的本地 wheel 文件")
        return str(path.resolve())
    name = r"[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?"
    version = r"(?:==[A-Za-z0-9][A-Za-z0-9_.+!-]*)?" if action == "install" else ""
    if len(value) > 240 or not re.fullmatch(name+version, value):
        raise ValueError("仅支持单一包名、包名==版本或本地 wheel 文件")
    if value.split("==", 1)[0].lower() == "pip":
        raise ValueError("请保留受管环境的 pip")
    return value
