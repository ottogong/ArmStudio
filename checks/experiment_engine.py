"""真实独立解释器的互斥、取消、超时、异常退出与断点恢复。只使用临时目录。"""
import argparse
import json
import os
from pathlib import Path
from random import Random
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.experiments import engine, storage
from studio.experiments.cases import case_seed


def until(predicate, seconds=15):
    end = monotonic() + seconds
    while not predicate():
        if monotonic() > end:
            raise TimeoutError("等待实验状态超时")
        sleep(.015)


def finished(task, status="completed", timeout=20):
    task.join(timeout)
    if task.is_alive():
        task.cancel()
        task.join(4)
        raise TimeoutError("实验未按期结束")
    assert task.status == status, (task.status, task.error)
    assert not engine.is_running(task.root)
    meta = storage.load(task.root)
    rows = list(storage.results(task.root))
    assert meta["status"] == status and meta["completed"] == task.completed == len(rows)
    assert len({r["key"] for r in rows}) == len(rows)
    return sorted(rows, key=lambda row: row["case_id"])


def create(folder, body, **config):
    script = folder / "source" / "试验.py"
    script.parent.mkdir(exist_ok=True)
    script.write_text(body, encoding="utf-8")
    return storage.create(folder / "experiments", name="中断与恢复", script=script, seed=45, **config)


def locked(root):
    try:
        extra = engine.start(root)
    except RuntimeError:
        return
    extra.cancel()
    extra.join(3.)
    raise AssertionError("第二个调度者取得了同一个目录的写权限")


def interruptions(folder):
    root = create(folder, """
import os, time
def generate(case):
    return {"index": int(case.id), "random_seed": case.seed}

def run(arm, case):
    index = case.inputs["index"]
    if index == 2:
        time.sleep(12)
    if index == 3:
        os._exit(23)
    if index == 4:
        raise ValueError("单个脚本异常")
    os.write(1, b"ignore native stdout")
    return {"success": True, "pid": os.getpid()}
""", count=9, workers=2, timeout=1.5)
    rows = finished(engine.start(root))
    assert [r["status"] for r in rows] == ["success", "timeout", "crash", "error"] + ["success"] * 5, rows
    assert all(r["inputs"] == {"index": int(r["case_id"]), "random_seed": r["seed"]} for r in rows)
    assert "单个脚本异常" in rows[3]["traceback"]
    assert rows[1]["wall_s"] < 4.
    return [r["status"] for r in rows]


def controls(folder):
    root = create(folder, """
import time
def run(arm, case):
    time.sleep(.09)
    return {"success": True}
""", count=24, workers=2, timeout=6.)
    task = engine.start(root)
    try:
        locked(root)
        until(lambda: task.completed >= 1)
        task.pause()
        until(lambda: task.status == "paused")
        frozen = task.completed
        elapsed = storage.load(root)["elapsed_s"]
        sleep(.26)
        assert frozen == task.completed < 24
        assert storage.load(root)["elapsed_s"] == elapsed
        task.resume()
        until(lambda: task.completed > frozen)
        scratch = [Path(s.scratch.name) for s in task.slots]
    finally:
        task.cancel()
    rows = finished(task, "cancelled")
    assert not any(path.exists() for path in scratch)
    assert 0 < len(rows) < 24
    prefix = (root / "results.jsonl").read_bytes()
    resumed = finished(engine.start(root))
    assert len(resumed) == 24 and (root / "results.jsonl").read_bytes().startswith(prefix)
    assert engine.run(root) == root and list(sorted(storage.results(root), key=lambda r: r["key"])) == resumed
    return dict(paused_at=frozen, cancelled_at=len(rows), resumed=len(resumed))


