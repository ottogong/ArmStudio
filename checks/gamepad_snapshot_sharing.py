"""用独立标准库进程保持真实快照句柄，检查新旧文件、第三方拒绝、采样年龄和文件清理。"""
import argparse
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep


APP = Path(__file__).resolve().parents[1]


def load_exchange(module_dir):
    sys.path.insert(0, str(module_dir))
    import gamepad_exchange
    return gamepad_exchange


def subscriber(module_dir, path):
    ex = load_exchange(module_dir)
    print("ready", flush=True)
    assert input() == "open"
    with ex.open_snapshot(path) as held:
        print("held", flush=True)
        assert input() == "read"
        old = json.load(held)
        new = asdict(ex.SnapshotReader(path).read())
        print(json.dumps([old, new]), flush=True)


@contextmanager
def external_handle(path, sharing):
    import ctypes
    from ctypes import wintypes as wt
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wt.LPCWSTR,wt.DWORD,wt.DWORD,wt.LPVOID,wt.DWORD,wt.DWORD,wt.HANDLE]
    kernel.CreateFileW.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    h = kernel.CreateFileW(str(path), 0x80000000, sharing, None, 3, 128, None)
    if h == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        kernel.CloseHandle(h)


def refused(ex, folder, writer):
    path = writer.path
    results = {}
    for name, flags in (("exclusive", 0), ("read_write_without_delete", 3)):
        original = path.read_bytes()
        seq, stamp = writer.seq, writer.stamp
        with external_handle(path, flags):
            start = monotonic()
            try:
                writer.publish({"RX": -.8}, True)
            except PermissionError as exc:
                results[name] = dict(winerror=exc.winerror, elapsed_ms=round(1000*(monotonic()-start), 2))
            else:
                raise AssertionError("第三方持有不允许替换的句柄时发布仍然成功")
        assert original == path.read_bytes() and (writer.seq, writer.stamp) == (seq, stamp)
        assert list(folder.iterdir()) == [path]
    # Suspend this specific fallback syscall path, as a slow scheduler / filesystem could do.
    original_replace = ex.replace_snapshot
    def delayed(src, dest, *, before_shared_replace):
        def resume():
            sleep(.3)
            before_shared_replace()
        original_replace(src, dest, before_shared_replace=resume)
    ex.replace_snapshot = delayed
    try:
        with ex.open_snapshot(path):
            try:
                writer.publish({"LX":1},True)
            except ValueError as exc:
                assert "250 ms" in str(exc)
            else:
                raise AssertionError("已等待超过 250 ms 的旧样本仍被发布")
    finally:
        ex.replace_snapshot = original_replace
    assert original == path.read_bytes() and writer.seq == seq
    try:
        ex.SnapshotReader(path).read()
    except ValueError as exc:
        assert "已过期" in str(exc)
    else:
        raise AssertionError("第三方拒绝期间被拒绝的新写入冒充了新鲜心跳")
    fresh = writer.publish({}, False)
    assert not fresh.enable and ex.SnapshotReader(path).read() == fresh
    return dict(nonsharing=results, blocked_fallback_rejected_after_250ms=True,
                sequence_and_previous_bytes_preserved=True, fresh_neutral_seq=fresh.seq)


def actual_tape(module_dir, ex, folder):
    tape = module_dir.parent/"examples/bench/input/recordings/keyboard-demo.pad.json"
    path = folder/"回放现场.json"
    args = [sys.executable, "-I", "-S", "-B", "-X", "utf8", module_dir/"gamepad_tape.py", tape, path, "--lead", ".35"]
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as playback:
        try:
            started = json.loads(playback.stdout.readline())
            assert started["event"] == "started"
            with ex.open_snapshot(path) as old:
                reader = ex.SnapshotReader(path)
                active = []
                while playback.poll() is None:
                    frame = reader.read()
                    if frame.enable:
                        active.append(frame.seq)
                    sleep(.012)
                initial = json.load(old)
            assert playback.returncode == 0, playback.stderr.read()
            assert json.loads(playback.stdout.readline()) == {"event":"stopped"}
            final = ex.SnapshotReader(path).read()
            assert initial["session"] == final.session == started["session"] and not initial["enable"] and not final.enable
            assert active and min(active) > initial["seq"] and max(active) < final.seq
            return dict(held_initial_seq=initial["seq"], distinct_active_frames=len(set(active)),
                        final_neutral_seq=final.seq, session_matched=True, isolated_publisher_exit=0)
        finally:
            if playback.poll() is None:
                playback.kill()


