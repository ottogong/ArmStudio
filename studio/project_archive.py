"""可迁移的 ArmStudio 工程 ZIP。工作目录、运行原记录均使用相对路径。"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, is_zipfile

from .project import Project
from .robot import asset_files

SCHEMA = "armstudio.project-archive/v1"
MANIFEST = "armstudio-manifest.json"
BLOCK = 1024 * 1024
CACHES = {".git", ".venv", "__pycache__", ".pytest_cache"}
RECORD_DIRS = (("runs",), ("experiments",), ("firmware","logs"), ("input","recordings"))
MAX_FILES = 120_000
MAX_MANIFEST = 40 * BLOCK


def _step(cancelled):
    if cancelled():
        raise InterruptedError("已取消工程归档")


def _portable(name):
    if not isinstance(name, str) or not name or "\\" in name:
        raise ValueError("归档路径不是工程内相对路径")
    for part in name.split("/"):
        if (not part or part in (".", "..") or part.endswith((" ", "."))
                or PureWindowsPath(part).is_reserved()
                or any(ord(c)<32 or c in '<>:"|?*' for c in part)):
            raise ValueError(f"Windows 无法安全使用归档路径 {name!r}")
    return name


def _group(parts):
    words = tuple(s.casefold() for s in parts)
    if (any(s in CACHES for s in words) or words[:2] == ("firmware","builds")
            or words in (("input","gamepad-state.json"), ("input","gamepad-replay.json"))
            or words[-1].endswith((".pyc",".pyo"))):
        return "skip"
    return "records" if any(words[:len(p)]==p for p in RECORD_DIRS) else "source"


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _scan(root, required, records, cancelled):
    files, dirs = {}, set()
    def walk(folder):
        _step(cancelled)
        for path in folder.iterdir():
            _step(cancelled)
            rel = path.relative_to(root)
            name = rel.as_posix()
            group = _group(rel.parts)
            if group == "skip" or (group == "records" and not records and name not in required):
                continue
            _portable(name)
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info,"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"请将链接或重解析点替换为工程内的实际文件：{name}")
            if stat.S_ISDIR(info.st_mode):
                dirs.add(name)
                walk(path)
            elif stat.S_ISREG(info.st_mode):
                files[name] = _stamp(info)
            else:
                raise ValueError(f"工程包含特殊文件 {name}")
            if len(files)+len(dirs)>MAX_FILES:
                raise ValueError("工程文件数超出归档清单容量")
    walk(root)
    return files, dirs


def _required(project):
    root = project.root
    robot = root / project.data["robot"]
    paths = [root/"project.json", robot, *asset_files(robot), *(root/s for s in project.data["scripts"])]
    names = set()
    for path in paths:
        rel = path.resolve().relative_to(root)
        if _group(rel.parts)=="skip":
            raise ValueError(f"工程必需文件位于生成目录，请移到工程源码目录：{rel}")
        names.update(parent.as_posix() for parent in (rel,*rel.parents))
    return names


def inventory(project,cancelled=lambda:False):
    project = Project.open(project.root)
    required = _required(project)
    inputs, _ = _scan(project.root,required,False,cancelled)
    result = {"source":[len(inputs),sum(stamp[2] for stamp in inputs.values())]}
    try:
        complete, _ = _scan(project.root,required,True,cancelled)
    except InterruptedError:
        raise
    except (ValueError,OSError) as exc:
        result.update(records=[0,0],records_error=str(exc))
    else:
        sizes=[stamp[2] for name,stamp in complete.items() if name not in inputs]
        result["records"]=[len(sizes),sum(sizes)]
    return result


@lru_cache(maxsize=1)
def _windows_files():
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    return create,close


@contextmanager
def _read_lock(path):
    """Windows 只共享读，已有写句柄会导致失败。在整个文件集合上持锁后才开始复制。"""
    if os.name != "nt":
        yield
        return
    import ctypes
    from ctypes import wintypes
    create,close = _windows_files()
    handle = create(str(path), 0x80000000, 1, None, 3, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        code = ctypes.get_last_error()
        if code == 32:
            raise ValueError(f"文件正在写入，请先结束相应记录或保存操作：{path.name}")
        raise OSError(code,ctypes.FormatError(code),str(path))
    try:
        yield
    finally:
        close(handle)


def _digest(src, out, cancelled, advance):
    h = sha256()
    written = 0
    while True:
        _step(cancelled)
        chunk = src.read(BLOCK)
        if not chunk:
            return written, h.hexdigest()
        if out is not None:
            out.write(chunk)
        written += len(chunk)
        h.update(chunk)
        advance(len(chunk))


def export_archive(project, target, *, records=False, cancelled=lambda:False, progress=lambda *_:None):
    root = project.root.resolve()
    target = Path(target).resolve()
    if target.is_relative_to(root) or not target.parent.is_dir() or target.is_dir():
        raise ValueError("归档文件须保存到工程目录以外的现有文件夹")
    original = _stamp(target.stat()) if target.exists() else None
    project = Project.open(root)
    required = _required(project)
    files, dirs = _scan(root,required,records,cancelled)
    temp = None
    try:
        with ExitStack() as locks:
            for name in sorted(files):
                _step(cancelled)
                locks.enter_context(_read_lock(root/name))
            if _scan(root,required,records,cancelled)!=(files,dirs):
                raise ValueError("工程文件在准备期间发生变化，请重新导出")
            # Re-read and validate the now-frozen manifest and all its declared file references.
            project = Project.open(root)
            if _required(project)!=required:
                raise ValueError("工程的资源引用已变化，请重新导出")
            manifest = dict(schema=SCHEMA, name=project.data["name"], format_version=project.data["format_version"],
                            created_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            mode="with-records" if records else "source",
                            directories=sorted(dirs), files=[])
            total = sum(s[2] for s in files.values())
            done = 0
            def advance(size):
                nonlocal done
                done += size
                progress(name,done,total)
            with NamedTemporaryFile(prefix=".armstudio-",suffix=".tmp",dir=target.parent,delete=False) as f:
                temp = Path(f.name)
            with ZipFile(temp,"w",compression=ZIP_DEFLATED,compresslevel=3,allowZip64=True) as package:
                for name in sorted(files):
                    with (root/name).open("rb") as src, package.open("project/"+name,"w",force_zip64=True) as out:
                        size,digest = _digest(src,out,cancelled,advance)
                    if size!=files[name][2]:
                        raise ValueError(f"文件大小发生变化：{name}")
                    manifest["files"].append(dict(path=name,bytes=size,sha256=digest))
                meta = json.dumps(manifest,ensure_ascii=False,indent=1).encode("utf8")
                if len(meta)>MAX_MANIFEST:
                    raise ValueError("工程归档清单过大")
                package.writestr(MANIFEST,meta)
            if os.name != "nt":
                # Platforms without Windows share modes perform a second content scan.
                for row in manifest["files"]:
                    with (root/row["path"]).open("rb") as f:
                        if _digest(f,None,cancelled,lambda _:None)[1]!=row["sha256"]:
                            raise ValueError("工程文件在导出期间发生变化")
            if _scan(root,required,records,cancelled)!=(files,dirs):
                raise ValueError("工程文件在导出期间发生变化，请重新导出")
            _step(cancelled)
            if (_stamp(target.stat()) if target.exists() else None)!=original:
                raise ValueError("目标归档文件已经变化，请重新选择保存位置")
            if original is None and os.name=="nt":
                temp.rename(target)
            else:
                os.replace(temp,target)
            temp = None
        return manifest
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _manifest(package):
    members = package.infolist()
    index = {info.filename:info for info in members}
    if len(index)!=len(members) or len(index)>MAX_FILES+1 or MANIFEST not in index:
        raise ValueError("归档清单缺失、过大或包含重复条目")
    if index[MANIFEST].file_size > MAX_MANIFEST:
        raise ValueError("工程归档清单过大")
    data = json.loads(package.read(MANIFEST))
    if (not isinstance(data,dict) or data.get("schema")!=SCHEMA or data.get("format_version")!=1
            or data.get("mode") not in ("source","with-records") or not isinstance(data.get("name"),str)
            or not isinstance(data.get("directories"),list) or not isinstance(data.get("files"),list)
            or len(data["directories"])+len(data["files"])>MAX_FILES):
        raise ValueError("不支持的工程归档格式")
    kinds, expected = {}, {MANIFEST}
    for directory in data["directories"]:
        key = _portable(directory).casefold()
        if key in kinds:
            raise ValueError("归档包含 Windows 同名目录")
        kinds[key]="dir"
    all_paths = list(data["directories"])
    for row in data["files"]:
        if not isinstance(row,dict):
            raise ValueError("无效的文件清单")
        name = _portable(row.get("path"))
        member = "project/"+name
        info = index.get(member)
        if (name.casefold() in kinds or info is None or type(row.get("bytes")) is not int
                or info.file_size!=row["bytes"] or not re.fullmatch("[a-f0-9]{64}",str(row.get("sha256","")))
                or info.flag_bits & 1 or stat.S_IFMT(info.external_attr >> 16) not in (0,stat.S_IFREG)):
            raise ValueError(f"归档的文件或大小记录无效：{name}")
        kinds[name.casefold()]="file"
        expected.add(member)
        all_paths.append(name)
    directories = set(data["directories"])
    for name in all_paths:
        parent = name.rpartition("/")[0]
        if parent and parent not in directories:
            raise ValueError(f"归档中的父目录拼写或类型不一致：{name}")
    if expected!=set(index) or "project/project.json" not in expected:
        raise ValueError("归档清单与实际工程文件清单不符")
    return data


def inspect_archive(path):
    if not is_zipfile(path):
        raise ValueError("请选择 ArmStudio 导出的工程 ZIP 归档")
    with ZipFile(path) as package:
        return _manifest(package)


def _check_dest(path):
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise ValueError("恢复工程需要新目录或空目录")


@dataclass
class StagedProject:
    project: Project
    dest: Path
    temp: TemporaryDirectory
    manifest: dict

    def publish(self):
        _check_dest(self.dest)
        old_empty = self.dest.exists()
        if old_empty:
            self.dest.rmdir()
        try:
            self.project.root.rename(self.dest)
        except OSError:
            if old_empty and not self.dest.exists():
                self.dest.mkdir(exist_ok=True)
            raise
        self.project.root = self.dest
        self.temp.cleanup()
        return self.project

    def close(self):
        self.temp.cleanup()


def stage_import(path, dest, *, cancelled=lambda:False, progress=lambda *_:None):
    dest = Path(dest).resolve()
    if not dest.parent.is_dir():
        raise ValueError("请选择现有父目录")
    _check_dest(dest)
    tmp = TemporaryDirectory(prefix=".armstudio-import-",dir=dest.parent)
    try:
        root = Path(tmp.name)/"project"
        root.mkdir()
        with _read_lock(path), ZipFile(path) as package:
            data = _manifest(package)
            total = sum(row["bytes"] for row in data["files"])
            if total>shutil.disk_usage(root).free:
                raise ValueError("目标磁盘可用空间不足")
            for rel in data["directories"]:
                (root/rel).mkdir(parents=True,exist_ok=True)
            done = 0
            def advance(size):
                nonlocal done
                done += size
                progress(row["path"],done,total)
            for row in data["files"]:
                with package.open("project/"+row["path"]) as src, (root/row["path"]).open("xb") as out:
                    size,h = _digest(src,out,cancelled,advance)
                if size!=row["bytes"] or h!=row["sha256"]:
                    raise ValueError(f"归档校验失败：{row['path']}")
        _step(cancelled)
        project = Project.open(root)
        if project.data["name"]!=data["name"]:
            raise ValueError("归档名称与工程配置不一致")
        return StagedProject(project,dest,tmp,data)
    except BaseException:
        tmp.cleanup()
        raise
