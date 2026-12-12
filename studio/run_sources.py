"""保存实际执行的工程源码版本，用相对路径和原始字节的 SHA-256 连接运行记录。"""
from collections import OrderedDict
from codecs import BOM_UTF8, lookup
from hashlib import sha256
from io import BytesIO
from pathlib import Path, PurePosixPath
import re
import sys
import tokenize
from types import CodeType

from .project import atomic_write, local_file


FILE_LIMIT = 1024*1024
TOTAL_LIMIT = 4*FILE_LIMIT
MAX_FILES = 128


def decode(raw):
    encoding,_=tokenize.detect_encoding(BytesIO(raw).readline)
    return raw.decode(encoding)


def editor_bytes(text,original):
    """Honor a source's coding cookie, BOM and existing line ending convention on edits."""
    encoding,_=tokenize.detect_encoding(BytesIO(text.encode("utf8")).readline)
    if original:
        previous=decode(original)
        line_endings=re.findall(r"\r\n|\r|\n",previous)
        if line_endings:
            from collections import Counter
            text=text.replace("\n",Counter(line_endings).most_common(1)[0][0])
        if original.startswith(BOM_UTF8) and lookup(encoding).name=="utf-8":
            encoding="utf-8-sig"
    try:
        return text.encode(encoding)
    except UnicodeEncodeError as exc:
        raise ValueError(f"内容无法保存为 {encoding}，请调整字符或将文件头编码声明改为 utf-8") from exc


def _same_code(a,b):
    if a!=b or a.co_linetable!=b.co_linetable:
        return False
    return all(_same_code(x,y) for x,y in zip(a.co_consts,b.co_consts) if isinstance(x,CodeType))


class ExecutedSources:
    def __init__(self,local,send):
        self.local=local
        self.send=send
        self.candidates=OrderedDict()
        self.pending_bytes=0
        self.remaining=TOTAL_LIMIT
        self.versions={}
        self.sent=set()
        self.busy=False

    def _remember(self,path,source):
        previous=self.candidates.pop(path,None)
        if previous is not None:
            self.pending_bytes-=len(previous)
        if isinstance(source,bytes) and len(source)<=FILE_LIMIT:
            while self.pending_bytes+len(source)>TOTAL_LIMIT or len(self.candidates)>=MAX_FILES:
                _,discard=self.candidates.popitem(last=False)
                self.pending_bytes-=len(discard)
            self.candidates[path]=source
            self.pending_bytes+=len(source)

    def _raw(self,path):
        raw=self.candidates.pop(path,None)
        if raw is None:
            with open(path,"rb") as source:
                raw=source.read(FILE_LIMIT+1)
        else:
            self.pending_bytes-=len(raw)
        if len(raw)>FILE_LIMIT:
            raise ValueError("源文件超过 1 MiB")
        return raw

    def _emit(self,path,kind,raw=None,reason=None):
        digest=sha256(raw).hexdigest() if raw is not None else None
        if len(self.versions)>=MAX_FILES and path not in self.versions:
            return
        if digest and digest not in self.sent and len(raw)>self.remaining:
            digest,raw,kind,reason=None,None,"unavailable","本次源码记录已达 4 MiB"
        version=(kind,digest,reason)
        if self.versions.get(path)==version:
            return
        self.versions[path]=version
        if digest and digest not in self.sent:
            self.remaining-=len(raw)
            self.sent.add(digest)
        self.send(path,kind,raw,reason)

    def audit(self,event,args):
        if self.busy or event not in ("compile","exec"):
            return
        if event=="compile":
            source,filename=args
            path=self.local(filename)
            if path:
                self._remember(path,source)
            return
        code=args[0]
        if not isinstance(code,CodeType) or code.co_name!="<module>":
            return
        path=self.local(code.co_filename)
        if not path:
            return
        self.busy=True
        try:
            raw=self._raw(path)
            rebuilt=compile(raw,code.co_filename,"exec",dont_inherit=True,optimize=sys.flags.optimize)
            if not _same_code(rebuilt,code):
                raise ValueError("当前源文件与执行字节码或行号不符")
            self._emit(path,"executed",raw)
        except (OSError,ValueError,SyntaxError,UnicodeError,RecursionError) as exc:
            self._emit(path,"unavailable",reason=str(exc))
        finally:
            self.busy=False

    def syntax_error(self,error):
        if not isinstance(error,SyntaxError):
            return
        path=self.local(error.filename)
        if not path or path not in self.candidates:
            return
        raw=self._raw(path)
        self.busy=True
        try:
            compile(raw,error.filename,"exec",dont_inherit=True,optimize=sys.flags.optimize)
        except SyntaxError as reproduced:
            if (error.lineno,error.offset,error.msg)==(reproduced.lineno,reproduced.offset,reproduced.msg):
                self._emit(path,"syntax_error",raw)
        finally:
            self.busy=False


def _relative(name):
    if not isinstance(name,str) or "\\" in name or ":" in name:
        raise ValueError("源码路径必须在工程内")
    path=PurePosixPath(name)
    if (not path.parts or path.is_absolute() or ".." in path.parts
            or path.suffix.lower() not in (".py",".pyw") or path.as_posix()!=name):
        raise ValueError("源码路径必须是工程内的 Python 文件")
    return name


def attachment(log, digest):
    if not isinstance(digest,str) or not re.fullmatch("[0-9a-f]{64}",digest):
        raise ValueError("源码附件的 SHA-256 无效")
    return Path(log).parent/"sources"/(digest+".src")


def store(log, name, kind, raw, reason):
    row=dict(path=_relative(name),source_state=kind)
    if kind=="unavailable":
        return dict(row,reason=str(reason))
    if kind not in ("executed","syntax_error") or not isinstance(raw,bytes) or len(raw)>FILE_LIMIT:
        raise ValueError("源码附件类型或长度无效")
    digest=sha256(raw).hexdigest()
    file=attachment(log,digest)
    if not file.is_file() or file.stat().st_size!=len(raw) or file.read_bytes()!=raw:
        atomic_write(file,raw)
    return dict(row,sha256=digest,bytes=len(raw))


def read(log,row):
    _relative(row["path"])
    if row.get("source_state") not in ("executed","syntax_error"):
        raise ValueError(row.get("reason","缺少可验证源码"))
    file=attachment(log,row.get("sha256"))
    file=local_file(Path(log).parent,file.relative_to(Path(log).parent))
    if not 0<=row.get("bytes",-1)<=FILE_LIMIT or file.stat().st_size!=row["bytes"]:
        raise ValueError("源码附件长度不符")
    raw=file.read_bytes()
    if sha256(raw).hexdigest()!=row["sha256"]:
        raise ValueError("源码附件的 SHA-256 校验失败")
    return raw
