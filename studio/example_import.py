"""Copy a catalogued experiment into an existing project with an explicit, non-overwriting plan."""
from dataclasses import dataclass
import json
from math import radians
import os
from pathlib import Path, PureWindowsPath
from stat import FILE_ATTRIBUTE_REPARSE_POINT
from tempfile import NamedTemporaryFile

from PySide6.QtCore import QLockFile

from .project import Project
from .project_archive import _portable


ADD = "新增"
SAME = "已有相同内容，跳过复制"
CONFLICT = "同名内容不同，保留工程文件"


def _relative_file(root, relative):
    path = Path(_portable(relative))
    if len(path.parts)<2:
        raise ValueError(f"实验配套文件需要工程内的相对路径：{relative}")
    target=root
    for index,part in enumerate(path.parts):
        target=target/part
        try:
            info=target.lstat()
        except FileNotFoundError:
            continue
        if target.is_symlink() or getattr(info,"st_file_attributes",0)&FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"实验路径包含链接或目录联接：{target}")
        if index+1<len(path.parts) and not target.is_dir():
            raise ValueError(f"工程内已有同名文件占用了所需的目录：{target}")
    if target.exists() and not target.is_file():
        raise ValueError(f"工程内已有同名目录：{target}")
    return target


@dataclass(frozen=True)
class Entry:
    rel: str
    status: str
    content: bytes


@dataclass(frozen=True)
class ImportPlan:
    entries: tuple
    register: bool


def _personal_target(source,target,install):
    if target.root.is_relative_to(Path(install).resolve()/"examples") or target.root.is_relative_to(source.root):
        raise ValueError("请选择自己的工程副本。安装包内的示例模板供读取。")


def preview(source, target, script, requirements, session, install):
    _personal_target(source,target,install)
    if script not in source.data["scripts"] or PureWindowsPath(script).suffix.lower()!=".py":
        raise ValueError("模板没有登记此工程脚本")
    if requirements.get("v2_transmission"):
        session.transmission()  # Uses the compiled V2 drive identity, including for renamed projects.
    joints=session.joints() if requirements.get("joints") else {}
    for name,spec in requirements.get("joints",{}).items():
        joint=joints.get(name) or {}
        if joint.get("kind")!=spec["kind"] or joint.get("target") is None:
            kind="旋转" if spec["kind"]=="hinge" else "移动"
            raise ValueError(f"实验需要名为 {name} 的可控制{kind}关节。")
        if "range_deg" in spec:
            low,high=spec["range_deg"]
            if joint["minimum"]>radians(low)+1e-10 or joint["maximum"]<radians(high)-1e-10:
                raise ValueError(f"{name} 的控制范围须包含模板轨迹的 {low}° 至 {high}°。")
    missing_objects=set(requirements.get("objects",()))-{o["name"] for o in target.data["scene"]}
    if missing_objects:
        raise ValueError("实验需要场景物体："+"、".join(sorted(missing_objects)))
    if requirements.get("cameras"):
        missing=set(requirements["cameras"])-session.cameras().keys()
        if missing:
            raise ValueError("实验需要仿真相机："+"、".join(sorted(missing)))
    entries=[]
    for rel in (script,*requirements.get("inputs",())):
        raw=_relative_file(source.root,rel).read_bytes()
        dest=_relative_file(target.root,rel)
        if not dest.exists():
            status=ADD
        elif dest.stat().st_size==len(raw) and dest.read_bytes()==raw:
            status=SAME
        else:
            status=CONFLICT
        entries.append(Entry(rel,status,raw))
    registered={PureWindowsPath(s) for s in target.data["scripts"]}
    return ImportPlan(tuple(entries),entries[0].status!=CONFLICT and PureWindowsPath(script) not in registered)


def install_experiment(source,target,script,requirements,session,install,expected):
    """Recheck the displayed choices. Any newly occupied target fails without replacement."""
    # Check the destination before creating even the short-lived lock in it.
    _personal_target(source,target,install)
    lock=QLockFile(str(target.root/".armstudio-example-import.lock"))
    if not lock.tryLock(0):
        raise OSError("当前工程无法取得写锁，请检查目录权限或等待另一项示例导入完成。")
    try:
        if expected!=preview(source,target,script,requirements,session,install):
            raise ValueError("预览后实验文件发生变化，请重新查看文件清单。")
        _copy_files(target,script,expected)
    finally:
        lock.unlock()


def _copy_files(target,script,expected):
    # The manifest can also be edited outside the running desktop. Keep fresh unrelated fields.
    manifest=target.root/"project.json"
    if json.loads(manifest.read_bytes())["scripts"]!=target.data["scripts"]:
        raise ValueError("磁盘上的脚本清单已更新，请重新打开个人工程后再添加。")
    created=[]
    try:
        for entry in expected.entries:
            if entry.status!=ADD:
                continue
            dest=_relative_file(target.root,entry.rel)
            dest.parent.mkdir(parents=True,exist_ok=True)
            with NamedTemporaryFile(dir=dest.parent,delete=False) as stream:
                staged=Path(stream.name)
            try:
                staged.write_bytes(entry.content)
                if os.name=="nt":
                    staged.rename(dest)  # On Windows rename refuses an existing target.
                else:
                    os.link(staged,dest)
                created.append((dest,entry.content))
            finally:
                staged.unlink(missing_ok=True)
        if expected.register:
            data=json.loads(manifest.read_bytes())
            if data["scripts"]!=target.data["scripts"]:
                raise ValueError("复制期间脚本清单发生变化，请重新打开工程。")
            data["scripts"].append(script)
            Project(target.root,data).save()
            target.data["scripts"].append(script)
    except Exception:
        # A failed manifest save must not strand a half-installed experiment.
        for dest,content in reversed(created):
            if dest.is_file() and dest.read_bytes()==content:
                dest.unlink()
        raise
