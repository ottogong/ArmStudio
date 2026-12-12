"""Write-only local simulation observations. Kept byte-identical in the standalone 2-D sandbox."""
from dataclasses import asdict
import json
from math import isfinite
from pathlib import Path
from queue import Full, Queue
from tempfile import NamedTemporaryFile
from threading import Condition, Thread
from time import monotonic, perf_counter_ns, sleep
from uuid import uuid4
import os


SCHEMA = "armstudio.pad-feedback/v1"
RECEIVERS = ("ArmStudio","block_sandbox")
FEEDBACK_MAX_AGE_NS = 600_000_000


def feedback_path(input_file, receiver):
    source = Path(input_file).resolve()
    if receiver not in RECEIVERS or source.drive.startswith("\\\\") or source.name.lower().endswith(".feedback.json"):
        raise ValueError("请选择本机独立的手柄输入文件和已知接收端。")
    return source.with_name(f"{source.name}.{receiver}.feedback.json")


def _read(path):
    with path.open("rb") as f:
        data = f.read(131073)
    if len(data)>131072:
        raise ValueError("反馈快照超出大小上限")
    return json.loads(data)


def read_feedback(input_file, receiver, *, max_age_ns=FEEDBACK_MAX_AGE_NS):
    """Read one receiver heartbeat; source may be an older last-accepted input frame."""
    try:
        row = _read(feedback_path(input_file,receiver))
        if (row["schema"] != SCHEMA or row["event"] != "snapshot" or row["receiver"] != receiver
                or row["simulated"] is not True or row["clock"]!="perf_counter_ns"
                or not 0 <= perf_counter_ns()-row["mono_ns"] <= max_age_ns):
            raise ValueError("反馈协议或接收端不匹配，或心跳已过期")
        if (type(row["enabled"]) is not bool or type(row["engaged"]) is not bool
                or row["phase"] not in ("off","closed","active","ready","neutral","paused")
                or row["engaged"] != (row["phase"]=="active")):
            raise ValueError("使能字段无效")
        src = row["source"]
        if src is not None and (not isinstance(src,dict) or not isinstance(src.get("session"),str)
                or type(src.get("seq")) is not int or type(src.get("mono_ns")) is not int
                or type(src.get("enable")) is not bool):
            raise ValueError("最后接收的源帧字段无效")
        for name, pair in row["joints"].items():
            if (len(pair)!=2 or not all(type(x) in (float,int) and isfinite(x) for x in pair)
                    or row["units"][name] not in ("rad","deg","m")):
                raise ValueError("关节数值或单位无效")
        return row
    except (KeyError, TypeError, OSError, ValueError, RecursionError, AttributeError) as exc:
        raise ValueError(f"{receiver} 仿真反馈不可用：{exc}") from exc


class LiveFeedback:
    """Publish the latest receiver observation without waiting for disk in the simulation loop."""
    def __init__(self, input_file, receiver, model):
        self.path = feedback_path(input_file, receiver)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.lock = self.path.with_suffix(".lock").open("a+b")
        try:
            self.lock.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
            if self.path.exists():
                old = _read(self.path)
                if not isinstance(old,dict) or (old.get("schema"),old.get("event"),old.get("receiver"))!=(SCHEMA,"snapshot",receiver):
                    raise ValueError("反馈位置已有其他数据，请选择另一个手柄输入文件名。")
        except BaseException:
            self.lock.close()
            raise
        self.identity = dict(event="snapshot", schema=SCHEMA, receiver=receiver, receiver_session=uuid4().hex,
                             pid=os.getpid(), model=model, simulated=True, clock="perf_counter_ns")
        self.condition = Condition()
        self.pending = self.last = None
        self.closed = False
        self.index = 0
        self.error = ""
        self.worker = Thread(target=self._drain, daemon=True)
        self.worker.start()

    def sample(self, source, phase, sim_s, joints, units, reason=""):
        now = perf_counter_ns()
        if self.closed or (self.last and self.last["phase"]==phase and now-self.last["mono_ns"] < 50_000_000):
            return
        self.index += 1
        row = dict(self.identity, index=self.index, mono_ns=now, sim_s=sim_s, phase=phase,
                   enabled=phase not in ("off","closed"), engaged=phase=="active", reason=reason,
                   source=asdict(source) if source is not None else None, joints=joints, units=units)
        with self.condition:
            self.pending = self.last = row
            self.condition.notify()

    def _drain(self):
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda:self.pending is not None or self.closed)
                    row, self.pending = self.pending, None
                    if row is None:
                        return
                tmp = None
                try:
                    with NamedTemporaryFile(dir=self.path.parent,delete=False) as f:
                        tmp = Path(f.name)
                        f.write(json.dumps(row,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode())
                    for attempt in range(5):
                        try:
                            os.replace(tmp,self.path)
                            break
                        except PermissionError:
                            if attempt==4:
                                raise
                            sleep(.002)
                    self.error = ""
                except (ValueError,OSError) as exc:
                    self.error = str(exc)
                finally:
                    if tmp:
                        tmp.unlink(missing_ok=True)
        finally:
            self.lock.close()

    def close(self):
        with self.condition:
            if self.closed:
                return
            if self.last is not None:
                self.pending = dict(self.last,index=self.index+1,mono_ns=perf_counter_ns(),phase="closed",
                                    enabled=False,engaged=False,reason="接收端已关闭回送")
            self.closed = True
            self.condition.notify()
        self.worker.join(timeout=.5)


class FeedbackLog:
    def __init__(self, path, receiver, mapping, unit, kind, deadzone):
        if __package__:
            from .gamepad_exchange import snapshot_time_ns
        else:
            from gamepad_exchange import snapshot_time_ns
        self.clock = snapshot_time_ns
        self.path = Path(path)
        self.stream = self.path.open("x", encoding="utf8", buffering=1)
        self.pending = Queue(maxsize=128)
        self.dropped = 0
        self.error = ""
        self.index = 0
        self.closed = False
        self._line(dict(event="opened", schema=SCHEMA, receiver=receiver, pid=os.getpid(),
                        mapping=mapping, unit=unit, model=kind, deadzone=deadzone))
        self.worker = Thread(target=self._drain, daemon=True)
        self.worker.start()

    def _line(self, row):
        self.stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":"))+"\n")

    def _drain(self):
        try:
            while (row := self.pending.get()) is not None:
                self._line(row)
            self._line(dict(event="closed", mono_ns=self.clock(), dropped=self.dropped))
        except (ValueError, OSError) as exc:
            self.error = str(exc)
        finally:
            self.stream.close()

    def sample(self, source, phase, sim_s, joints, reason=""):
        """joints: joint -> [target, feedback]. Input is the frame that this receiver accepted."""
        if self.closed or self.error:
            return
        now = self.clock()
        self.index += 1
        row = dict(event="sample", index=self.index, mono_ns=now, sim_s=sim_s, phase=phase,
                   reason=reason, source=asdict(source) if source is not None else None, joints=joints)
        try:
            self.pending.put_nowait(row)
        except Full:
            self.dropped += 1

    def close(self):
        if self.closed:
            return
        self.closed = True
        deadline = monotonic() + 2.
        while self.worker.is_alive() and monotonic() < deadline:
            try:
                self.pending.put(None, timeout=.05)
                break
            except Full:
                continue
        self.worker.join(timeout=2.)
