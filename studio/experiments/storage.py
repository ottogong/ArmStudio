"""独立实验快照。创建时发布完整目录，运行时只有父调度器能写入结果。"""
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
from tempfile import TemporaryDirectory
from uuid import uuid4

from .. import __version__
from ..example_workspace import settings_directory
from ..project import Project, atomic_write
from .cases import encoded, integer, jobs, workload

SCHEMA = "armstudio.experiment/1"
MiB = 1024**2
RESULTS = "results.jsonl"
CONFIG = "experiment.json"
FIELDS = ("name","count","seed","seeds","parameters","repeats","workers","timeout","metrics",
          "warmup","memory_mb","disk_mb","save_success")


def default_directory():
    return settings_directory() / "experiments"


def environment():
    info = dict(python=platform.python_version(), os=platform.platform(), cpu=platform.processor(),
                cpu_count=os.cpu_count(), machine=platform.machine())
    for package in ("mujoco", "numpy"):
        try:
            info[package] = version(package)
        except PackageNotFoundError:
            info[package] = None
    return info


def resource(root, name):
    root = Path(root).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError("实验资源超出快照目录")
    return path


def load(root):
    data = json.loads((Path(root)/CONFIG).read_bytes())
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError("未知实验目录格式")
    for item in [data["script"], *data["algorithms"].values(), data["project"]]:
        if item:
            resource(root, item)
    return data


def _save(root, data):
    atomic_write(Path(root)/CONFIG, encoded(data))


def patch_meta(root, **changes):
    meta = load(root)
    meta.update(changes)
    _save(root, meta)
    return meta


def history(directory=None):
    parent = Path(directory or default_directory())
    rows = []
    for path in parent.glob("*/"+CONFIG):
        if path.parent.name.startswith("."):
            continue
        try:
            rows.append((load(path.parent)["created"], path.parent))
        except (KeyError, TypeError, ValueError, OSError):
            continue
    return [p for _, p in sorted(rows, reverse=True)]


def _digest(path):
    with path.open("rb") as fh:
        from hashlib import file_digest
        return file_digest(fh, "sha256").hexdigest()


def _snapshot(project, scripts, stage, limit):
    size = 0
    digests = {}
    folders = {}

    def add(file, name):
        nonlocal size
        if file.is_symlink() or file.is_junction() or not file.is_file():
            raise ValueError(f"不能快照链接或特殊文件 {file.name}")
        size += file.stat().st_size
        if size > limit:
            raise ValueError("工程与脚本快照超过磁盘预算")
        dst = stage / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, dst)
        digests[name.as_posix()] = _digest(dst)

    def walk(parent, target, code=False):
        for child in sorted(parent.iterdir()):
            if child.name in {"__pycache__", ".git", ".venv", ".idea", ".vscode"}:
                continue
            if child.is_symlink() or child.is_junction():
                raise ValueError(f"请在快照前移除链接 {child.name}")
            if child.is_dir():
                if child.name in {"runs","checkpoints","experiments"} and not code:
                    continue
                if not code or (child/"__init__.py").is_file():
                    walk(child, target/child.name, code)
            elif not code or child.suffix.lower()==".py":
                add(child, target/child.name)

    model = None
    if project:
        project = Project.open(project)
        walk(project.root, Path("project"))
        (stage/"project"/"scripts").mkdir(exist_ok=True)
        frozen = Project.open(stage/"project")
        model = dict(name=frozen.data.get("name"), robot=frozen.data["robot"],
                     format_version=frozen.data["format_version"], timestep=frozen.data["timestep"],
                     sha256=digests["project/project.json"])

    locations = []
    for file in scripts:
        file = Path(file).resolve(strict=True)
        if file.suffix.lower() != ".py" or not file.is_file():
            raise ValueError("请选择 Python 脚本文件")
        if file.parent not in folders:
            folder = folders[file.parent] = Path("scripts") / str(len(folders))
            walk(file.parent, folder, True)
        locations.append((folders[file.parent]/file.name).as_posix())
    return model, locations, size, digests


def verify(root):
    """验证已快照的文件。不会执行实验代码。"""
    meta = load(root)
    root = Path(root).resolve()
    pending = [root/"scripts", root/"project"]
    while pending:
        path = pending.pop()
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"实验快照中存在链接 {path.name}")
        if path.is_dir():
            pending.extend(path.iterdir())
        elif path.exists() and path.relative_to(root).as_posix() not in meta["files"]:
            raise ValueError(f"实验快照中存在额外文件 {path.name}")
    for name, digest in meta["files"].items():
        if _digest(resource(root, name)) != digest:
            raise ValueError(f"实验快照已改变 {name}")
    return meta


