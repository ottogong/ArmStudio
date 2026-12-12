"""为每个用户保留可继续工作的内置示例，安装目录仅用于读取模板。"""
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from .project import Project,copy_editable_tree


INSTALL = Path(__file__).resolve().parents[1]


def settings_directory():
    override = os.environ.get("ARMSTUDIO_SETTINGS_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if os.name=="nt":
        import ctypes as ct
        from uuid import UUID
        # Same per-user Local AppData known folder as Qt GenericDataLocation, including redirection.
        folder_id=ct.create_string_buffer(UUID("F1B32785-6FBA-4FCF-9D55-7B8E7F157091").bytes_le)
        path=ct.c_wchar_p()
        hr=ct.windll.shell32.SHGetKnownFolderPath(ct.byref(folder_id),0x4000,None,ct.byref(path))
        if hr<0:
            raise OSError(f"无法查询 Windows 个人数据目录 (0x{hr & 0xffffffff:08x})，可指定 ARMSTUDIO_SETTINGS_DIR")
        try:
            base=Path(path.value)
        finally:
            ct.windll.ole32.CoTaskMemFree(ct.cast(path,ct.c_void_p))
    elif sys.platform=="darwin":
        base=Path.home()/"Library/Application Support"
    else:
        base=Path(os.environ.get("XDG_DATA_HOME",""))
        if not base.is_absolute():
            base=Path.home()/".local/share"
    return base/"ArmStudio"


def manifest(path):
    path = Path(path).expanduser().resolve()
    return path/"project.json" if path.is_dir() else path


def template_files(install=None):
    root = Path(install or INSTALL).resolve()
    base = root/"examples"
    files = {base/"bench/project.json"}
    try:
        catalog = json.loads((root/"assets/examples/catalog.json").read_text("utf-8-sig"))
        for item in catalog["examples"]:
            path = (root/item["project"]).resolve()
            if path.name=="project.json" and path.is_relative_to(base):
                files.add(path)
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return files


def bundled_template(path, *, install=None):
    source = manifest(path)
    return source if source in template_files(install) else None


def workspace_file(template, profile=None, *, install=None):
    relative = template.relative_to(Path(install or INSTALL).resolve()/"examples")
    return Path(profile or settings_directory()).resolve()/"example-projects"/relative


def copy_template(source, dest, *, prepare=None):
    """仅复制示例初始内容，写入新目录时继承用户权限。"""
    source, dest = manifest(source).parent, Path(dest).resolve()
    if dest.is_relative_to(source) or source.is_relative_to(dest):
        raise ValueError("目标目录与示例模板目录须互不包含")
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise ValueError(f"目标须为空目录：{dest}")
    dest.parent.mkdir(parents=True,exist_ok=True)
    def exclude(directory, names):
        ignored = {"__pycache__", ".venv", ".git"}
        if Path(directory)==source:
            ignored.update(("runs","recordings","experiments"))
        return ignored.intersection(names)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp)/"project"
        copy_editable_tree(source,stage,ignore=exclude,copy_function=shutil.copyfile)
        clone = Project.open(stage)
        if not clone.data["scripts"] and not (stage/"scripts").exists():
            (stage/"scripts").mkdir()
        if prepare:
            prepare(clone)
            clone.save()
        if dest.exists():
            dest.rmdir()
        stage.rename(dest)
    return Project.open(dest)


def ensure_example_workspace(path, profile=None, *, install=None):
    source = manifest(path)
    if bundled_template(source,install=install) is None:
        return source
    result = workspace_file(source,profile,install=install).resolve()
    if result.is_relative_to(Path(install or INSTALL).resolve()):
        raise ValueError("个人示例目录位于安装目录内，请将 ARMSTUDIO_SETTINGS_DIR 指向个人可写目录")
    if result.is_file():
        return result
    try:
        copy_template(source,result.parent)
    except (OSError, ValueError):
        # 两个窗口首次启动同一示例时，仅一个完整的已校验目录会胜出。
        if not result.is_file():
            raise
    return result
