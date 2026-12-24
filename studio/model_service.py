"""模型、坐标系和场景编辑。输入只接受普通值和资源路径，不保留对话框。"""
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
import xml.etree.ElementTree as ET

from . import robot, scene


def _numbers(values, key, n):
    raw = values[key]
    if isinstance(raw, str):
        raw = raw.replace(",", " ").replace("，", " ").split()
    elif not isinstance(raw, (tuple, list)):
        raw = [raw]
    try:
        numbers = [float(x) for x in raw if not isinstance(x, bool)]
        if len(raw) == len(numbers) == n and all(map(isfinite, numbers)):
            return numbers if n > 1 else numbers[0]
    except (TypeError, ValueError, OverflowError):
        pass
    raise ValueError(f"{key} 需要 {n} 个有限数值")


def binding_conflicts(project, description, model_xml):
    links = {b.get("name") for b in model_xml.findall(".//worldbody//body")}
    types = {j.get("name"): j.get("type", "hinge") for j in model_xml.findall(".//body/joint")}
    old_types = {j["name"]: j["kind"] for j in description["joints"]}
    conflicts = {}
    for camera in project.data.get("cameras", []):
        mount = camera.get("mount", "world")
        if mount != "world" and mount not in links:
            conflicts[("cameras", camera["name"])] = f"缺少连杆 {mount}"
    for sensor in project.data.get("sensors", []):
        joint = sensor["joint"]
        if joint not in types:
            conflicts[("sensors", sensor["name"])] = f"缺少关节 {joint}"
        elif types[joint] != old_types[joint]:
            conflicts[("sensors", sensor["name"])] = (
                f"{joint} 类型改变（{old_types[joint]} → {types[joint]}），测量单位已改变")
    return conflicts


@dataclass
class RobotImport:
    path: Path
    source: ET.Element
    notes: list
    conflicts: dict

    @classmethod
    def prepare(cls, project, path, options=None):
        source, notes = robot.load_description(path, options)
        conflicts = binding_conflicts(project, robot.describe(project), source)
        return cls(Path(path), source, notes, conflicts)

    def install(self, project, *, approved=()):
        if set(approved) != self.conflicts.keys():
            raise ValueError("请先确认需要移除的仪器绑定")
        previous = robot.describe(project)
        robot.import_robot(project, self.path, prepared=self.source)
        installed = ET.fromstring(robot.read_robot(project))
        if binding_conflicts(project, previous, installed) != self.conflicts:
            raise ValueError("模型在核对绑定后发生变化，请重新选择文件")
        for field in ("cameras", "sensors"):
            if field in project.data:
                project.data[field] = [d for d in project.data[field] if (field, d["name"]) not in self.conflicts]


class ModelService:
    """以 ProjectService.change 为事务边界。所有方法只作用于传入的工程副本。"""
    @staticmethod
    def apply(project, kind, name, values):
        def vec(key, n=3):
            return _numbers(values, key, n)

        if kind == "joint":
            robot.set_joint(project, name, vec("pos"), vec("axis"), vec("range", 2), vec("ref", 1))
        elif kind == "link":
            robot.update_link(project, name, values["parent"], vec("pos"))
        elif kind == "base":
            project.data["base"].update(pos=vec("pos"), euler=vec("euler"))
        elif kind == "scene":
            obj = next((x for x in project.data["scene"] if x["name"] == name), None)
            if obj is None:
                raise ValueError(f"找不到场景物体 {name}")
            sizes = dict(pos=3, euler=3, size=3, rgba=4, friction=1, mass=1)
            if not values or set(values)-sizes.keys():
                raise ValueError("未指定有效物体属性")
            obj.update({key: vec(key, sizes[key]) for key in values})
        else:
            raise ValueError(f"不支持的属性类型 {kind}")

    @staticmethod
    def add_link(project, values):
        robot.add_link(project, values["name"], values["parent"], values["kind"],
                       _numbers(values, "pos", 3), _numbers(values, "axis", 3),
                       _numbers(values, "range", 2), _numbers(values, "ref", 1))

    @staticmethod
    def add_mesh(project, path, values):
        robot.import_mesh(project, path, values["link"], values["unit"],
                          _numbers(values, "pos", 3), _numbers(values, "euler", 3))

    @staticmethod
    def set_tip(project, values):
        robot.set_tip(project, values["link"], _numbers(values, "pos", 3))

    @staticmethod
    def add_object(project, name, kind):
        project.data["scene"].append(scene.make_object(name, kind))

    @staticmethod
    def remove_object(project, name):
        objects = project.data["scene"]
        if not any(obj["name"] == name for obj in objects):
            raise ValueError(f"找不到场景物体 {name}")
        project.data["scene"] = [obj for obj in objects if obj["name"] != name]