def create(directory=None, *, name=None, script, project=None, algorithms=None, count=10, seed=None,
           seeds=None, parameters=None, repeats=1, workers=0, timeout=30., metrics=None, warmup=0,
           memory_mb=768, disk_mb=512, save_success=False, _fixed=None, _source=None):
    """仅创建配置和快照，返回实验目录。directory 是存放各次实验的父目录。"""
    script = Path(script).expanduser().resolve(strict=True)
    name = name or script.stem
    if not isinstance(name, str) or not name.strip() or len(name) > 250:
        raise ValueError("请设置 1–250 字的实验名")
    if not algorithms:
        algorithms = {script.stem:script}
    if not isinstance(algorithms, dict) or not all(isinstance(k,str) and k.strip() for k in algorithms):
        raise ValueError("algorithms 需要算法名与脚本路径字典")
    if not isinstance(metrics or [], (tuple,list)) or not all(isinstance(k,str) for k in metrics or []):
        raise ValueError("metrics 需要指标名列表")
    if type(save_success) is not bool:
        raise ValueError("save_success 需要布尔值")
    total = workload(count=count, algorithms=algorithms, parameters=parameters, repeats=repeats)
    if _fixed is not None:
        total = integer("回归案例数",len(_fixed))
    integer("warmup",warmup,0,100)
    integer("memory_mb",memory_mb,128,65536)
    integer("disk_mb",disk_mb,1,1048576)
    integer("workers",workers,0,32)
    if not workers:
        from .engine import recommend_workers
        workers = min(total, recommend_workers())
    if type(timeout) not in (float,int) or not .01 <= timeout <= 86400:
        raise ValueError("超时时间应为 0.01–86400 秒")
    seed = secrets.randbits(32) if seed is None else integer("seed",seed,0,2**32-1)
    if seeds is not None and not isinstance(seeds,dict):
        raise ValueError("seeds 需要从 1 开始编号的种子字典")
    overrides = {}
    for key, value in (seeds or {}).items():
        if not str(key).isascii() or not str(key).isdigit():
            raise ValueError("案例编号必须是正整数")
        index = str(integer("case",int(key),1,count))
        if index in overrides:
            raise ValueError("重复的案例编号")
        overrides[index] = integer("seed",value,0,2**32-1)
    parent = Path(directory or default_directory()).expanduser().resolve()
    if project:
        source = Path(project).resolve(strict=True)
        if source.is_file():
            source = source.parent
        if parent.is_relative_to(source):
            raise ValueError("实验输出目录不能在原工程内")
    parent.mkdir(parents=True, exist_ok=True)
    key = uuid4().hex
    dest = parent/key
    with TemporaryDirectory(prefix=".experiment-", dir=parent) as staging:
        stage = Path(staging)/key
        stage.mkdir()
        model, paths, size, files = _snapshot(project, [script,*algorithms.values()], stage, disk_mb*MiB)
        meta = dict(schema=SCHEMA, id=key, name=name, created=datetime.now(timezone.utc).isoformat(),
                    version=__version__, environment=environment(), project="project" if model else None,
                    model=model, script=paths[0], algorithms=dict(zip(algorithms,paths[1:])),
                    count=count, seed=seed, seeds=overrides, parameters=parameters or {}, repeats=repeats,
                    workers=workers, timeout=timeout, warmup=warmup, memory_mb=memory_mb, disk_mb=disk_mb,
                    save_success=save_success, metrics=list(metrics or []), total=total, files=files,
                    snapshot_bytes=size, status="ready", elapsed_s=0., completed=0, source_id=_source)
        if _fixed is not None:
            meta["fixed"] = _fixed
        meta["algorithm_versions"] = {k:files[v] for k,v in meta["algorithms"].items()}
        (stage/RESULTS).touch()
        meta["snapshot_bytes"] += len(encoded(meta)) + 1024
        if meta["snapshot_bytes"] > disk_mb*MiB:
            raise ValueError("配置和快照超过磁盘预算")
        _save(stage, meta)
        stage.rename(dest)
    return dest


