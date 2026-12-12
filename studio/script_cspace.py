"""编辑器和带记录的终端使用相同的冻结构型快照。大结果由子进程分批领取。"""
from itertools import batched
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event, Lock, Thread


TRANSFER = "configuration_rows_v1"
STALE = "构型采样期间原现场已改变，请从当前位置重新采样"


def open_rows(path,mode="r"):
    # On Windows the owner requests DELETE_ON_CLOSE. Readers must share delete access.
    return open(path,mode,encoding=None if "b" in mode else "utf8",
                opener=(lambda name, flags:os.open(name,flags|os.O_TEMPORARY)) if os.name=="nt" else None)


def read_rows(receipt):
    result = receipt["result"]
    if "route_counts" in receipt:
        result = dict(result)
        for name in receipt["route_counts"]:
            result[name] = dict(result[name], samples=[])
        with open_rows(receipt[TRANSFER]) as stream:
            for chunk in stream:
                route, rows = json.loads(chunk)
                result[route]["samples"].extend(rows)
        if any(len(result[name]["samples"]) != count for name, count in receipt["route_counts"].items()):
            raise ValueError("双路线采样结果读取不完整")
        return result
    rows = []
    with open_rows(receipt[TRANSFER]) as stream:
        for chunk in stream:
            rows.extend(json.loads(chunk))
    if len(rows) != result["total"]:
        raise ValueError("构型采样结果读取不完整")
    return dict(result, samples=rows)


class ConfigurationJob(Thread):
    stale_message = STALE

    def __init__(self, session, start, end, samples, names=None, *, comparison=False):
        super().__init__(name="ArmStudio configuration segment", daemon=True)
        from .headless import freeze
        self.cancel = Event()
        self.space = freeze(session, names)
        self.comparison = comparison
        self.args = start,end,samples
        self.origin = self.state_key(session)
        self.error = self.result = None
        self.path = None
        self._keeper = None
        self.awaiting_receipt = False
        self._closed = False
        self._cleanup = Lock()

    @staticmethod
    def state_key(session):
        return (id(session.engine), session.reset_generation, session.clock, session.command_timestamp)

    def discard(self):
        if self._keeper is not None:
            self._keeper.close()
            self._keeper = None
            self.path = None

    def discard_when_ready(self):
        # 停止会先发取消、关闭脚本进程，再清理文件；仍在写入时交由写入者关闭后清理。
        with self._cleanup:
            if self._closed:
                self.discard()

    def _open_transfer(self):
        self._keeper = NamedTemporaryFile(mode="w", encoding="utf8", prefix="armstudio-cspace-",
                                          suffix=".jsonl", delete=True)
        self.path = Path(self._keeper.name)
        return self._keeper

    def _compare(self):
        from .path_correspondence import compare_paths
        result = compare_paths(self.space, *self.args, cancelled=self.cancel)
        if self.cancel.is_set():
            return
        # Even a short path can have many distinct contact pairs. Only send counts
        # and compact metadata on the UI pipe; the child loads both curves itself.
        counts = {}
        stream = self._open_transfer()
        for name in ("joint", "cartesian"):
            rows = result[name]["samples"]
            result[name]["samples"] = []
            counts[name] = len(rows)
            for chunk in batched(rows, 256):
                if self.cancel.is_set():
                    return
                stream.write(json.dumps((name, chunk), ensure_ascii=False, separators=(",", ":")) + "\n")
        stream.flush()
        self.result = {TRANSFER: str(self.path), "result": result, "route_counts": counts}

    def run(self):
        try:
            if self.comparison:
                self._compare()
                return
            total, points = self.space.line_samples(*self.args,cancelled=self.cancel)
            header = dict(names=list(self.space.names),completed=total,total=total,complete=True,cancelled=False)
            if total <= 512:
                self.result = dict(header, samples=list(points))
            else:
                # 工作线程和脚本子进程分别拥有编码、解码开销；GUI 只传送文件名。
                stream = self._open_transfer()
                for rows in batched(points,256):
                    stream.write(json.dumps(rows,ensure_ascii=False,separators=(",",":"))+"\n")
                stream.flush()
                self.result = {TRANSFER:str(self.path),"result":header}
        except Exception as exc:
            self.error = str(exc)
        finally:
            self.space = None
            with self._cleanup:
                self._closed = True
                if self.error or self.cancel.is_set():
                    self.discard()
