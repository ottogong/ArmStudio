"""只观察临时工程实际创建的 Linux 进程，以 pidfd 核对宿主退出及文件锁释放。"""
import argparse
from contextlib import contextmanager
import ctypes
import fcntl
import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
from time import monotonic, sleep


def wait_for(test, timeout):
    end = monotonic() + timeout
    while monotonic() < end:
        if test():
            return
        sleep(.02)
    raise TimeoutError("临时工程未在约定时间内就绪")


@contextmanager
def handle(pid):
    fd = os.pidfd_open(pid)
    try:
        yield fd
    finally:
        os.close(fd)


def exited(fd, milliseconds):
    events = select.poll()
    events.register(fd, select.POLLIN)
    return bool(events.poll(milliseconds))


def ticks(pid):
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[11]) + int(fields[12])


def locked(path):
    with path.open("r") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


HEADER = """import ctypes, fcntl, json, os, time
from pathlib import Path
held = open('计算资源.lock', 'w')
fcntl.flock(held, fcntl.LOCK_EX)
Path('进程.tmp').write_text(json.dumps([os.getppid(),os.getpid()]))
Path('进程.tmp').replace('进程.json')
"""
BODIES = {
    "normal": "arm.wait(.04)\nprint('正常完成', arm.state()['time'])\n",
    "python_cpu": "while True:\n    pass\n",
    "native_sleep": "ctypes.PyDLL(None).sleep(40)\n",
    "native_cpu": "sum(range(450_000_000))\n",
    "independent": """import subprocess, sys
subprocess.Popen([sys.executable, '-I', '-S', '独立计算.py'], stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(40)
""",
}


def script(app, folder, mode, legacy):
    project = folder/mode
    shutil.copytree(app/"examples/V2_J1_J2", project)
    if mode == "independent":
        (project/"独立计算.py").write_text(
            "from pathlib import Path\nfrom time import sleep\nPath('独立就绪').touch()\n"
            "for _ in range(400):\n    if Path('允许结束').exists():\n        break\n    sleep(.05)\n"
            "Path('独立完成').touch()\n", encoding="utf8",
        )
    (project/"scripts/resource.py").write_text(HEADER + BODIES[mode], encoding="utf8")
    args = [sys.executable, "-B", "-X", "utf8", app/"main.py", project,
            "--no-render", "--script", "scripts/resource.py", "--record"]
    transcript = project/"控制台.txt"
    with transcript.open("wb") as console, subprocess.Popen(
        args, cwd=app, stdin=subprocess.DEVNULL, stdout=console, stderr=console,
    ) as host:
        try:
            ready = project/"进程.json"
            wait_for(lambda: ready.exists() or host.poll() is not None, 100)
            assert ready.exists(), transcript.read_bytes()[-3000:]
            host_pid, worker = json.loads(ready.read_bytes())
            assert host_pid == host.pid
            events_file, = (project/"runs").glob("*.jsonl")
            if mode == "normal":
                assert host.wait(60) == 0 and not locked(project/"计算资源.lock")
                end = json.loads(events_file.read_bytes().splitlines()[-1])
                assert end["event"] == "end" and end["result"] == "脚本完成"
                return {"exit": 0, "end": end["result"], "time_s": end["t"]}
            with handle(worker) as worker_fd:
                try:
                    before = ticks(worker)
                    if mode.endswith("cpu"):
                        wait_for(lambda: ticks(worker) > before + 3, 6)
                    elif mode == "independent":
                        wait_for((project/"独立就绪").exists, 12)
                    else:
                        wait_for(lambda: "nanosleep" in Path(f"/proc/{worker}/wchan").read_text(), 3)
                    assert locked(project/"计算资源.lock")
                    begin = monotonic()
                    before = ticks(worker)
                    host.kill()
                    assert host.wait(5) == -signal.SIGKILL
                    ended = exited(worker_fd, 1500)
                    elapsed = monotonic() - begin
                    retained = locked(project/"计算资源.lock")
                    used = None if ended else (ticks(worker)-before)/os.sysconf("SC_CLK_TCK")
                    assert ended == (not retained)
                    rows = [json.loads(line) for line in events_file.read_bytes().splitlines(keepends=True)
                            if line.endswith(b"\n")]
                    assert rows[0]["event"] == "start" and not any(r["event"] == "end" for r in rows)
                    expected = not legacy or mode in ("python_cpu", "independent")
                    assert ended == expected, (mode, ended, elapsed, retained)
                    status = os.waitid(os.P_PIDFD, worker_fd, os.WEXITED) if ended else None
                    if not legacy:
                        assert status.si_code == os.CLD_KILLED and status.si_status == signal.SIGKILL
                    if mode == "independent":
                        (project/"允许结束").touch()
                        wait_for((project/"独立完成").exists, 12)
                    return dict(exited_within_1500ms=ended, observed_elapsed_ms=round(elapsed*1000, 2),
                                file_lock_after_deadline=retained, cpu_s_if_still_running=used,
                                exit_signal=status.si_status if status and status.si_code == os.CLD_KILLED else None,
                                incomplete_run_preserved=True)
                finally:
                    if not exited(worker_fd, 0):
                        signal.pidfd_send_signal(worker_fd, signal.SIGKILL)
                    assert exited(worker_fd, 2000)
        finally:
            if host.poll() is None:
                host.kill()
                host.wait(5)


