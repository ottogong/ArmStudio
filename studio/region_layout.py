"""可移植的区域树。叶子是注册键，分支只保存方向、比例与两棵子树。"""
import json
from math import isfinite
from .project import atomic_write


PRESETS = {
    "标准布局": ["H", .18, "tree", ["H", .74, "view", "right"]],
    "单一视图": "view",
    "并排视图": ["H", .5, "view", "camera"],
    "双视图与数据": ["H", .655, "view", ["V", .54, "camera", ["V", .44, "joints", "objects"]]],
    "数据观察": ["H", .66, "view", ["V", .52, "objects", "joints"]],
    "脚本调试": ["H", .2, "tree", ["V", .68, "view", "log"]],
    "场景与路径试算": ["H", .42, "view", "planning"],
    "场景与虚拟仪器": ["H", .45, "view", "instruments"],
    "视觉清洗与场景": ["H", .64, "desk_cv", "view"],
    "实机控制": ["H", .29, "hardware", ["H", .45, "hardware_motion", "view"]],
    "关节实测": ["H", .235, "hardware", ["H", .39, "hardware_motion", "hardware_feedback"]],
    "运动与反馈": ["H", .48, "hardware_profile", "hardware_feedback"],
    "批量实验": "experiments",
    "传动与控制实验室": "drive_lab",
    "Python 工程工具": "python_tools",
}
DEFAULT = next(iter(PRESETS.values()))
LIMIT = 16


def validate(tree, panels):
    """拒绝重复的独占面板、未知内容和损坏结构，先检查再更换可见布局。"""
    seen = set()
    count = 0

    def visit(node, depth):
        nonlocal count
        if depth > LIMIT:
            raise ValueError("区域嵌套过深")
        if isinstance(node, str):
            count += 1
            if count > LIMIT:
                raise ValueError(f"一个布局最多容纳 {LIMIT} 个区域")
            if node not in panels:
                raise ValueError(f"没有注册区域类型 {node[:40]}")
            if panels[node].shared and node in seen:
                raise ValueError("布局中重复使用了独占面板")
            seen.add(node)
            return
        if not isinstance(node, list) or len(node) != 4 or node[0] not in ("H", "V"):
            raise ValueError("分区结构无效")
        ratio = node[1]
        if type(ratio) not in (int, float) or not 0 < ratio < 1 or not isfinite(ratio):
            raise ValueError("分区比例无效")
        visit(node[2], depth + 1)
        visit(node[3], depth + 1)

    visit(tree, 1)
    return tree


class LayoutStore:
    """每个用户单独保存布局，不把机位、项目或设备状态写入布局文件。"""
    def __init__(self, directory):
        self.path = directory / "region-layouts.json"
        self.saved = {}
        self.active = ""
        self.warning = ""
        try:
            if self.path.stat().st_size > 1024 * 1024:
                raise ValueError
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict) or data.get("version") != 1:
                raise ValueError
            saved, active = data["layouts"], data["active"]
            if (not isinstance(saved, dict) or not isinstance(active, str) or
                    any(not k.strip() or len(k) > 40 or k in PRESETS for k in saved)):
                raise ValueError
            self.saved, self.active = saved, active
        except FileNotFoundError:
            pass
        except (ValueError, OSError, KeyError, RecursionError):
            self.warning = "无法读取个人布局，已使用标准布局。原设置文件未改动。"

    def initial(self, panels):
        if self.active in self.saved:
            try:
                return validate(self.saved[self.active], panels)
            except ValueError as exc:
                self.warning = f"已回到标准布局 · {exc}"
        return DEFAULT

    def _write(self, saved, active):
        data = dict(version=1, active=active, layouts=saved)
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode()
        if len(raw) > 1024 * 1024:
            raise ValueError("保存的布局过多，请先移除不再使用的布局")
        atomic_write(self.path, raw)
        self.saved, self.active = saved, active

    def save(self, name, tree, panels):
        if not name.strip() or len(name) > 40 or name in PRESETS:
            raise ValueError("请使用 1 至 40 个字符，避开内置布局名称")
        self._write({**self.saved, name: validate(tree, panels)}, name)

    def remove(self, name):
        self._write({k:v for k,v in self.saved.items() if k != name},
                    "" if self.active == name else self.active)
