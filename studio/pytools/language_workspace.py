"""A private, disposable filesystem overlay. Only static Python sources are copied."""

import json
import os
import stat
import tokenize
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

_SKIP = {
    "__pycache__",
    "venv",
    "env",
    "node_modules",
    "build",
    "dist",
    "site-packages",
    "runs",
    "history",
    "snapshots",
    "experiments",
    "checkpoints",
    "reports",
    "records",
    "recordings",
    "backups",
}
_SUFFIX = (".py", ".pyi")
_MARKERS = {"project.json", "experiment.json", "pyvenv.cfg"}


def _link(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _source_entry(path):
    """Inspect the entry itself. Missing entries are allowed for unsaved buffers."""
    name = path.name
    if (not name or name.startswith(".") or name.casefold() in _SKIP or ":" in name
            or path.is_reserved() or (os.name == "nt" and name.endswith((" ", ".")))):
        return False
    try:
        info = path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return not (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN
        or getattr(info, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)
    )


def _marked(folder):
    try:
        with os.scandir(folder) as entries:
            return any(entry.name.casefold() in _MARKERS for entry in entries)
    except FileNotFoundError:
        return False
    except OSError:
        return True


def allowed_source(parent, path, *, scanned=False):
    """Use the same boundary for discovery, explicit buffers and every write check."""
    if not path.is_relative_to(parent) or path.suffix.lower() not in _SUFFIX:
        return False
    for part in path.relative_to(parent).parts:
        parent = parent / part
        if not _source_entry(parent):
            return False
        if not scanned and parent != path and _marked(parent):
            return False
    return True


def _sources(root):
    # A project may own scripts registered outside scripts/. Do not recursively
    # index arbitrary neighbors, archived experiments or nested projects.
    folder = root / "scripts"
    if _source_entry(folder) and folder.is_dir():
        for base, subdirs, files in os.walk(folder, followlinks=False):
            base = Path(base)
            if _MARKERS.intersection(name.casefold() for name in files + subdirs):
                subdirs.clear()
                continue
            subdirs[:] = [name for name in subdirs if _source_entry(base / name)]
            for name in files:
                if name.lower().endswith(_SUFFIX) and allowed_source(root, base / name, scanned=True):
                    yield base / name
    manifest = root / "project.json"
    if not _link(manifest) and manifest.is_file():
        try:
            items = json.loads(manifest.read_text(encoding="utf-8-sig")).get("scripts", [])
        except (OSError, ValueError, AttributeError):
            return
        if isinstance(items, list):
            for name in items:
                if isinstance(name, str) and "\0" not in name and allowed_source(root, root / name):
                    yield root / name


def environment_paths(interpreter):
    if not interpreter:
        return []
    file = Path(interpreter).absolute()
    home = file.parent
    if home.name.casefold() in ("scripts", "bin"):
        home = home.parent
    # Never launch the selected interpreter, import sitecustomize or execute a .pth file.
    sites = []
    if not _link(home / "Lib"):
        sites.append(home / "Lib" / "site-packages")
    if not _link(home / "lib"):
        sites.extend(
            folder / "site-packages"
            for folder in sorted((home / "lib").glob("python*"))
            if not _link(folder)
        )
    return [str(path) for path in sites if not _link(path) and path.is_dir()]


class Overlay:
    def __init__(self, root, interpreter):
        self.root = Path(root).resolve()
        self.temp = TemporaryDirectory(prefix="armstudio-index-")
        self.cwd = Path(self.temp.name) / "runtime"
        self.mirror = Path(self.temp.name) / "workspace"
        self.cwd.mkdir()
        self.mirror.mkdir()
        self.extra = [str(self.mirror / "scripts"), str(self.mirror), *environment_paths(interpreter)]
        self.names = {}
        self.paths = {}
        self.documents = {}
        self.cache = {}
        self.open = set()

    def path(self, value):
        path = Path(value)
        if not path.is_absolute():
            path = self.root / path
        return Path(os.path.abspath(path))

    def _mirror_name(self, path, *, scanned):
        if scanned or allowed_source(self.root, path):
            return self.mirror / path.relative_to(self.root)
        # An explicit outside buffer may be inspected, but is never a rename target.
        digest = sha256(str(path).encode("utf8")).hexdigest()[:20]
        return self.mirror.parent / "external" / digest / path.name

    def sync(self, documents):
        active = {self.path(p): text for p, text in documents.items()}
        sources = set(_sources(self.root)) | active.keys()
        paths, names, texts, signatures = {}, {}, {}, {}
        for path in sorted(sources):
            if path.suffix.lower() not in _SUFFIX or ":" in path.name or path.is_reserved():
                continue
            if path in active:
                text = active[path]
            else:
                try:
                    if not path.is_file():
                        continue
                    stat = path.stat()
                    signature = stat.st_mtime_ns, stat.st_size, stat.st_ino, stat.st_ctime_ns
                    if self.cache.get(path) == signature:
                        text = self.documents[path]
                    else:
                        raw = path.read_bytes()
                        encoding, _ = tokenize.detect_encoding(BytesIO(raw).readline)
                        text = raw.decode(encoding)
                    signatures[path] = signature
                except (OSError, UnicodeError, SyntaxError, LookupError):
                    continue
            if not isinstance(text, str):
                raise TypeError("文档内容需要 Python 字符串")
            copy = self._mirror_name(path, scanned=path not in active)
            if self.documents.get(path) != text or self.paths.get(path) != copy:
                copy.parent.mkdir(parents=True, exist_ok=True)
                # Keep declared source encodings for Jedi's cross-file reads.
                try:
                    encoding, _ = tokenize.detect_encoding(BytesIO(text.encode("utf8")).readline)
                    data = text.encode(encoding)
                except (UnicodeError, SyntaxError, LookupError):
                    data = text.encode("utf8")
                copy.write_bytes(data)
            names[copy], paths[path], texts[path] = path, copy, text
        for retired in self.names.keys() - names.keys():
            retired.unlink(missing_ok=True)
        self.cache, self.paths, self.names, self.documents = signatures, paths, names, texts
        self.open = set(active) & texts.keys()

    def editable(self, path):
        return (path in self.paths and self.paths[path].is_relative_to(self.mirror)
                and allowed_source(self.root, path))

    def close(self):
        self.temp.cleanup()
