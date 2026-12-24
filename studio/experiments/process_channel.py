"""每个工作进程一对私有管道。只传 JSON，算法打印和原生库输出不进入协议。"""
from hashlib import sha256
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import shutil
import sys
from tempfile import TemporaryDirectory, gettempdir
from threading import Lock, Thread
from time import monotonic
from traceback import format_exc


# 结果上限为 8 MiB，另外预留消息头和换行。
MAX_PACKET = (8 << 20) + 1024


def _prefix(root):
    digest = sha256(os.fsencode(os.path.normcase(root))).hexdigest()[:32]
    return "ArmStudio-case-" + digest + "-"


def clean_abandoned(root):
    """Only called under this experiment's lease, before starting any worker."""
    prefix = _prefix(root)
    for path in Path(gettempdir()).glob(prefix + "*"):
        try:
            if path.is_symlink() or path.is_junction() or not path.is_dir():
                continue
            if (path / ".armstudio-worker").read_bytes() == os.fsencode(root):
                shutil.rmtree(path)
        except OSError:
            # On an abnormal exit a process may still hold a file handle.
            # Leave the rest in the system temporary folder for a later retry.
            continue


def send(stream, kind, value):
    line = (json.dumps([kind, value], ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            + "\n").encode("utf-8")
    if len(line) > MAX_PACKET:
        raise ValueError("单个案例的输入或输出超过 8 MiB，请减少记录内容")
    stream.write(line)
    stream.flush()


def receive(stream):
    line = stream.readline(MAX_PACKET + 1)
    if not line.endswith(b"\n") or len(line) > MAX_PACKET:
        raise EOFError("工作进程通信中断或消息过长")
    return json.loads(line)


def serve():
    # Duplicate the two handles before importing any application or user module.
    with (os.fdopen(os.dup(0), "rb") as commands, os.fdopen(os.dup(1), "wb") as replies,
          open(os.devnull, "rb+") as null):
        os.dup2(null.fileno(), 0)
        os.dup2(null.fileno(), 1)
        try:
            send(replies, "hello", os.getpid())
            message, setup = receive(commands)
        except EOFError:
            return
        if message != "init":
            return
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        try:
            from studio.experiments.process_limits import child_limits
            child_limits(setup["cpu"], setup["memory_mb"])
            from studio.experiments.worker import Worker
            from studio.experiments.cases import failure
            worker = Worker(Path(setup["root"]))
        except BaseException:
            send(replies, "error", format_exc()[-8192:])
            return

        def prepared(inputs):
            send(replies, "prepared", inputs)

        try:
            send(replies, "ready", None)
            while True:
                try:
                    message, job = receive(commands)
                except EOFError:
                    return
                if message != "run":
                    return
                started = monotonic()
                try:
                    result = worker.execute(job, prepared)
                    send(replies, "result", result)
                except BaseException as exc:
                    # Even reporting can fail under acute memory pressure. EOF is
                    # handled separately by the scheduler as a crashed case.
                    row = failure(job, "error", f"{type(exc).__name__}: {str(exc)[:512]}",
                                  monotonic() - started, format_exc()[-8192:])
                    send(replies, "result", row)
        finally:
            worker.close()


class Channel:
    """The scheduler never blocks on pipe I/O, even halfway through a large response."""
    def __init__(self, events, root, cpu, memory_mb):
        from .process_limits import protect
        self.events = events
        self.requests = Queue()
        self.ready = False
        self.job = None
        self.stopping = False
        self.guard_lock = Lock()
        self.pid = self.process = self.guard = self.pump = None
        self.began = monotonic()
        self.deadline = self.began + 60.
        self.scratch = TemporaryDirectory(prefix=_prefix(root), ignore_cleanup_errors=True)
        try:
            (Path(self.scratch.name) / ".armstudio-worker").write_bytes(os.fsencode(root))
            python = Path(sys.executable)
            if python.name.lower() == "pythonw.exe" and python.with_name("python.exe").is_file():
                python = python.with_name("python.exe")
            env = dict(os.environ, ARMSTUDIO_NO_RENDER="1", MUJOCO_GL="disable",
                       ARMSTUDIO_SETTINGS_DIR=self.scratch.name, PYTHONHASHSEED="0",
                       OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1",
                       BLIS_NUM_THREADS="1", NUMEXPR_NUM_THREADS="1", VECLIB_MAXIMUM_THREADS="1")
            for name in ("PYTHONPATH", "PYTHONHOME"):
                env.pop(name, None)
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
            self.process = subprocess.Popen(
                [str(python), "-s", "-P", "-B", "-X", "utf8", str(Path(__file__).resolve())],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=os.name != "nt", cwd=self.scratch.name, env=env, creationflags=flags)
            self.guard = protect(self.process, cpu, memory_mb)
            setup = dict(root=str(root), cpu=cpu, memory_mb=memory_mb)
            self.pump = Thread(target=self._exchange, args=(setup,), name="ArmStudio experiment pipe", daemon=True)
            self.pump.start()
        except BaseException:
            self.close()
            raise

    def _exchange(self, setup):
        from .process_limits import check_worker
        process = self.process
        try:
            with process.stdin as requests, process.stdout as responses:
                greeting, pid = receive(responses)
                if greeting != "hello" or type(pid) is not int or pid <= 0:
                    raise RuntimeError("工作进程未正确启动")
                with self.guard_lock:
                    if self.stopping:
                        return
                    check_worker(self.guard, pid)
                    self.pid = pid
                send(requests, "init", setup)
                while True:
                    name, data = receive(responses)
                    self.events.put((self, name, data, monotonic()))
                    if name == "prepared":
                        continue
                    if name not in ("ready", "result"):
                        return
                    job = self.requests.get()
                    if job is None:
                        send(requests, "close", None)
                        return
                    send(requests, "run", job)
        except Exception as exc:
            self.events.put((self, "dead", str(exc)[:512], monotonic()))

    def submit(self, job, timeout):
        self.job = job
        self.began = monotonic()
        self.deadline = self.began + timeout
        self.requests.put(job)

    def finish(self):
        self.job = None
        self.ready = True
        self.deadline = float("inf")

    def stop(self):
        if not self.stopping:
            self.stopping = True
            self.requests.put(None)

    def close(self, *, grace_s=0.):
        from .process_limits import close_guard
        self.stop()
        p = self.process
        try:
            if p is not None:
                if grace_s > 0:
                    try:
                        p.wait(grace_s)
                    except subprocess.TimeoutExpired:
                        pass
                if os.name == "posix" and p.poll() is None:
                    import signal
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                if p.poll() is None:
                    p.kill()
                p.wait(3)
        finally:
            with self.guard_lock:
                if self.guard is not None:
                    close_guard(self.guard, self.pid)
            if self.pump is not None and self.pump.ident is not None:
                self.pump.join(1.)
            elif p is not None:
                p.stdin.close()
                p.stdout.close()
            self.scratch.cleanup()


if __name__ == "__main__":
    serve()
