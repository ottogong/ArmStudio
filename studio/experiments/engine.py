"""无界面批量调度。只有持有目录租约的调度线程可以向结果文件提交新行。"""
from hashlib import blake2b
import json
import os
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
from time import monotonic

from .cases import failure, integer, workload
from .process_channel import Channel, clean_abandoned
from .process_limits import processors
from .storage import append, jobs, patch_meta, recover, results, verify


def recommend_workers():
    """保留一个逻辑处理器给桌面。默认至多四份工作进程和模型。"""
    return max(1, min(4, len(processors()) - 1))


def _check(meta):
    # A saved configuration may have been edited after creation.
    integer("total", meta["total"])
    integer("workers", meta["workers"], 1, 32)
    integer("memory_mb", meta["memory_mb"], 128, 65536)
    integer("disk_mb", meta["disk_mb"], 1, 1048576)
    integer("warmup", meta["warmup"], 0, 100)
    if type(meta["timeout"]) not in (float, int) or not .01 <= meta["timeout"] <= 86400:
        raise ValueError("超时时间应为 0.01–86400 秒")
    if "fixed" in meta:
        expected = integer("回归案例数", len(meta["fixed"]))
        if len({j["key"] for j in meta["fixed"]}) != expected:
            raise ValueError("回归案例编号重复")
    else:
        expected = workload(**{k:meta[k] for k in ("count", "parameters", "algorithms", "repeats")})
    if meta["total"] != expected:
        raise ValueError("案例总数与配置不符")


