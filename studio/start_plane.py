"""个人起始工程。与教学模板和“新建实验”中的空工程相互独立。"""
from pathlib import Path
from tempfile import TemporaryDirectory

from .example_workspace import INSTALL, ensure_example_workspace
from .project import Project, atomic_write
from .scene import make_object


# 格式仍需一个可挂接连杆的根与末端参考点。二者都没有几何体或碰撞面。
_ORIGIN = b"""<mujoco model="workplane">
  <compiler angle="radian"/>
  <worldbody><body name="base"><site name="tip" pos="0 0 0" size=".001" rgba="0 0 0 0"/></body></worldbody>
</mujoco>
"""


def desktop_project(profile, source=None):
    """显式路径仍沿用示例个人副本。只在首次普通启动时生成工作平面。"""
    if source is not None:
        return Project.open(ensure_example_workspace(source, profile))
    folder = (Path(profile) / "workplanes" / "工作平面").resolve()
    if folder.is_relative_to(INSTALL):
        raise ValueError("工作平面须放在安装目录以外，请将 ARMSTUDIO_SETTINGS_DIR 指向个人可写目录")
    if folder.exists():
        return Project.open(folder)
    folder.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder.parent) as tmp:
        plane = Project.create(Path(tmp) / folder.name)
        table = make_object("table", "table")
        table.update(pos=[0., .10, -.01], size=[.80, .60, .02],
                     rgba=[.50, .55, .60, 1.], workplane_grid=True)
        plane.data["scene"] = [table]
        atomic_write(plane.root / plane.data["robot"], _ORIGIN)
        plane.save()
        try:
            plane.root.rename(folder)
        except OSError:
            # 并发首启时只使用另一窗口已完整创建的工程。
            if not (folder / "project.json").is_file():
                raise
    return Project.open(folder)