def failed_claim(module_dir, ex, folder):
    take = module_dir.parent/"examples/bench/input/recordings/keyboard-demo.pad.json"
    path = folder/"无法接管的输入.json"
    marker = Path(str(path)+".armstudio-playback.json")
    original = ex.Publisher(path).publish({},False)
    raw = path.read_bytes()
    sleep(.30)
    for prior_marker in (None, json.dumps({"schema":"armstudio.gamepad-playback/v1","session":original.session},
                                         indent=3).encode() + b"\r\n"):
        if prior_marker is not None:
            marker.write_bytes(prior_marker)
        with external_handle(path, 3):
            run = subprocess.run([sys.executable,"-I","-S","-B",module_dir/"gamepad_tape.py",take,path,"--lead",".2"],
                                 stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=8)
        assert run.returncode == 1 and "WinError 32" in json.loads(run.stderr)["error"]
        assert path.read_bytes() == raw and (marker.read_bytes() if marker.exists() else None) == prior_marker
    return dict(denied_playbacks=2, previous_input_exact=True, previous_marker_exact=True, absent_marker_undone=True)


def brief_unavailability(ex, folder):
    path = folder/"切换时的文件名.json"
    writer = ex.Publisher(path)
    reader = ex.SnapshotReader(path)
    writer.publish({}, False)
    reader.read()
    path.unlink()
    opens = 0
    original_open = ex.open_snapshot
    def after_missing(p):
        nonlocal opens
        opens += 1
        try:
            return original_open(p)
        except FileNotFoundError:
            writer.publish({"RX":.2}, True)
            raise
    ex.open_snapshot = after_missing
    try:
        recovered = reader.read()
    finally:
        ex.open_snapshot = original_open
    assert opens == 2 and recovered.seq == 2 and recovered.axes["RX"] == .2
    path.unlink()
    try:
        reader.read()
    except ValueError as exc:
        assert "不存在" in str(exc)
    else:
        raise AssertionError("持续无文件时不应返回缓存")
    return dict(opens_to_recover=opens, recovered_seq=2, sustained_missing_refused=True)


def check(module_dirs, tape_runs):
    ex = load_exchange(module_dirs[0])
    with TemporaryDirectory(prefix="ArmStudio 快照共享 ") as tmp, ExitStack() as stack:
        folder = Path(tmp)
        path = folder/"控制 🦾.json"
        writer = ex.Publisher(path)
        processes = []
        for directory in module_dirs:
            argv = [sys.executable,"-I","-S","-B","-X","utf8",__file__,"--subscriber",str(directory),str(path)]
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf8")
            def stop(p=proc):
                if p.poll() is None:
                    p.kill()
                p.wait(5)
                for stream in (p.stdin,p.stdout,p.stderr):
                    stream.close()
            stack.callback(stop)
            assert proc.stdout.readline().strip() == "ready"
            processes.append(proc)
        first = writer.publish({}, False)
        for proc in processes:
            proc.stdin.write("open\n")
            proc.stdin.flush()
            assert proc.stdout.readline().strip() == "held"
        original = path.read_bytes()
        legacy_error = None
        if os.name == "nt":
            old = folder/"前版写法.tmp"
            old.write_bytes(b"pending")
            try:
                os.replace(old, path)
            except PermissionError as exc:
                legacy_error = exc.winerror
            else:
                raise AssertionError("当前文件系统在持有共享读者时已允许旧替换写法")
            finally:
                old.unlink(missing_ok=True)
            assert path.read_bytes() == original
        reader = ex.SnapshotReader(path)
        for i in range(30):
            fresh = writer.publish({"LX": (i-15)/16, "RY": (15-i)/16}, i%2 == 0)
            assert reader.read() == fresh
        for proc in processes:
            proc.stdin.write("read\n")
            proc.stdin.flush()
        for proc in processes:
            old, new = json.loads(proc.stdout.readline())
            assert old == asdict(first) and new == asdict(fresh) and proc.wait(10) == 0
        result = dict(platform=sys.platform, python=sys.version.split()[0], readers=len(processes),
                      held_old_seq=first.seq, concurrent_replacements=30, latest_seq=fresh.seq,
                      complete_old_and_new=True, old_replace_winerror=legacy_error)
        if os.name == "nt":
            result["third_party"] = refused(ex, folder, writer)
            runs = []
            for i in range(tape_runs):
                playback_folder = folder/f"正常录像 {i+1}"
                playback_folder.mkdir()
                runs.append(actual_tape(module_dirs[0], ex, playback_folder))
            result["tape_runs"] = runs
            result["failed_claim"] = failed_claim(module_dirs[0], ex, folder)
            result["brief_unavailability"] = brief_unavailability(ex, folder)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subscriber", nargs=2, type=Path)
    parser.add_argument("--modules", nargs=2, type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--tape-runs", type=int, default=1)
    args = parser.parse_args()
    if args.subscriber:
        subscriber(*args.subscriber)
    else:
        dirs = args.modules or [APP/"studio", APP.parent/"状态机/block_sandbox"]
        if not 1 <= args.tape_runs <= 100:
            parser.error("--tape-runs 应在 1 至 100 之间")
        result = check(dirs, args.tape_runs)
        text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
        if args.report:
            args.report.write_text(text, encoding="utf8")
        print(text, end="")
