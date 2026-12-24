"""Bounded logs and independent, cancellable Python tasks for the desktop workbench."""
from codecs import getincrementaldecoder
import json
import math
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic
from types import SimpleNamespace

from . import environment as env


LIMIT = 128 * 1024
ACTIONS = ("probe", "create", "packages", "install", "uninstall", "discover", "test", "profile", "run")


def _guard_windows(process):
    from ctypes import byref, sizeof, WinError, get_last_error
    from ..script_process import WindowsWorkerJob, _ExtendedLimits

    guard = WindowsWorkerJob(SimpleNamespace(sentinel=int(process._handle)))
    try:
        limits = _ExtendedLimits()
        # Own the full tree, including a possible venv redirector and the pip child.
        limits.BasicLimitInformation.LimitFlags = 0x2000
        if not guard.kernel.SetInformationJobObject(guard.handle, 9, byref(limits), sizeof(limits)):
            raise WinError(get_last_error())
        return guard
    except BaseException:
        guard.close()
        raise


def _stop(process, guard, pid):
    if guard:
        from ..experiments.process_limits import close_guard
        close_guard(guard, pid)
    elif os.name == "posix":
        import signal
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()
    process.wait(3)


class Task(Thread):
    def __init__(self, root, action, *, timeout=60, python=None, script=None, directory=".", test=None, package=None):
        super().__init__(name="python-tools-"+action)
        if action not in ACTIONS or not math.isfinite(timeout) or not .05 <= timeout <= 86400:
            raise ValueError("无效的任务或超时设置")
        self.action, self.timeout = action, timeout
        self.root = env.project_root(root)
        # Only a probe may select a new executable. Other tasks must use the
        # exact interpreter the user saw, including while a dialog was open.
        self.python = (env.executable(python) if python and action == "probe"
                       else env.require_active(self.root, python))
        request = dict(root=str(self.root), action=action)
        if action in ("run", "profile"):
            request["script"] = str(env.inside(self.root, script, script=True))
        if action in ("discover", "test"):
            request["directory"] = str(env.inside(self.root, directory))
            if action == "test" and test is not None:
                request["test"] = str(test)
        if action in ("install", "uninstall"):
            if not env.managed(self.root, self.python):
                raise PermissionError("仅可为当前工程的受管独立环境修改软件包")
            request["managed"] = str(self.python.parent.parent)
            request["package"] = env.package_request(action, package)
        self.request = request
        self.status = "running"
        self.result = {}
        self.began = self.finished = None
        self._cancel = Event()
        self._lock = Lock()
        self._log = ""

    @property
    def log(self):
        with self._lock:
            return self._log

    @property
    def elapsed(self):
        return (self.finished or monotonic())-self.began if self.began else 0.

    def cancel(self):
        self._cancel.set()

    def _append(self, text):
        with self._lock:
            self._log = (self._log+text)[-LIMIT:]

    def _read(self, stream):
        decoder = getincrementaldecoder("utf-8")(errors="replace")
        try:
            while chunk := stream.read1(8192):
                self._append(decoder.decode(chunk))
            self._append(decoder.decode(b"", final=True))
        finally:
            stream.close()

    def _child(self, scratch):
        data = scratch/"input.json"
        data.write_text(json.dumps(self.request), encoding="utf8")
        child_env = {k: v for k, v in os.environ.items()
                     if not k.upper().startswith(("PYTHON", "PIP_", "VIRTUAL_ENV", "CONDA_"))}
        child_env.update(PIP_CONFIG_FILE=os.devnull, ARMSTUDIO_NO_RENDER="1",
                         PATH=str(self.python.parent)+os.pathsep+os.environ.get("PATH", ""))
        worker = Path(__file__).with_name("runner_worker.py").resolve()
        if self.action != "probe":
            env.require_active(self.root, self.python)
        # -B suppresses writes but still reads timestamp-based bytecode from a
        # previous invocation. Use an empty cache when loading saved project code.
        cache = ["-X", f"pycache_prefix={scratch/'pycache'}"] if self.action in (
            "run", "profile", "test", "discover") else []
        process = subprocess.Popen(
            [str(self.python), "-I", "-B", "-u", "-X", "utf8", *cache, str(worker), str(scratch)],
            cwd=self.root if self.action in ("run", "profile", "test", "discover") else scratch,
            env=child_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), start_new_session=os.name != "nt")
        guard = pid = None
        read = Thread(target=self._read, args=(process.stdout,), name="python-tools-output", daemon=True)
        try:
            if os.name == "nt":
                guard = _guard_windows(process)
            read.start()
            while process.poll() is None:
                if self._cancel.wait(.02):
                    self.status = "cancelled"
                    return
                if self.elapsed >= self.timeout:
                    self.status = "timeout"
                    return
                if not pid and (scratch/"pid").is_file():
                    pid = int((scratch/"pid").read_text(encoding="ascii"))
                    if os.name == "nt":
                        from ..experiments.process_limits import check_worker
                        check_worker(guard, pid)
                    process.stdin.write(b"1")
                    process.stdin.close()
        finally:
            process.stdin.close()
            _stop(process, guard, pid)
            if read.ident is not None:
                read.join(2.)
            else:
                process.stdout.close()
        output = scratch/"output.json"
        if process.returncode or not output.is_file():
            raise RuntimeError(f"Python exited without a result ({process.returncode})")
        if output.stat().st_size > 16 << 20:
            raise ValueError("任务结果超过 16 MiB")
        self.result = json.loads(output.read_text(encoding="ascii"))
        self.status = "success" if self.result["success"] else "failed"

    def run(self):
        self.began = monotonic()
        directory = None
        try:
            if self.action == "create":
                directory = env.allocate(self.root)
                self.request["directory"] = str(directory)
            with TemporaryDirectory(prefix="arm-python-", ignore_cleanup_errors=True) as tmp:
                self._child(Path(tmp))
            if self._cancel.is_set():
                self.status = "cancelled"
            elif self.status == "success":
                if self.action == "probe":
                    self.python = env.select(self.root, self.python)
                elif self.action == "create":
                    self.python = env.finish(self.root, directory)
        except Exception as error:
            self.status = "failed"
            self.result = dict(success=False, error=str(error))
            self._append("\n"+str(error))
        finally:
            self.finished = monotonic()
            if directory and self.status != "success":
                try:
                    env.discard_unfinished(self.root, directory)
                except (ValueError, OSError) as exc:
                    self._append("\n"+str(exc))


def start(root, action, **options):
    task = Task(root, action, **options)
    task.start()
    return task
