"""把示教页的选择和手动微调保存在个人设置目录。工程与示教记录保持只读。"""
from hashlib import sha256
import json
from pathlib import Path

from PySide6.QtCore import QLockFile

from .example_workspace import settings_directory
from .project import atomic_write
from .waypoints import MAX_POINTS, finite


def _id(key):
    return sha256(json.dumps(key, ensure_ascii=False).encode("utf8")).hexdigest()


class DraftStorage:
    def __init__(self, project):
        self.folder = settings_directory()/"teach"/_id(str(project.root))
        self.revisions = {}

    def file(self, key):
        return self.folder/(_id(key)+".json")

    def _contents(self, key):
        try:
            with self.file(key).open("rb") as stream:
                raw = stream.read(4*1024*1024+1)
            if len(raw) > 4*1024*1024:
                raise ValueError("示教草稿超出可读取大小")
            return raw
        except FileNotFoundError:
            return None

    def read(self, key):
        raw = self._contents(key)
        self.revisions[key] = sha256(raw).digest() if raw is not None else None
        if raw is not None:
            result = json.loads(raw)
            if result["version"] == 1:
                return result["value"]
            raise ValueError("未知的示教草稿版本")
        return {}

    def write(self, key, content):
        raw = json.dumps(dict(version=1, value=content), ensure_ascii=False, allow_nan=False).encode("utf8")
        if len(raw) > 4*1024*1024:
            raise ValueError("微调草稿超过 4 MiB，可在本窗口另存为工程路点")
        path = self.file(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(path)+".lock")
        if not lock.tryLock(0):
            raise OSError("另一个窗口正在保存示教草稿")
        try:
            previous = self._contents(key)
            revision = sha256(previous).digest() if previous is not None else None
            if previous != raw:
                if key in self.revisions and self.revisions[key] != revision:
                    raise FileExistsError("个人草稿已由另一窗口修改，可将本窗口的结果导出为路点或 Python")
                atomic_write(path, raw)
            self.revisions[key] = sha256(raw).digest()
        finally:
            lock.unlock()

    def load_choice(self):
        entry = self.read("selection")
        if not entry:
            return {}
        return dict(path=Path(entry["path"]) if entry["path"] else None,
                    latest=Path(entry["latest"]) if entry["latest"] else None,
                    segment=max(0, int(entry["segment"])), tab=int(entry["tab"]) % 2)

    def save_choice(self, choice):
        self.write("selection", {key:str(v) if isinstance(v, Path) else v for key,v in choice.items()})

    def load_frame(self, key, drives):
        entry = self.read(key)
        if not entry:
            return {}
        settings = entry["settings"]
        if len(settings) != 4 or not all(finite(v) for v in settings):
            raise ValueError("示教草稿的提取参数无效")
        axis, selected = entry["axis"], entry["selected"]
        if axis not in drives or type(selected) is not int or not 0 <= selected < MAX_POINTS:
            raise ValueError("示教草稿的关节或帧号无效")
        changes = {}
        for index, tick, pose in entry["changes"]:
            if (type(index) is not int or not 0 <= index < MAX_POINTS or type(tick) is not int
                    or not isinstance(pose, dict) or pose.keys() != drives.keys()
                    or not all(finite(v) and drives[n][1] <= v <= drives[n][2] for n, v in pose.items())):
                raise ValueError("示教草稿的微调数据无效")
            changes[index] = (tick, pose)
        fields = entry.get("fields")
        if fields is not None and (len(fields) != 2 or not all(isinstance(v, str) for v in fields)):
            raise ValueError("示教草稿的待应用输入无效")
        holds=entry.get("preserve_holds",False)  # Older drafts refer to frames from the original fit.
        if type(holds) is not bool:
            raise ValueError("微调草稿的保留停顿选项无效")
        return dict(settings=settings, preserve_holds=holds, axis=axis, selected=selected, changes=changes, fields=fields,
                    signature=entry.get("signature"))

    def save_frame(self, key, state):
        changes = [[index, tick, pose] for index, (tick, pose) in state["history"].changes.items()]
        self.write(key, dict(settings=state["settings"], axis=state["axis"], selected=state["selected"],
                             preserve_holds=state["preserve_holds"],
                             changes=changes, fields=state["fields"], signature=state["signature"]))