def boundaries(folder):
    root = create(folder, """
import os, threading, time
from pathlib import Path
def generate(case):
    return {"id": case.id}
def run(arm, case):
    if case.id == "00001":
        def exit_later():
            time.sleep(.45)
            os._exit(51)
        threading.Thread(target=exit_later, daemon=True).start()
        time.sleep(.2)
    return True
""", count=3, workers=1, timeout=3.)
    task = engine.start(root)
    try:
        until(lambda: any(s.job and s.job.get("inputs") for s in list(task.slots)))
        task.pause()
        until(lambda: task.status == "paused")
        assert task.completed == 1
        slot = next(iter(task.slots))
        until(lambda: slot.process.poll() is not None)
        task.resume()
        rows = finished(task)
    finally:
        if task.is_alive():
            task.cancel()
            task.join(4)
    assert [r["status"] for r in rows] == ["success"] * 3

    # A key can be identical in two batches with different seeds. Never
    # silently merge rows from another configuration during recovery.
    sink = root / "results.jsonl"
    invalid = dict(rows[0], seed=rows[0]["seed"] ^ 1)
    line = (json.dumps(invalid) + "\n").encode()
    sink.write_bytes(line)
    task = engine.start(root)
    task.join(5)
    assert task.status == "error" and not task.is_alive() and "种子" in task.error
    assert sink.read_bytes() == line and not engine.is_running(root)

    # An imported fixed case must retain its original input too.
    frozen = storage.replay(root, rows[0])
    wrong = dict(rows[0], inputs={"id": "00005"})
    (frozen / "results.jsonl").write_text(json.dumps(wrong) + "\n")
    task = engine.start(frozen)
    task.join(5)
    assert task.status == "error" and not task.is_alive() and "固定输入" in task.error

    fresh = storage.copy_config(root, workers=2)
    early = engine.start(fresh)
    early.pause()
    until(lambda: early.status == "paused")
    early.cancel()
    assert finished(early, "cancelled") == []
    return dict(idle_exit_replaced=True, wrong_seed_rejected=True, wrong_input_rejected=True,
                cancelled_while_paused=True)


def owner(root):
    task = engine.start(root)
    def in_second():
        return any(s.job and s.job["case_id"] == "00002" and s.job.get("inputs")
                   for s in list(task.slots))
    until(in_second)
    slot = next(iter(task.slots))
    (root / "running.json").write_text(
        json.dumps([slot.process.pid, slot.pid, slot.scratch.name]), encoding="utf-8")
    task.join(30.)


def alive(pid):
    if os.name == "nt":
        import ctypes as ct
        from ctypes import wintypes as wt
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        kernel.OpenProcess.restype = wt.HANDLE
        kernel.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
        kernel.CloseHandle.argtypes = [wt.HANDLE]
        handle = kernel.OpenProcess(0x100000, False, pid)
        if not handle:
            return False
        try:
            return kernel.WaitForSingleObject(handle, 0) == 258
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = Path(f"/proc/{pid}/stat")
    return not stat.is_file() or stat.read_text().split(") ")[1][0] != "Z"


