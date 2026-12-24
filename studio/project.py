"""Versioned, portable project directories."""
from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import stat
from tempfile import TemporaryDirectory
from uuid import uuid4

from .scene import default_scene, validate_scene, vector


def atomic_write(path, content, *, overwrite=True):
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not overwrite and path.exists():
            raise FileExistsError(f"目标已存在，请使用其他文件名 · {path}")
        # Windows 上 tempfile 可能将拒绝创建文件误判为文件名已存在。
        while True:
            tmp = path.parent / (".armstudio-" + uuid4().hex + ".tmp")
            try:
                fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
            except FileExistsError:
                continue
            break
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(content)
            if overwrite:
                os.replace(tmp, path)
            elif os.name=="nt":
                os.rename(tmp, path)
            else:
                os.link(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    except PermissionError as exc:
        raise PermissionError(exc.errno, "无法写入，请检查写权限或文件是否被占用", str(path)) from exc


def copy_editable_tree(source,destination,**options):
    """The new personal copy can be edited even when the template was installed read-only."""
    shutil.copytree(source,destination,**options)
    # copytree also applies copystat to directories when its file copier is copyfile.
    # POSIX may require write access to a moved directory to update its '..' entry.
    for root,dirs,files in os.walk(destination):
        folder=Path(root)
        mode=folder.stat().st_mode
        owner=stat.S_IRUSR|stat.S_IWUSR|stat.S_IXUSR
        if mode & owner!=owner:
            folder.chmod(mode|owner)
        for name in files:
            p=folder/name
            mode=p.stat().st_mode
            owner=stat.S_IRUSR|stat.S_IWUSR
            if mode & owner!=owner:
                p.chmod(mode|owner)


def local_file(root, rel):
    rel = Path(rel)
    if rel.is_absolute() or rel.drive or not (root / rel).resolve().is_relative_to(root.resolve()):
        raise ValueError(f'项目资源须使用项目内相对路径：{rel}')
    path = (root / rel).resolve()
    if not path.is_file():
        raise FileNotFoundError(f'缺少资源 {rel}，请将文件补回 {path} 或修正引用。')
    return path


EMPTY_XML = """<mujoco model="new_robot">
  <compiler angle="radian"/>
  <worldbody><body name="base">
    <geom name="base_mount" type="cylinder" size=".022 .01" pos="0 0 .01" rgba=".25 .40 .45 1"/>
    <site name="tip" pos="0 0 .025" size=".003"/>
  </body></worldbody>
</mujoco>
"""


@dataclass
class Project:
    root: Path
    data: dict

    @classmethod
    def create(cls, folder):
        root = Path(folder).resolve()
        if root.exists() and any(root.iterdir()):
            raise ValueError(f'请选择空目录或新目录：{root}')
        root.mkdir(parents=True, exist_ok=True)
        data = dict(format_version=1, name=root.name, units=dict(length='m', angle='rad', mass='kg'),
                    coordinates='右手系，Z 向上。场景姿态为局部 XYZ 欧拉角。',
                    robot='robot/robot.xml', tip='tip', base=dict(pos=[0,0,0], euler=[0,0,0]),
                    scene=default_scene(), timestep=.002, scripts=[],
                    physics_source='场景质量、摩擦及驱动参数为仿真估计，待实物标定')
        obj = cls(root, data)
        atomic_write(root / data['robot'], EMPTY_XML.encode())
        (root / 'scripts').mkdir()
        obj.save()
        return obj

    @classmethod
    def open(cls, file):
        file = Path(file).resolve()
        if file.is_dir():
            file /= 'project.json'
        if file.name != 'project.json':
            raise ValueError('请选择项目目录中的 project.json')
        p = cls(file.parent, json.loads(file.read_text(encoding='utf-8-sig')))
        p.validate()
        return p

    def validate(self):
        d = self.data
        if not isinstance(d,dict):
            raise ValueError('project.json 顶层须为包含工程字段的 JSON 对象')
        if d.get('format_version') != 1:
            raise ValueError(f"不支持的项目版本 {d.get('format_version')}，首版支持 1")
        missing = [k for k in ('units','timestep','base','scene','robot','tip','scripts') if k not in d]
        if missing:
            raise ValueError('project.json 缺少工程字段：'+'、'.join(missing))
        if d['units'] != dict(length='m', angle='rad', mass='kg'):
            raise ValueError('项目单位须为 m、rad、kg')
        if type(d["timestep"]) not in (float, int) or not 0 < d["timestep"] <= .05:
            raise ValueError('固定步长须在 (0,0.05] 秒')
        for field in ('pos', 'euler'):
            if not vector(d['base'][field], 3):
                raise ValueError(f'底座 {field} 需要三个有限数值')
        validate_scene(d['scene'])
        robot_file = local_file(self.root, d['robot'])
        from .robot import asset_files, validate_definition
        validate_definition(robot_file, d['tip'])
        if 'sensors' in d or 'cameras' in d:
            from .instruments import instrument_config
            instrument_config(self)
        for asset in asset_files(robot_file):
            local_file(self.root, os.path.relpath(asset, self.root))
        from .simulation import validate_robot_xml
        validate_robot_xml(robot_file)
        for script in d['scripts']:
            local_file(self.root, script)

    def save(self):
        self.validate()
        atomic_write(self.root / 'project.json',
                     (json.dumps(self.data, indent=2, ensure_ascii=False, allow_nan=False)+'\n').encode('utf8'))

    def save_as(self, folder, *, prepare=None):
        self.validate()
        dest = Path(folder).resolve()
        if dest == self.root or dest.is_relative_to(self.root) or self.root.is_relative_to(dest):
            raise ValueError('另存目录与当前项目目录须互不包含')
        if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
            raise ValueError('另存为需要空目录')
        # Scripts may use sibling modules and data. Retain user-created project files too.
        dest.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=dest.parent) as tmp:
            stage = Path(tmp) / 'project'
            copy_editable_tree(self.root, stage, ignore=shutil.ignore_patterns('__pycache__', '.git', '.venv'))
            clone = Project(stage, deepcopy(self.data))
            if not clone.data["scripts"] and not (stage/"scripts").exists():
                (stage/"scripts").mkdir()
            if prepare is not None:
                prepare(clone)
            clone.save()
            if dest.exists():
                dest.rmdir()
            stage.rename(dest)
        return Project.open(dest)


def merge_refs(known, local, disk):
    if local == known:
        return list(disk)
    if disk == known:
        return list(local)
    merged = [p for p in disk if p not in known or p in local]
    merged.extend(p for p in local if p not in known and p not in merged)
    return merged


def save_checked(project, known):
    """先合并脚本登记并拒绝跨窗口覆盖，再在发布前核对原清单字节。"""
    manifest = project.root / "project.json"
    original = manifest.read_bytes()
    disk = json.loads(original)
    missing = object()
    changed = [k for k in (known.keys() | disk.keys()) - {"scripts"}
               if disk.get(k,missing) != known.get(k,missing)
               and disk.get(k,missing) != project.data.get(k,missing)]
    if changed:
        raise ValueError("另一窗口已修改工程字段 " + "、".join(sorted(changed)) + "。请重新打开工程后再保存。")
    merged = merge_refs(known["scripts"], project.data["scripts"], disk["scripts"])
    _save_manifest(project.root, {**project.data, "scripts": merged}, original)
    project.data["scripts"] = merged


def _save_manifest(root, data, expected):
    Project(root, data).validate()
    path = root / "project.json"
    if path.read_bytes() != expected:
        raise ValueError("保存期间工程清单又被修改，请重试。")
    atomic_write(path, (json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False)+"\n").encode())
