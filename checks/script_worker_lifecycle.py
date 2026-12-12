"""在独立临时工程强制关闭真正的 --record 宿主，只跟踪本次创建的进程。"""
import argparse
import ctypes
from ctypes import wintypes
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter, sleep


ROOT = Path(__file__).resolve().parents[1]
HEADER = """from multiprocessing import parent_process
import os, sys, json, threading, time
from pathlib import Path
guard = open("模拟输入设备.handle", "x")
Path("准备中").write_text(json.dumps([parent_process().pid, os.getpid()]), encoding="ascii")
Path("准备中").replace("正在运行")
"""
BODIES = {
    "busy": "while True:\n    pass\n",
    # Model a native extension that blocks without releasing the interpreter lock.
    "native_hold": "import ctypes\nPath('进入原生函数').touch()\nctypes.PyDLL('kernel32').Sleep(10000)\n",
    "input": "input('WAITER_INPUT')\n",
    "wait": "arm.wait(1000)\n",
    "rpc_recovery": "try:\n    arm.wait(1000)\nexcept (OSError, EOFError):\n    while True:\n        pass\n",
    "independent": """import subprocess
helper = "from pathlib import Path; import time; Path('独立开始').touch(); time.sleep(.7); Path('独立完成').touch()"
subprocess.Popen([sys.executable, '-B', '-X', 'utf8', '-c', helper], stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
while True:
    pass
""",
    "normal": """def calculate():
    time.sleep(.05)
    Path("线程已完成").write_text("OK")
t = threading.Thread(target=calculate)
t.start()
arm.wait(.06)
t.join()
print("常规线程与仿真完成", arm.state()["time"])
""",
}


class ProcessHandle:
    """已经从当前临时工程收到的真实 PID。后续操作始终使用这个内核对象。"""
    def __init__(self, pid):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)]*4)]
        kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel = kernel
        self.value = kernel.OpenProcess(0x100000 | 0x1000 | 0x0001, False, pid)  # SYNCHRONIZE, QUERY_LIMITED, TERMINATE
        if not self.value:
            raise ctypes.WinError(ctypes.get_last_error())

    def exited(self, ms):
        status = self.kernel.WaitForSingleObject(self.value, ms)
        if status not in (0, 258):
            raise ctypes.WinError(ctypes.get_last_error())
        return status == 0

    def kill(self):
        if not self.exited(0):
            if not self.kernel.TerminateProcess(self.value, 87):
                raise ctypes.WinError(ctypes.get_last_error())
            assert self.exited(3000)

    def cpu_ms(self):
        times = [wintypes.FILETIME() for _ in range(4)]
        if not self.kernel.GetProcessTimes(self.value, *(ctypes.byref(t) for t in times)):
            raise ctypes.WinError(ctypes.get_last_error())
        return sum((t.dwHighDateTime<<32) + t.dwLowDateTime for t in times[2:])/10000

    def close(self):
        self.kernel.CloseHandle(self.value)


def wait_for(action, process):
    deadline = monotonic()+30
    while monotonic()<deadline:
        value = action()
        if value:
            return value
        if process.poll() is not None:
            raise AssertionError(f"脚本提前退出 {process.returncode}")
        sleep(.02)
    raise TimeoutError("等待临时试验工程的就绪标识超时")


def record_events(path):
    # Abruptly terminating the writer can leave the final line incomplete.
    lines = path.read_bytes().splitlines(keepends=True)
    return [json.loads(line) for line in lines if line.endswith(b"\n")]


def cli(project):
    return [sys.executable,"-B","-X","utf8",str(ROOT/"main.py"),str(project),
            "--no-render","--script","scripts/probe.py","--record"]