def parent_exit(folder):
    root = create(folder, """
import time
def generate(case):
    return {"id": case.id}
def run(arm, case):
    if case.id == "00002":
        time.sleep(1.8)
    return {"success": True}
""", workers=1, count=4, timeout=6.)
    parent = subprocess.Popen([sys.executable, "-B", "-X", "utf8", __file__, "--owner", str(root)],
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    marker = root / "running.json"
    try:
        until(lambda: marker.is_file() and marker.stat().st_size)
        launcher, pid, scratch = json.loads(marker.read_bytes())
        locked(root)
        assert alive(launcher) and alive(pid) and engine.is_running(root)
    finally:
        parent.kill()
        parent.wait(5)
    until(lambda: not alive(launcher) and not alive(pid), 4)
    assert not engine.is_running(root)
    assert storage.load(root)["status"] == "running"
    path = root / "results.jsonl"
    prefix = path.read_bytes()
    assert len(list(storage.results(root))) == 1
    with path.open("ab") as stream:
        stream.write(b'{"key": "00002')
    assert len(list(storage.results(root))) == 1
    rows = finished(engine.start(root))
    assert len(rows) == 4 and all(r["status"] == "success" for r in rows)
    assert path.read_bytes().startswith(prefix)
    assert not Path(scratch).exists()
    return dict(orphan_killed=True, separate_launcher=launcher!=pid, stale_lock_released=True,
                partial_line_repaired=True, resumed=len(rows))


def budgets(folder):
    root = create(folder, """
def run(arm, case):
    if case.id == "00001":
        data = bytearray(192 * 1024 * 1024)
    return {"success": True}
""", count=2, workers=1, memory_mb=128)
    rows = finished(engine.start(root))
    assert rows[0]["status"] in ("error", "crash") and rows[1]["status"] == "success", rows
    root = create(folder, """
def generate(case):
    return {"text": "x" * 330000}
def run(arm, case):
    return {"success": True}
""", count=5, workers=1, disk_mb=1)
    task = engine.start(root)
    committed = finished(task, "error")
    size = (root / "results.jsonl").stat().st_size + storage.load(root)["snapshot_bytes"]
    assert "磁盘" in task.error and len(committed) == 3 and size <= 1024 * 1024
    return dict(memory_failure=rows[0]["status"], next_case=rows[1]["status"], budget_bytes=size)


def working_set(pid):
    if os.name == "nt":
        import ctypes as ct
        from ctypes import wintypes as wt

        class Counters(ct.Structure):
            _fields_ = [("cb", wt.DWORD), ("faults", wt.DWORD), ("peak", ct.c_size_t),
                        ("rss", ct.c_size_t), ("other", ct.c_size_t * 6)]

        kernel = ct.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        kernel.OpenProcess.restype = wt.HANDLE
        kernel.CloseHandle.argtypes = [wt.HANDLE]
        kernel.GetProcessAffinityMask.argtypes = [wt.HANDLE, ct.c_void_p, ct.c_void_p]
        handle = kernel.OpenProcess(0x0410, False, pid)
        if handle:
            try:
                mem = Counters(cb=ct.sizeof(Counters))
                cpus, mask = ct.c_size_t(), ct.c_size_t()
                if (ct.windll.psapi.GetProcessMemoryInfo(wt.HANDLE(handle), ct.byref(mem), mem.cb)
                        and kernel.GetProcessAffinityMask(handle, ct.byref(cpus), ct.byref(mask))):
                    return mem.rss, cpus.value.bit_count()
            finally:
                kernel.CloseHandle(handle)
    elif sys.platform.startswith("linux"):
        try:
            data = Path(f"/proc/{pid}/statm").read_text().split()
            return int(data[1]) * os.sysconf("SC_PAGE_SIZE"), len(os.sched_getaffinity(pid))
        except (OSError, IndexError):
            pass
    return 0, 0


def stress(folder):
    n, seed = 10000, 12345
    workers = min(4, engine.recommend_workers())
    root = storage.create(folder / "experiments", name="轻量压力测试",
                          script=ROOT / "examples/experiments/minimal.py",
                          seed=seed, count=n, workers=workers)
    peaks = {}
    max_parent = max_workers = max_total = max_launchers = samples = 0
    started = monotonic()
    task = engine.start(root)
    try:
        while task.is_alive():
            parent = working_set(os.getpid())[0]
            total = launchers = 0
            for slot in list(task.slots):
                if not slot.ready:
                    continue
                pid = slot.pid
                if slot.process.pid != pid:
                    launchers += working_set(slot.process.pid)[0]
                rss, cpus = working_set(pid)
                if rss > 0:
                    assert cpus == 1, cpus
                    peaks[pid] = max(peaks.get(pid, 0), rss)
                    total += rss
            max_parent = max(max_parent, parent)
            max_workers = max(max_workers, total)
            max_launchers = max(max_launchers, launchers)
            max_total = max(max_total, total + parent + launchers)
            samples += 1
            task.join(.1)
            assert monotonic() - started < 240
    finally:
        if task.is_alive():
            task.cancel()
            task.join(5)
    duration = monotonic() - started
    assert task.status == "completed" and task.completed == n, task.error
    if os.name == "nt" or sys.platform.startswith("linux"):
        assert len(peaks) == workers and max_parent > 0
    seen, passed = set(), 0
    for row in storage.results(root):
        index = int(row["case_id"])
        assert 1 <= index <= n and index not in seen
        seen.add(index)
        value = Random(case_seed(seed, index)).random()
        assert row["inputs"] == {"value":value} and row["output"] == value
        assert row["status"] == ("success" if value >= .5 else "failure")
        passed += row["success"]
    assert len(seen) == n
    return dict(example="minimal.py", seed=seed, count=n, workers=workers,
                success=passed, failure=n-passed, verified_inputs=len(seen),
                wall_s=round(duration, 3), cases_per_s=round(n/duration, 1),
                memory_samples=samples, sample_interval_s=.1,
                max_sampled_rss_bytes=dict(parent=max_parent, launchers=max_launchers, workers=max_workers,
                                           combined=max_total, per_worker=sorted(peaks.values())),
                results_bytes=(root / "results.jsonl").stat().st_size,
                experiment_bytes=sum(p.stat().st_size for p in root.rglob("*") if p.is_file()))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stress", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    started = monotonic()
    with TemporaryDirectory(prefix="ArmStudio-engine-check-") as folder:
        base = Path(folder)
        output = dict(interruptions=interruptions(base), controls=controls(base), boundaries=boundaries(base),
                      parent_exit=parent_exit(base), budgets=budgets(base))
        if args.stress:
            output["stress"] = stress(base)
    output.update(platform=sys.platform, python=sys.version.split()[0])
    output["wall_s"] = round(monotonic() - started, 3)
    report = json.dumps(output, ensure_ascii=False, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(report+"\n", encoding="utf-8")
    print(report)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--owner":
        owner(Path(sys.argv[2]))
    else:
        main()
