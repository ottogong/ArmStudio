"""桌码朝向是每个工程独立的安装参数。原始桌码约定和外部 v1 消息均以 8、9 边为基准。"""
import json

from .project import atomic_write


DEFAULT_EDGE = "8-9"
OPPOSITE_EDGE = "7-10"
EDGES = (DEFAULT_EDGE, OPPOSITE_EDGE)
DEPTH_MM = 300.


def _path(project):
    root = project.root.resolve()
    path = root / "vision" / "desk_base.json"
    if not path.resolve().is_relative_to(root):
        raise ValueError("桌码方向文件必须在工程目录内")
    return path


def read_edge(project):
    try:
        data = json.loads(_path(project).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return DEFAULT_EDGE
    if not isinstance(data, dict) or data.get("base_edge") not in EDGES:
        raise ValueError("请在视觉清洗里选择底座所在的桌码边")
    return data["base_edge"]


def save_edge(project, edge):
    if edge not in EDGES:
        raise ValueError("底座边只能是 8、9 或 7、10")
    atomic_write(_path(project), (json.dumps({"base_edge": edge}) + "\n").encode())


def edge_label(edge):
    return edge.replace("-", "、") + " 号"