def results(root):
    """边写边读时只返回以换行符结束的完整行。"""
    with (Path(root)/RESULTS).open("rb") as fh:
        for line in fh:
            if line.endswith(b"\n"):
                yield json.loads(line)


def recover(root):
    """写锁由调度器持有。只截去最后一条未提交的半行。"""
    with (Path(root)/RESULTS).open("rb+") as fh:
        while line := fh.readline():
            if not line.endswith(b"\n"):
                fh.truncate(fh.tell()-len(line))
                break


def append(root, row, meta=None):
    path = Path(root)/RESULTS
    line = encoded(row)+b"\n"
    if len(line) > 8*MiB:
        raise OSError("单行结果超过 8 MiB")
    if meta is None:
        meta = load(root)
    if path.stat().st_size + len(line) + meta["snapshot_bytes"] > meta["disk_mb"]*MiB:
        raise OSError("实验磁盘预算不足，已保留完整结果")
    with path.open("ab") as fh:
        fh.write(line)


def annotations(root):
    path = Path(root)/"annotations.json"
    return json.loads(path.read_bytes()) if path.is_file() else {}


def annotate(root, key, *, tags=(), note="", favorite=False, regression=False):
    previous = annotations(root)
    if isinstance(tags, str):
        tags = tags.split(",")
    previous[key] = dict(tags=list(dict.fromkeys(t.strip() for t in tags if t.strip())),
                         note=str(note), favorite=bool(favorite), regression=bool(regression))
    atomic_write(Path(root)/"annotations.json", encoded(previous))
    return previous[key]


def _clone(root, directory, overrides, rows=None, script=None):
    root = Path(root).resolve()
    meta = verify(root)
    config = {k:meta[k] for k in FIELDS}
    config["project"] = root/meta["project"] if meta["project"] else None
    config["script"] = root/meta["script"]
    config["algorithms"] = {k:root/v for k,v in meta["algorithms"].items()}
    config["_source"] = meta["id"]
    if rows is not None:
        if not rows:
            raise ValueError("请先将案例加入回归集")
        config["_fixed"] = [{k:row[k] for k in ("key","case_id","seed","algorithm","params","repeat","inputs")}
                            for row in rows]
        for job, row in zip(config["_fixed"], rows):
            if not row.get("inputs_ready", True):
                job["inputs"] = None
        config["algorithms"] = {k:script or path for k,path in config["algorithms"].items()
                                if k in {row["algorithm"] for row in rows}}
        config["name"] = meta["name"][:200]+(" · 回归" if len(rows)>1 else " · 复现 "+rows[0]["case_id"])
        config["workers"] = min(len(rows), meta["workers"])
    elif meta.get("fixed") and preserves_fixed(meta, overrides):
        config["_fixed"] = meta["fixed"]
    if "script" in overrides and "algorithms" not in overrides:
        config["algorithms"] = {k:overrides["script"] if v == config["script"] else v
                                for k,v in config["algorithms"].items()}
    config.update(overrides)
    return create(directory or root.parent, **config)


def preserves_fixed(meta, overrides):
    """配置编辑器会提交所有字段。只变更文件路径或运行资源仍保留回归集。"""
    if not meta.get("fixed"):
        return False
    if any(k in overrides and overrides[k] != meta[k] for k in ("count","seed","parameters","repeats")):
        return False
    if "seeds" in overrides and {str(k):v for k,v in (overrides["seeds"] or {}).items()} != meta["seeds"]:
        return False
    return set(overrides.get("algorithms",meta["algorithms"]) or {}) == set(meta["algorithms"])


def copy_config(root, directory=None, **overrides):
    return _clone(root, directory, overrides)


def replay(root, row, *, script=None, directory=None):
    """按行、行键或无歧义的案例编号，创建冻结输入的独立复现实验。"""
    if isinstance(row, (str,int)):
        selector = str(row)
        matches = [r for r in results(root) if r["key"]==selector or r["case_id"]==selector.zfill(5)]
        if len(matches)!=1:
            raise ValueError("该案例不存在或有多个算法、参数组合，请提供完整结果键 key")
        row = matches[0]
    return _clone(root, directory, {}, [row], script)


def regression(root, *, script=None, directory=None):
    marks = annotations(root)
    rows = [r for r in results(root) if marks.get(r["key"],{}).get("regression")]
    return _clone(root, directory, {}, rows, script)