def open_stream(app, folder):
    return subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-m", "studio.headless_stream",
                             app/"examples/V2_J1_J2", "--checkpoint-out", folder/"断线.armstate"],
                            cwd=app, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def stream_owner(app, folder, mode):
    server = open_stream(app, folder)
    server.stdin.write(b'{"op":"observe"}\n')
    server.stdin.flush()
    assert json.loads(server.stdout.readline())["result"]["step_index"] == 0
    (folder/"server.tmp").write_text(str(server.pid))
    (folder/"server.tmp").replace(folder/"server.pid")
    wait_for((folder/"已观察").exists, 20)
    if mode != "idle":
        request = b'{"op":"step","count":300}\n' if mode == "inflight" else b'{"op":"close"'
        server.stdin.write(request)
        server.stdin.flush()
        if mode == "inflight":
            start = ticks(server.pid)
            wait_for(lambda: ticks(server.pid) > start + 2, 10)
    os._exit(0)


def stream(app, root, mode):
    folder = root/mode
    folder.mkdir()
    launcher = [sys.executable, "-B", "-X", "utf8", __file__, app, folder, "--owner", mode]
    with subprocess.Popen(launcher, cwd=app, stdin=subprocess.DEVNULL) as caller:
        try:
            ready = folder/"server.pid"
            wait_for(lambda: ready.exists() or caller.poll() is not None, 90)
            assert ready.exists()
            with handle(int(ready.read_text())) as fd:
                try:
                    (folder/"已观察").touch()
                    assert caller.wait(12) == 0
                    start = monotonic()
                    assert exited(fd, 60000)
                    status = os.waitid(os.P_PIDFD, fd, os.WEXITED)
                    assert status.si_code == os.CLD_EXITED and status.si_status == 0
                    assert not (folder/"断线.armstate").exists()
                    return dict(caller_exit=0, server_exit=status.si_status, checkpoint_saved=False,
                                observed_after_wait_ms=round((monotonic()-start)*1000, 2))
                finally:
                    if not exited(fd, 0):
                        signal.pidfd_send_signal(fd, signal.SIGKILL)
        finally:
            if caller.poll() is None:
                caller.kill()


def normal_client(app, root):
    folder = root/"独立调用方"
    folder.mkdir()
    shutil.copyfile(app/"studio/step_client.py", folder/"step_client.py")
    source = folder/"调用.py"
    checkpoint = folder/"五步.armstate"
    source.write_text(
        "import json, sys\nfrom step_client import StepClient\n"
        "with StepClient(sys.argv[1], runtime=sys.argv[2], app_dir=sys.argv[3], "
        "checkpoint_out=sys.argv[4], timeout=80) as c:\n"
        "    print(json.dumps([c.step(5)['step_index'], c.probe(differential=True)['differential']['rank']]))\n",
        encoding="utf8",
    )
    proc = subprocess.run([sys.executable, "-S", "-B", source, app/"examples/V2_J1_J2",
                           sys.executable, app, checkpoint], cwd=folder, capture_output=True, timeout=120)
    assert proc.returncode == 0 and json.loads(proc.stdout) == [5, 2] and checkpoint.is_file(), proc.stderr
    return dict(step_index=5, local_rank=2, checkpoint_bytes=checkpoint.stat().st_size,
                caller_site_packages=False, server_runtime=sys.executable)


def threaded_start(app, root):
    # The creating thread exits before the worker needs its first reply; ownership is by process.
    project = root/"启动线程已结束"
    shutil.copytree(app/"examples/V2_J1_J2", project)
    entry = project/"scripts/正常完成.py"
    entry.write_text('arm.wait(.04)\nprint("计算结束")\n', encoding="utf8")
    from concurrent.futures import ThreadPoolExecutor
    sys.path.insert(0, str(app))
    from studio.headless import open_project
    from studio.script_pump import run_to_end
    from studio.scripting import ScriptRunner
    with open_project(project) as arm:
        runner = ScriptRunner(arm, lambda text: None)
        try:
            with ThreadPoolExecutor(1) as pool:
                pool.submit(runner.start, entry, command_clock=True).result()
            run_to_end(runner)
            assert runner.last_result == "脚本完成" and abs(arm.clock-.04) < 1e-10
            return {"time_s": arm.clock, "result": runner.last_result}
        finally:
            runner.stop()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("app", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--legacy", action="store_true")
    p.add_argument("--owner", choices=("idle","partial","inflight"))
    p.add_argument("--thread-case", action="store_true")
    args = p.parse_args()
    app, out = args.app.resolve(), args.out.resolve()
    if args.owner:
        stream_owner(app, out, args.owner)
    if args.thread_case:
        print(json.dumps(threaded_start(app, out)))
        sys.exit(0)
    # Grandchildren become ours on loss of their immediate parent. This lets the fixture
    # collect actual wait statuses by pidfd, without polling the list of machine processes.
    assert ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
    out.mkdir(parents=True, exist_ok=True)
    result = {"uid": os.getuid(), "scripts": {mode: script(app, out, mode, args.legacy) for mode in BODIES
                                              if not args.legacy or mode != "independent"}}
    if not args.legacy:
        result["stdio"] = {mode: stream(app, out, mode) for mode in ("idle","partial","inflight")}
        result["external_client"] = normal_client(app, out)
        thread = subprocess.run([sys.executable, "-B", __file__, app, out, "--thread-case"],
                                cwd=out, capture_output=True, timeout=100)
        assert thread.returncode == 0, thread.stderr
        result["creating_thread_exited"] = json.loads(thread.stdout)
    def all_children_reaped():
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            return True
        return False
    wait_for(all_children_reaped, 10)
    result["all_case_processes_exited"] = True
    print(json.dumps(result, ensure_ascii=True))