def experiment(base, mode):
    project = base / mode
    shutil.copytree(ROOT/"examples/bench", project, ignore=shutil.ignore_patterns("runs","__pycache__"))
    (project/"scripts"/"probe.py").write_text(HEADER+BODIES[mode], "utf8")
    # stdout/stderr files keep waiting for process exit independent of pipe inheritance.
    transcript = project/"控制台.txt"
    with ExitStack() as stack:
        out = stack.enter_context(transcript.open("wb"))
        proc = subprocess.Popen(cli(project),cwd=base, stdin=subprocess.PIPE, stdout=out, stderr=out)
        stack.callback(proc.stdin.close)
        stack.callback(lambda: (proc.kill(), proc.wait(3)) if proc.poll() is None else None)
        marker = project/"正在运行"
        wait_for(marker.exists, proc)
        parent_pid, worker_pid = json.loads(marker.read_text("ascii"))
        owner = ProcessHandle(parent_pid)
        stack.callback(owner.close)
        stack.callback(owner.kill)
        worker = ProcessHandle(worker_pid)
        stack.callback(worker.close)
        stack.callback(worker.kill)
        record, = (project/"runs").glob("*.jsonl")
        if mode == "normal":
            assert proc.wait(10)==0 and worker.exited(500)
            assert (project/"线程已完成").read_text()=="OK"
            assert record_events(record)[-1]["result"]=="脚本完成"
            return dict(host_pid=parent_pid, worker_pid=worker_pid, normal_exit=True, thread_completed=True)
        if mode == "input":
            wait_for(lambda:b"WAITER_INPUT" in transcript.read_bytes(),proc)
        if mode == "native_hold":
            wait_for((project/"进入原生函数").exists,proc)
        if mode == "independent":
            wait_for((project/"独立开始").exists,proc)
        if mode in ("wait","rpc_recovery"):
            wait_for(lambda:any(row["event"]=="sample" and row["t"]>=.04 for row in record_events(record)),proc)
        held = project/"模拟输入设备.handle"
        try:
            held.rename(project/"不应能够移动.handle")
        except PermissionError:
            pass
        else:
            raise AssertionError("测试文件未由正在运行的脚本持有")
        started = perf_counter()
        cpu = worker.cpu_ms()
        owner.kill()
        exited = worker.exited(1400)
        elapsed = perf_counter()-started
        cpu_delta = worker.cpu_ms()-cpu
        # If the regression occurs, record it and reap only this worker before leaving the test.
        worker.kill()
        proc.wait(3)
        events = record_events(record)
        assert events[0]["event"]=="start" and not any(r["event"]=="end" for r in events)
        held.rename(project/"已释放.handle")
        result = dict(host_pid=parent_pid, worker_pid=worker_pid, worker_exited_within_1400ms=exited,
                      observed_wait_ms=round(elapsed*1000,1),worker_cpu_delta_ms=round(cpu_delta,1),
                      end_event=False, resource_held_before=True, test_cleanup_needed=not exited)
        if mode=="busy":
            original = record.read_bytes()
            (project/"scripts/probe.py").write_text('arm.wait(.04)\nprint("新回合")\n',"utf8")
            rerun = subprocess.run(cli(project),cwd=base, stdin=subprocess.DEVNULL,capture_output=True,timeout=20)
            assert rerun.returncode==0,rerun.stderr
            second, = set((project/"runs").glob("*.jsonl"))-{record}
            assert record.read_bytes()==original and record_events(second)[-1]["result"]=="脚本完成"
            result["rerun_kept_incomplete_log"] = True
        record.rename(record.with_suffix(".已释放.jsonl"))
        if mode == "independent":
            marker = project/"独立完成"
            deadline = monotonic()+4
            while not marker.exists() and monotonic()<deadline:
                sleep(.02)
            assert marker.exists(), "用户显式启动的独立程序没有完成"
            result["separate_program_completed"] = True
        return result


