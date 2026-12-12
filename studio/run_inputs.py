"""Explicit binary inputs of a run. A recorded attachment contains exactly the bytes returned."""
from hashlib import sha256
from os import fspath
from pathlib import Path, PureWindowsPath
import re
from threading import Event, Thread

from .project import atomic_write, local_file
from .project_archive import _portable

MIB=1024*1024
FILE_LIMIT=16*MIB
TOTAL_LIMIT=128*MIB
VERSION_LIMIT=256
EVENT_LIMIT=4096
SCHEMA="armstudio.explicit-input/v1"


def name_of(value):
    try:
        value=fspath(value)
    except TypeError as exc:
        raise ValueError("read_input 需要工程内文件的相对路径") from exc
    if not isinstance(value,str):
        raise ValueError("工程输入路径须为文本")
    p=PureWindowsPath(value)
    if p.anchor or not p.parts or ".." in p.parts:
        raise ValueError("工程输入须为不含父级跳转的相对路径")
    name=_portable(p.as_posix())
    parts=[x.casefold() for x in p.parts]
    if (parts[0] in ("project.json","runs","checkpoints") or
            any(s in (".git",".venv","__pycache__") or s.endswith((".py",".pyw",".pyc",".pyo")) for s in parts)):
        raise ValueError(f"{name} 属于工程定义、运行记录、起点、源码或缓存的保留路径")
    return name


def model_paths(engine):
    return {n[len("source/"):].casefold() for n in getattr(engine,"_recording_files",{}) if n.startswith("source/")}


def _check(cancelled):
    if cancelled():
        raise InterruptedError("已取消工程输入读取")


def bounded_read(path,cancelled=lambda:False):
    _check(cancelled)
    with path.open("rb") as stream:
        if path.stat().st_size>FILE_LIMIT:
            raise ValueError(f"单份输入超过 {FILE_LIMIT//MIB} MiB：{path.name}")
        chunks=bytearray()
        while chunk:=stream.read(256*1024):
            _check(cancelled)
            chunks.extend(chunk)
            if len(chunks)>FILE_LIMIT:
                raise ValueError(f"单份输入超过 {FILE_LIMIT//MIB} MiB：{path.name}")
    return bytes(chunks)


def read_local(root,relative,protected,cancelled=lambda:False):
    name=name_of(relative)
    file=local_file(root,name)
    resolved=name_of(file.relative_to(root.resolve()).as_posix())
    if resolved.casefold()!=name.casefold():
        raise ValueError(f"请输入实际文件的工程内相对路径，不能经别名恢复：{name}")
    if resolved.casefold() in protected:
        raise ValueError(f"{name} 已由机器人模型归档管理，请另选独立输入文件")
    return resolved,bounded_read(file,cancelled)


def attachment(log,digest):
    if not isinstance(digest,str) or not re.fullmatch("[0-9a-f]{64}",digest):
        raise ValueError("输入附件 SHA-256 无效")
    root=Path(log).parent.resolve()
    dest=root/"inputs"/(digest+".bin")
    if not dest.resolve().is_relative_to(root):
        raise ValueError("输入附件目录指向记录目录之外")
    return dest


def check_row(row):
    if row.get("schema")!=SCHEMA or row.get("path")!=name_of(row.get("path")):
        raise ValueError("输入清单格式或相对路径无效")
    count=row.get("bytes")
    if type(count) is not int or not 0<=count<=FILE_LIMIT:
        raise ValueError("输入附件长度超出支持范围")


def read_version(log,row,cancelled=lambda:False):
    check_row(row)
    file=attachment(log,row["sha256"])
    if not file.is_file():
        raise ValueError(f"缺少输入附件 {row['path']}，请一并复制 runs/inputs")
    if file.stat().st_size!=row["bytes"]:
        raise ValueError(f"输入附件长度与记录不符：{row['path']}")
    raw=bounded_read(file,cancelled)
    if sha256(raw).hexdigest()!=row["sha256"]:
        raise ValueError(f"输入附件 SHA-256 与记录不符：{row['path']}")
    return raw


def store_bytes(log,digest,raw,cancelled=lambda:False):
    dest=attachment(log,digest)
    _check(cancelled)
    if not dest.is_file() or dest.stat().st_size!=len(raw) or bounded_read(dest,cancelled)!=raw:
        atomic_write(dest,raw)


class InputLedger:
    def __init__(self,session,log):
        self.root,self.log=session.project.root,log
        self.protected=model_paths(session.engine)
        self.versions=set()
        self.blobs=set()
        self.last={}
        self.total=self.events=0

    def read(self,relative,cancelled):
        name,raw=read_local(self.root,relative,self.protected,cancelled)
        digest=sha256(raw).hexdigest()
        key=name.casefold()
        if self.last.get(key)==digest:
            return raw,None
        if (self.events>=EVENT_LIMIT or
                ((key,digest) not in self.versions and len(self.versions)>=VERSION_LIMIT) or
                (digest not in self.blobs and self.total+len(raw)>TOTAL_LIMIT)):
            raise ValueError("本次运行的工程输入超过 128 MiB、256 个路径版本或 4096 次版本变化")
        if digest not in self.blobs:
            store_bytes(self.log,digest,raw,cancelled)
            self.blobs.add(digest)
            self.total+=len(raw)
        _check(cancelled)
        self.versions.add((key,digest))
        self.last[key]=digest
        self.events+=1
        return raw,dict(schema=SCHEMA,path=name,bytes=len(raw),sha256=digest)


class InputJob(Thread):
    """Use a worker for bounded local reads, hashing, and atomic attachment writes."""
    def __init__(self,ledger,path):
        super().__init__(name="ArmStudio project input",daemon=True)
        self.ledger,self.path=ledger,path
        self.cancel=Event()
        self.result=self.error=None

    def run(self):
        try:
            self.result=self.ledger.read(self.path,self.cancel.is_set)
        except Exception as exc:
            self.error=str(exc)


def restore(log,rows,stage,cancelled):
    first={}
    versions={}
    digests=set()
    total=0
    if len(rows)>EVENT_LIMIT:
        raise ValueError("运行输入清单条数超出范围")
    for row in rows:
        _check(cancelled)
        check_row(row)
        name=row["path"]
        key=name.casefold()
        digest=row["sha256"]
        if (key,digest) in versions:
            if versions[key,digest]!=row["bytes"]:
                raise ValueError(f"{name} 的同版输入长度不一致")
            continue
        if len(versions)>=VERSION_LIMIT:
            raise ValueError("过多输入路径版本")
        if digest not in digests:
            total+=row["bytes"]
            digests.add(digest)
        if total>TOTAL_LIMIT:
            raise ValueError("归档的工程输入超过 128 MiB")
        raw=read_version(log,row,cancelled)
        versions[key,digest]=len(raw)
        if key in first:
            continue
        file=stage/name
        if file.exists() or any(p.is_file() for p in file.parents if p.is_relative_to(stage)):
            raise ValueError(f"恢复输入 {name} 时与模型、源码或其他文件路径冲突")
        file.parent.mkdir(parents=True,exist_ok=True)
        with file.open("xb") as out:
            out.write(raw)
        first[key]=name
    notes=[]
    for key,name in first.items():
        count=sum(n==key for n,_ in versions)
        if count>1:
            notes.append(f"输入 {name} 有 {count} 个版本，已恢复首次读取的字节。其他版本可在输入清单中单独导出。")
    return list(first.values()),notes