def _identity(row, *, fixed):
    # Result order varies across processes. Keep only a compact comparison
    # value per completed key while walking the deterministic task iterator.
    values = [row[k] for k in ("case_id", "seed", "algorithm", "repeat", "params")]
    if fixed:
        values.append(row["inputs"])
    data = json.dumps(values, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return blake2b(data.encode("utf-8"), digest_size=16).digest()


def _resume(root, meta):
    recover(root)
    fixed = {j["key"] for j in meta.get("fixed", ()) if j.get("inputs") is not None}
    saved = {}
    for row in results(root):
        key = row["key"]
        if key in saved:
            raise ValueError(f"结果文件中任务 {key} 重复")
        status = row["status"]
        if (status not in ("success", "failure", "error", "timeout", "crash")
                or row["success"] is not (status == "success")
                or not isinstance(row["inputs"], dict) or not isinstance(row["metrics"], dict)):
            raise ValueError(f"任务 {key} 的结果字段不完整或不一致")
        saved[key] = _identity(row, fixed=key in fixed)
    if saved:
        missing = len(saved)
        for job in jobs(meta):
            key = job["key"]
            if key in saved:
                if _identity(job, fixed=key in fixed) != saved[key]:
                    raise ValueError(f"任务 {key} 的种子、参数、算法或固定输入与实验配置不符")
                saved[key] = None
                missing -= 1
                if not missing:
                    break
        if missing:
            raise ValueError("已有结果与实验配置中的任务编号不符")
    return saved


def _lease(path, *, create):
    # Never unlink a lock file. Another opener could otherwise lock a new inode.
    f = open(path, "a+b" if create else "r+b")
    try:
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError as exc:
        f.close()
        raise RuntimeError("实验正在运行或无法锁定实验目录") from exc


def is_running(root):
    """运行状态看操作系统的锁。程序异常结束后磁盘上的 running 可能已经过期。"""
    try:
        _lease(Path(root) / ".run.lock", create=False).close()
    except FileNotFoundError:
        return False
    except RuntimeError:
        return True
    return False


def start(root):
    """立即取得目录独占权，异步执行未完成案例。可通过 pause、resume 和 cancel 控制。"""
    root = Path(root).resolve(strict=True)
    if not (root / "experiment.json").is_file():
        raise ValueError("需要实验目录")
    lease = _lease(root / ".run.lock", create=True)
    try:
        task = Runner(root, lease)
        task.start()
        return task
    except BaseException:
        lease.close()
        raise


def run(root):
    """同步执行。单个案例失败保留为结果行，平台问题才抛出异常。"""
    task = start(root)
    try:
        while task.is_alive():
            task.join(.25)
    except BaseException:
        task.cancel()
        task.join(5)
        raise
    if task.error:
        raise RuntimeError(task.error)
    return task.root


class Runner(Thread):
    def __init__(self, root, lease):
        super().__init__(name="ArmStudio experiments", daemon=True)
        self.root, self.lease = root, lease
        self.paused, self.cancelled = Event(), Event()
        self.events = Queue()
        self.slots = {}
        self.completed = 0
        self.status = "running"
        self.error = ""
        self.last_write = self.since = 0.
        self.elapsed = 0.

    def pause(self):
        """停止派发，等已派发的案例完成后进入 paused。"""
        self.paused.set()
        self._wake()

    def resume(self):
        self.paused.clear()
        self._wake()

    def cancel(self):
        """中止尚未提交的案例。续跑会从这些案例重新计算。"""
        self.cancelled.set()
        self._wake()

    def _wake(self):
        # A delayed control event must not expire a timely response already
        # waiting behind it while a previous result was being committed.
        self.events.put((None, "control", None, monotonic()))

    def _publish(self, status=None):
        now = monotonic()
        if not status and now - self.last_write < 1.:
            return
        if self.since and self.status == "running":
            self.elapsed += now - self.since
        self.since = self.last_write = now
        status = status or self.status
        patch_meta(self.root, status=status, elapsed_s=self.elapsed, completed=self.completed,
                   error=self.error)
        self.status = status

    def run(self):
        with self.lease:
            try:
                self.meta = verify(self.root)
                _check(self.meta)
                clean_abandoned(self.root)
                self.elapsed = self.meta.get("elapsed_s", 0.)
                self.saved = _resume(self.root, self.meta)
                self.completed = len(self.saved)
                self._publish("running")
                try:
                    self._schedule()
                finally:
                    self._shutdown()
                self._publish("completed" if self.completed == self.meta["total"] else "cancelled")
            except BaseException as exc:
                self.status = "error"
                self.error = f"{type(exc).__name__} · {exc}"
                if hasattr(self, "meta"):
                    try:
                        self._publish("error")
                    except Exception as secondary:
                        self.error += f"\n保存实验状态失败 · {secondary}"
            finally:
                self.saved = {}

    def _shutdown(self):
        for slot in self.slots:
            slot.stop()
        deadline = monotonic() + .7
        errors = []
        for slot in self.slots:
            try:
                idle = slot.ready and slot.job is None
                slot.close(grace_s=max(0., deadline - monotonic()) if idle else 0.)
            except Exception as exc:
                errors.append(str(exc))
        self.slots.clear()
        if errors:
            raise RuntimeError("回收工作进程失败 · " + " / ".join(errors))

    def _schedule(self):
        m = self.meta
        cpus = processors()
        limit = m["workers"]
        queue = (job.copy() for job in jobs(m) if job["key"] not in self.saved)
        while self.completed < m["total"] and not self.cancelled.is_set():
            running = sum(s.job is not None for s in self.slots)
            if self.paused.is_set():
                if not running and self.status != "paused":
                    self._publish("paused")
            else:
                if self.status == "paused":
                    self._publish("running")
                # An idle process may have exited during a long pause. No job
                # was executing, so its exit must not consume the next case.
                for slot in list(self.slots):
                    if slot.ready and slot.job is None and slot.process.poll() is not None:
                        del self.slots[slot]
                        slot.close()
                # Lazily create only enough processes for the remaining workload.
                target = min(limit, m["total"] - self.completed)
                while len(self.slots) < target and not self.cancelled.is_set():
                    i = next(k for k in range(limit) if k not in self.slots.values())
                    worker = Channel(self.events, self.root, cpus[i % len(cpus)], m["memory_mb"])
                    self.slots[worker] = i
                for slot in self.slots:
                    if self.cancelled.is_set() or self.paused.is_set() or self.completed + running >= m["total"]:
                        break
                    if slot.ready and slot.job is None:
                        job = next(queue, None)
                        if job is None:
                            raise ValueError("案例数量与配置不符")
                        slot.submit(job, m["timeout"])
                        running += 1
            if self.cancelled.is_set():
                break
            deadline = min((s.deadline for s in self.slots), default=float("inf"))
            try:
                message = self.events.get(timeout=max(0., min(1., deadline - monotonic())))
            except Empty:
                message = None
            if self.cancelled.is_set():
                break
            if message is not None:
                slot, kind, payload, at = message
                if slot in self.slots and at <= slot.deadline:
                    self._accept(slot, kind, payload, at)
            else:
                at = monotonic()
            # Compare against the receive timestamp, so disk I/O never turns an
            # already queued successful response into a spurious timeout.
            for slot in list(self.slots):
                if at > slot.deadline:
                    if slot.job is None:
                        raise TimeoutError("工作进程初始化超过 60 秒")
                    self._failed(slot, "timeout", f"案例超过 {m['timeout']:g} 秒", at)
            if self.status == "running":
                self._publish()

    def _accept(self, slot, kind, payload, at):
        if kind == "error":
            raise RuntimeError("初始化失败\n" + str(payload))
        if kind == "ready":
            slot.finish()
            return
        if slot.job is None:
            raise RuntimeError(f"工作进程初始化中断 · {payload}")
        if kind == "prepared" and isinstance(payload, dict):
            slot.job["inputs"] = payload
        elif kind == "result" and isinstance(payload, dict) and payload.get("key") == slot.job["key"]:
            self._commit(payload)
            slot.finish()
        else:
            code = slot.process.poll()
            self._failed(slot, "crash", f"工作进程中断 · 退出码 {code} · {str(payload)[:512]}", at)

    def _failed(self, slot, status, reason, at):
        row = failure(slot.job, status, reason, at - slot.began)
        del self.slots[slot]
        slot.close()
        self._commit(row)

    def _commit(self, row):
        key = row["key"]
        if key in self.saved:
            raise ValueError("重复的实验任务编号")
        append(self.root, row, self.meta)
        self.saved[key] = None
        self.completed += 1