def detached_launcher(base):
    project = base/"外层启动器先退出"
    shutil.copytree(ROOT/"examples/bench",project,ignore=shutil.ignore_patterns("runs","__pycache__"))
    body = """from pathlib import Path
import time
started = time.monotonic()
while not Path("允许继续").exists() and time.monotonic()-started<5:
    time.sleep(.02)
assert Path("允许继续").exists()
arm.wait(.06)
"""
    (project/"scripts/probe.py").write_text(HEADER+body,"utf8")
    wrapper = ("import subprocess, sys; "
               "subprocess.Popen(sys.argv[1:],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,"
               "stderr=subprocess.DEVNULL);")
    outer = subprocess.run([sys.executable,"-c",wrapper,*cli(project)],cwd=base,
                           stdin=subprocess.DEVNULL,capture_output=True,timeout=10)
    assert outer.returncode==0,outer.stderr
    marker = project/"正在运行"
    deadline = monotonic()+10
    while not marker.exists() and monotonic()<deadline:
        sleep(.02)
    host_pid, worker_pid = json.loads(marker.read_text("ascii"))
    with ExitStack() as stack:
        host = ProcessHandle(host_pid)
        stack.callback(host.close)
        stack.callback(host.kill)
        worker = ProcessHandle(worker_pid)
        stack.callback(worker.close)
        stack.callback(worker.kill)
        (project/"允许继续").touch()
        assert host.exited(8000) and worker.exited(500)
    log, = (project/"runs").glob("*.jsonl")
    end = record_events(log)[-1]
    assert end["result"]=="脚本完成" and end["t"]==.06
    return dict(host_pid=host_pid,worker_pid=worker_pid,outer_exit_code=outer.returncode,
                result=end["result"],time_s=end["t"])


def staged_worker(root, *args):
    sys.path.insert(0,str(ROOT))
    from studio.scripting import _worker
    (root/"worker.pid").write_text(str(os.getpid()),"ascii")
    _worker(*args)


def startup_owner(root):
    from multiprocessing import get_context
    ctx = get_context("spawn")
    owner,child = ctx.Pipe()
    keyboard,input_child = ctx.Pipe()
    p = ctx.Process(target=staged_worker,args=(root,child,str(root/"entry.py"),root,(),input_child),daemon=True)
    p.start()
    child.close()
    input_child.close()
    (root/"owner.pid").write_text(str(os.getpid()),"ascii")
    # Pause the host precisely between spawning the worker and assigning its lifetime guard.
    sleep(12)
    owner.close()
    keyboard.close()


def before_user_code(base):
    root = base/"启动挂接期间"
    root.mkdir()
    (root/"entry.py").write_text("from pathlib import Path\nPath('已执行用户代码').touch()\n","utf8")
    command = [sys.executable,"-B",str(Path(__file__).resolve()),"--startup-owner",str(root)]
    with subprocess.Popen(command,cwd=base,stdin=subprocess.DEVNULL) as proc, ExitStack() as stack:
        def pid_ready(name):
            path=root/(name+".pid")
            return path.is_file() and path.stat().st_size>0
        wait_for(lambda: pid_ready("worker") and pid_ready("owner"),proc)
        pids = {name:int((root/(name+".pid")).read_text("ascii")) for name in ("owner","worker")}
        handles = {name:ProcessHandle(pid) for name,pid in pids.items()}
        for handle in handles.values():
            stack.callback(handle.close)
            stack.callback(handle.kill)
        sleep(.12)
        started = perf_counter()
        handles["owner"].kill()
        exited = handles["worker"].exited(1400)
        assert proc.wait(3)!=0
        entered = (root/"已执行用户代码").exists()
        return dict(host_pid=pids["owner"],worker_pid=pids["worker"],worker_exited_within_1400ms=exited,
                    user_code_started=entered,observed_wait_ms=round((perf_counter()-started)*1000,1))


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--startup-owner",type=Path,help=argparse.SUPPRESS)
    args = parser.parse_args()
    if os.name!="nt":
        parser.error("本检查通过 Windows 进程句柄验证意外退出")
    if args.startup_owner:
        startup_owner(args.startup_owner)
        raise SystemExit()
    with TemporaryDirectory(prefix="ArmStudio 脚本宿主退出 ") as folder:
        result = {mode:experiment(Path(folder),mode) for mode in BODIES}
        result["outer_launcher_only"] = detached_launcher(Path(folder))
        result["during_startup"] = before_user_code(Path(folder))
    text = json.dumps(result,ensure_ascii=False,indent=2)+"\n"
    if args.report:
        args.report.write_text(text,"utf8")
    print(text,end="")
    assert all(item.get("worker_exited_within_1400ms",True) for item in result.values()), "突停后仍有工作进程存活"
    assert not result["during_startup"]["user_code_started"], "宿主建立绑定前执行了用户代码"
