"""用 Linux pidfd 将单个工程脚本的寿命绑定到实际宿主进程。"""
from contextlib import ExitStack
import errno
import os
import select
import signal
import subprocess
import sys


def _watch(owner, worker, ready):
    events = select.poll()
    events.register(owner, select.POLLIN)
    events.register(worker, select.POLLIN)
    os.write(ready, b"1")
    os.close(ready)
    closed = dict(events.poll())
    if owner in closed and worker not in closed:
        try:
            signal.pidfd_send_signal(worker, signal.SIGKILL)
        except ProcessLookupError:
            pass


class LinuxWorkerGuard:
    """等待线程位于独立解释器，脚本阻塞在持有 GIL 的原生调用中时也可退出。"""
    def __init__(self, process):
        if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
            raise OSError(errno.ENOSYS, "此 Python 未提供 Linux pidfd 接口")
        with ExitStack() as fds:
            owner = os.pidfd_open(os.getpid())
            fds.callback(os.close, owner)
            worker = os.pidfd_open(process.pid)
            fds.callback(os.close, worker)
            # Signal zero verifies permission and syscall availability without affecting the worker.
            signal.pidfd_send_signal(worker, 0)
            ready, notify = os.pipe()
            fds.callback(os.close, ready)
            try:
                self.guard = subprocess.Popen(
                    [sys.executable, "-I", "-S", "-B", __file__, str(owner), str(worker), str(notify)],
                    pass_fds=(owner, worker, notify), stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            finally:
                os.close(notify)
            try:
                startup = select.poll()
                startup.register(ready, select.POLLIN)
                if not startup.poll(5000) or os.read(ready, 1) != b"1":
                    raise RuntimeError("Linux 脚本退出监视未就绪")
            except BaseException:
                self.close()
                raise

    def close(self):
        # ScriptRunner has already joined or terminated the worker on normal shutdown.
        if self.guard.poll() is None:
            self.guard.kill()
        self.guard.wait()


if __name__ == "__main__":
    _watch(*map(int, sys.argv[1:]))
