"""在非输入 Windows 桌面验证一个实际便携 ZIP 的 SDL / MuJoCo / 手柄录像三个进程。"""
import argparse
from contextlib import contextmanager, ExitStack
import ctypes as ct
from ctypes import wintypes as wt
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import traceback
from zipfile import ZipFile

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent))
from portable_runtime import exe_of


def sha(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def wait(fetch, seconds, label):
    end = monotonic() + seconds
    while monotonic() < end:
        if result := fetch():
            return result
        sleep(.02)
    raise TimeoutError(label)


class Window:
    def __init__(self, name):
        self.u = u = ct.WinDLL("user32", use_last_error=True)
        self.k = k = ct.WinDLL("kernel32", use_last_error=True)
        self.cb = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        u.EnumWindows.argtypes = [self.cb, wt.LPARAM]
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ct.POINTER(wt.DWORD)]
        u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ct.c_int]
        u.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ct.c_int]
        u.IsWindowVisible.argtypes = [wt.HWND]
        u.GetThreadDesktop.argtypes = [wt.DWORD]
        u.GetThreadDesktop.restype = wt.HANDLE
        u.GetUserObjectInformationW.argtypes = [wt.HANDLE, ct.c_int, ct.c_void_p, wt.DWORD, ct.POINTER(wt.DWORD)]
        u.OpenInputDesktop.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        u.OpenInputDesktop.restype = wt.HANDLE
        u.CloseDesktop.argtypes = [wt.HANDLE]
        u.SetFocus.argtypes = u.SetActiveWindow.argtypes = [wt.HWND]
        u.SetFocus.restype = u.GetFocus.restype = u.SetActiveWindow.restype = wt.HWND
        u.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
        self.tid = k.GetCurrentThreadId()
        self.desktop = self.desktop_name(u.GetThreadDesktop(self.tid))
        assert self.desktop == name and name.startswith("ArmStudio-check-")
        # No SwitchDesktop, SetForegroundWindow, SendInput, or foreground thread attachment.
        active = u.OpenInputDesktop(0, False, 1)
        self.is_input_desktop = None
        if active:
            try:
                self.is_input_desktop = self.desktop_name(active) == self.desktop
                assert not self.is_input_desktop
            finally:
                u.CloseDesktop(active)

    def desktop_name(self, handle):
        buf = ct.create_unicode_buffer(256)
        size = wt.DWORD()
        if not self.u.GetUserObjectInformationW(handle, 2, buf, ct.sizeof(buf), ct.byref(size)):
            raise ct.WinError(ct.get_last_error())
        return buf.value

    def sdl(self, exe):
        result = []
        @self.cb
        def seen(hwnd, _):
            title = ct.create_unicode_buffer(160)
            self.u.GetWindowTextW(hwnd, title, len(title))
            if title.value == "Block Pushing Sandbox V0" and self.u.IsWindowVisible(hwnd):
                pid = wt.DWORD()
                thread = self.u.GetWindowThreadProcessId(hwnd, ct.byref(pid))
                if exe_of(pid.value) == exe and self.desktop_name(self.u.GetThreadDesktop(thread)) == self.desktop:
                    cls = ct.create_unicode_buffer(80)
                    self.u.GetClassNameW(hwnd, cls, len(cls))
                    result.append((hwnd, thread, pid.value, cls.value))
            return True
        self.u.EnumWindows(seen, 0)
        return result[0] if result else None

    @contextmanager
    def local_focus(self, hwnd, thread):
        # Create the monitor's own message queue before attaching *only* to the private SDL thread.
        self.u.PeekMessageW(ct.byref(wt.MSG()), None, 0, 0, 0)
        if not self.u.AttachThreadInput(self.tid, thread, True):
            raise ct.WinError(ct.get_last_error())
        try:
            self.u.SetActiveWindow(hwnd)
            self.u.SetFocus(hwnd)
            assert self.u.GetFocus() == hwnd, "私有桌面的 SDL 输入队列没有得到焦点"
            yield
        finally:
            self.u.AttachThreadInput(self.tid, thread, False)


def focus_take(root, work):
    """从随包短录像派生一个测试输入；仅在下一次真实状态转变前重复前一个已知采样。"""
    original = root/"examples/bench/input/recordings/keyboard-demo.pad.json"
    doc = read(original)
    frames = []
    offset = 0
    extensions = {}
    previous = None
    for stamp,axes,enabled in doc["frames"]:
        if previous is not None:
            before,on = previous
            name, repeats = None, 0
            if on and before[0] == 1 and not enabled:
                name, repeats = "J1_held", 70
            elif not on and enabled and axes[1] == -1:
                name, repeats = "released_and_centered", 32
            elif on and before[1] == -1 and not enabled:
                name, repeats = "J2_held", 12
            if repeats:
                assert name not in extensions
                for _ in range(repeats):
                    frames.append([frames[-1][0]+30_000_000,before,on])
                offset += repeats*30_000_000
                extensions[name] = repeats*30
        frames.append([stamp+offset,axes,enabled])
        previous = axes,enabled
    assert set(extensions) == {"J1_held","released_and_centered","J2_held"}
    doc.update(frames=frames, source={"kind":"keyboard","label":"包内键盘录像派生 · 窗口焦点验证延长保持"},
               ended="测试派生录像结束")
    path = work/"focus-hold.pad.json"
    write(path,doc)
    return path, dict(kind="derived_keyboard_hold",base_sha256=sha(original),sha256=sha(path),
                      added_hold_ms=extensions,frames=len(frames),duration_ns=frames[-1][0])


def sdl_events(argv):
    """只向本进程的 Pygame 队列投送窗口事件；J1/J2 始终由包内真实发布器驱动。"""
    assert argv[0] == "-u" and argv[2] == "sandbox" and "--compare-pad" in argv
    launcher = Path(argv[1]).resolve()
    folder = Path(argv[argv.index("--compare-pad")+1])
    assert launcher == Path(sys.executable).resolve().parents[1]/"sandbox-addon"/"launch.py"
    sys.path.insert(0, str(launcher.parent/"deps/Lib/site-packages"))
    os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
    import pygame
    def sample_rows():
        try:
            lines = (folder/"2d.jsonl").read_bytes().split(b"\n")[:-1]
        except FileNotFoundError:
            return []
        return [row for line in lines if (row := json.loads(line)).get("event") == "sample"]
    def post(event):
        assert pygame.event.post(pygame.event.Event(event))
        return pygame.event.event_name(event)
    def focus_events():
        try:
            wait(sample_rows, 48, "SDL 主循环未开始记录")
            events = [post(pygame.WINDOWFOCUSGAINED)]
            def held(phase):
                return [r for r in sample_rows() if r["phase"] == phase and r["source"]
                        and r["source"]["enable"] and r["source"]["axes"].get("LX") == 1.]
            def latest(phase, count):
                rows = held(phase)
                return rows[-1] if len(rows) >= count else None
            active = wait(lambda: latest("active",5), 18, "未收到第一段正向 J1 输入")
            events.append(post(pygame.WINDOWFOCUSLOST))
            paused = wait(lambda: latest("paused",3), 3, "持续使能时没有收到暂停帧")
            events.append(post(pygame.WINDOWFOCUSGAINED))
            locked = wait(lambda: latest("neutral",2), 4, "恢复焦点后未实见仍按使能的中立保护")
            def later(phase, after, enabled, ly):
                rows = [r for r in sample_rows() if r["phase"] == phase and r["source"] and
                        r["source"]["seq"] > after["source"]["seq"] and r["source"]["enable"] is enabled and
                        r["source"]["axes"]["LX"] == 0 and r["source"]["axes"]["LY"] == ly]
                return rows[0] if rows else None
            ready = wait(lambda: later("ready",locked,False,0), 5, "松键并回中后未实际进入 ready")
            second = wait(lambda: later("active",ready,True,-1), 4, "松开再回中后 J2 未响应")
            stages = {name:{"phase":r["phase"],"source":r["source"],"joints":r["joints"]}
                      for name,r in (("before_loss",active),("while_unfocused",paused),("held_after_regain",locked),
                                     ("released_and_centered",ready),("second_axis",second))}
            surface = pygame.display.get_surface().copy()
            pygame.image.save(surface, str(folder/"SDL-window.png"))
            write(folder/"focus-events.json", dict(events=events, observed_stages=stages, driver=pygame.display.get_driver(),
                  SDL_version=pygame.get_sdl_version(), pygame_version=pygame.version.ver, window_px=surface.get_size()))
        except BaseException:
            write(folder/"focus-events.json", dict(error=traceback.format_exc()))
    observer = Thread(target=focus_events, daemon=True)
    observer.start()
    sys.argv = argv[1:]
    try:
        runpy.run_path(str(launcher), run_name="__main__")
    finally:
        observer.join(timeout=2)


@contextmanager
def process_handle(kernel, pid):
    kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    kernel.GetExitCodeProcess.argtypes = [wt.HANDLE, ct.POINTER(wt.DWORD)]
    h = kernel.OpenProcess(0x1000, False, pid)
    if not h:
        raise ct.WinError(ct.get_last_error())
    try:
        yield h
    finally:
        kernel.CloseHandle(h)


def worker(root, work, desktop, injected):
    windows = Window(desktop)
    addon = root / "sandbox-addon"
    exe = (root / "runtime/python.exe").resolve()
    env = os.environ.copy()
    system = Path(os.environ["SystemRoot"]) / "System32"
    profile = work / "临时个人配置"
    env.update(PATH=str(system), PYTHONPATH=str(work/"无系统模块"), PYTHONHOME=str(work/"无系统解释器"),
               ARMSTUDIO_SETTINGS_DIR=str(profile), APPDATA=str(work/"Roaming"), LOCALAPPDATA=str(work/"Local"),
               PYTHONDONTWRITEBYTECODE="1", HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1")
    command = [str(system/"cmd.exe"), "/d", "/c", "双沙盒手柄联调.cmd", "--seconds", "16",
               "--result-file", str(work/"result.json"), "--stop-file", str(work/"stop")]
    sample = root/"examples/bench/input/recordings/keyboard-demo.pad.json"
    selection = dict(kind="bundled_keyboard", sha256=sha(sample))
    if injected:
        # Product's --sandbox-python accepts an external interpreter. This test adapter runs the
        # same package python + sandbox launcher and adds only the three private window events.
        wrapper = work/"private-sdl.cmd"
        wrapper.write_text('@echo off\n"%ARMSTUDIO_TEST_PYTHON%" -B -X utf8 "%ARMSTUDIO_TEST_FILE%" --sdl-events %*\n'
                           'exit /b %errorlevel%\n', encoding="ascii")
        env.update(ARMSTUDIO_TEST_PYTHON=str(exe), ARMSTUDIO_TEST_FILE=str(HERE))
        sample, selection = focus_take(root, work)
        command.extend(["--sandbox-python", str(wrapper), "--take", str(sample)])
    output = profile / "example-projects/V1_B125/runs/pad-compare"
    with (work/"launcher.log").open("wb") as log, subprocess.Popen(
            command, cwd=addon, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW) as pair:
        try:
            hwnd, thread, pid, cls = wait(lambda: windows.sdl(exe), 30, "找不到包内 SDL 窗口")
            assert cls == "pygame" or cls.startswith("SDL"), cls
            with windows.local_focus(hwnd, thread), ExitStack() as handles:
                folder = wait(lambda: next((p for p in output.glob("pad-*") if all(
                    (p/(side+".jsonl")).is_file() and (p/(side+".jsonl")).stat().st_size
                    for side in ("2d", "3d"))), None), 45, "未获得双方实际日志")
                headers = {}
                processes = {}
                for side in ("2d", "3d"):
                    with (folder/(side+".jsonl")).open(encoding="utf8") as f:
                        header = json.loads(next(f))
                    assert exe_of(header["pid"]) == exe
                    headers[side] = header
                    processes[side] = handles.enter_context(process_handle(windows.k, header["pid"]))
                assert headers["2d"]["pid"] == pid and headers["3d"]["pid"] != pid
                exit_code = pair.wait(timeout=40)
                exits = {}
                for side,h in processes.items():
                    code = wt.DWORD()
                    assert windows.k.GetExitCodeProcess(h, ct.byref(code))
                    exits[side] = code.value
                assert exits == {"2d": 0, "3d": 0}, exits
            assert exit_code == 0, (work/"launcher.log").read_text(encoding="utf8", errors="replace")
            assert Path(read(work/"result.json")["folder"]) == folder
        finally:
            if pair.poll() is None:
                (work/"stop").touch()
                pair.wait(timeout=15)
    assert windows.sdl(exe) is None
    events = [json.loads(line) for line in (folder/"publisher.log").read_text("utf8").splitlines()]
    assert events[0]["event"] == "started" and events[-1]["event"] == "stopped", events
    summary = read(folder/"summary.json")
    assert [events[0]["session"]] == summary["source_sessions"]
    for side,rec in summary["receivers"].items():
        assert rec["dropped"] == 0 and rec["header"] == headers[side], rec
        if side == "2d" and not injected:
            continue
        assert rec["final_target_value_deg"][1] > 3 and rec["final_target_value_deg"][3] < -2, rec
    assert summary["common_enabled_frames"] >= 4 and summary["conflicting_frames"] == 0, summary
    assert summary["receivers"]["2d"]["max_target_value_error_deg"] == 0
    assert summary["receivers"]["3d"]["max_target_value_error_deg"] > .2
    focus = {}
    if injected:
        shutil.copyfile(sample, folder/sample.name)
        focus = read(folder/"focus-events.json")
        assert "error" not in focus, focus
        assert focus["driver"] == "windows" and summary["common_active_frames"] >= 4
        rows = [json.loads(l) for l in (folder/"2d.jsonl").read_text("utf8").splitlines()][1:-1]
        lost = next(i for i,r in enumerate(rows) if r["phase"] == "paused" and r["source"]
                    and r["source"]["axes"]["LX"] == 1)
        resumed = next(i for i in range(lost+1, len(rows)) if rows[i]["phase"] == "active")
        protected = rows[lost:resumed]
        assert all(r["joints"] == protected[0]["joints"] for r in protected)
        assert any(r["phase"] == "neutral" and r["source"]["enable"] for r in protected)
        assert any(r["phase"] == "ready" and not r["source"]["enable"] for r in protected)
        assert rows[resumed]["source"]["axes"]["LY"] == -1
        stages = focus["observed_stages"]
        for stage in ("while_unfocused","held_after_regain","released_and_centered"):
            assert stages[stage]["joints"] == protected[0]["joints"]
        three = [json.loads(line) for line in (folder/"3d.jsonl").read_bytes().splitlines()]
        second = next(i for i,r in enumerate(three) if r.get("phase") == "active" and r.get("source")
                      and r["source"]["axes"]["LY"] == -1)
        assert any(r.get("phase") == "ready" and r.get("source") and not r["source"]["enable"]
                   and r["source"]["seq"] > stages["held_after_regain"]["source"]["seq"]
                   for r in three[:second]), "三维端未观察到 J2 前的中立使能准备"
        focus.update(held_steady_rows=len(protected), held_joints_deg=protected[0]["joints"],
                     release_and_recenter_before_second_axis=True)
    else:
        assert summary["common_active_frames"] == 0 and "paused" in summary["receivers"]["2d"]["phases"]
        assert summary["receivers"]["2d"]["final_target_value_deg"] == [0.,0.,0.,0.]
    return dict(folder=str(folder), tape=selection, desktop=windows.desktop, is_input_desktop=windows.is_input_desktop,
                win32_class=cls, win32_hwnd=hwnd, native_title="Block Pushing Sandbox V0", local_focus_verified=True,
                launcher_exit=exit_code, receiver_exit_codes=exits, closed_SDL_window=True, publisher_events=events,
                injected_private_window_events=focus,
                actual_packaged_receiver_pids={k: h["pid"] for k,h in headers.items()})


def verify(archive, work, records):
    from portable_gui_launcher import PrivateDesktop
    from paired_gamepad_view import check_raw
    actual = sha(archive)
    assert actual == Path(str(archive)+".sha256").read_text("utf8").split()[0].lower()
    with ZipFile(archive) as z:
        z.extractall(work)
    root = work / "ArmStudio"
    meta = read(root/"portable-manifest.json")
    addon = root/"sandbox-addon"
    lock = read(addon/"source-lock.json")
    inventory = read(addon/"files-sha256.json")
    assert set(inventory) == {p.relative_to(addon).as_posix() for p in addon.rglob("*")
                              if p.is_file() and p != addon/"files-sha256.json"}
    assert all(sha(addon/path) == digest for path,digest in inventory.items())
    assert meta["sandbox_addon"]["source_lock_sha256"] == sha(addon/"source-lock.json")
    for name in ("gamepad_exchange.py", "gamepad_trace.py"):
        digest = lock["legacy_sources_lf_sha256"][name]
        assert all(sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == digest
                   for path in (addon/"sandbox"/name, root/"studio"/name))
    diag = work/"worker.json"
    with PrivateDesktop() as desktop:
        desktop.start(root/"runtime/pythonw.exe", ["-B", "-X", "utf8", HERE, "--worker", root, work, desktop.name],
                      root, os.environ.copy())
        assert desktop.kernel.WaitForSingleObject(desktop.proc, 210000) == 0, "验收进程超时"
        cases = read(diag)
        if "error" in cases:
            if records:
                saved=records/"未通过的原记录"
                saved.mkdir(parents=True,exist_ok=False)
                shutil.copyfile(diag,saved/"worker.json")
                for name in ("ordinary","private_window_events"):
                    src=work/name
                    if not src.is_dir():continue
                    for p in src.rglob("*"):
                        if p.is_file() and p.name in {"launcher.log","publisher.log","2d.log","3d.log",
                                "2d.jsonl","3d.jsonl","summary.json","focus-events.json","paired.csv","input.json","focus-hold.pad.json"}:
                            dst=saved/name/p.relative_to(src)
                            dst.parent.mkdir(parents=True,exist_ok=True)
                            shutil.copyfile(p,dst)
                cases["saved_failure"]=str(saved)
            raise AssertionError(cases)
    for name,result in cases.items():
        folder = Path(result.pop("folder"))
        checked = {}
        check_raw(folder, checked)
        result["raw"] = checked["raw_jsonl"]
        result["summary"] = read(folder/"summary.json")
        if records:
            target = records / name / folder.name
            target.mkdir(parents=True)
            for filename in ("summary.json", "paired.csv", "2d.jsonl", "3d.jsonl", "publisher.log", "2d.log",
                             "3d.log", "SDL-window.png", "focus-events.json","focus-hold.pad.json"):
                if (folder/filename).is_file():
                    shutil.copyfile(folder/filename, target/filename)
            shutil.copyfile(work/name/"launcher.log", target/"launcher.log")
            result["records"] = str(target)
    return dict(zip=archive.name, sha256=actual, commit=meta["application_git_commit"],
                addon=meta["sandbox_addon"], verified_addon_files=len(inventory),
                protocol_lf_sha256=lock["legacy_sources_lf_sha256"]["gamepad_exchange.py"],
                tape="examples/bench/input/recordings/keyboard-demo.pad.json",
                tape_sha256=sha(root/"examples/bench/input/recordings/keyboard-demo.pad.json"),
                cases=cases, physical_gamepad_used=False,
                interactive_desktop_foreground_verified=False,
                physical_foreground_note="私有桌面不能取得物理前台。普通入口的二维端保持暂停；另一次仅投送三个窗口焦点事件，双方输入仍全部来自包内录像发布器。")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--sdl-events"]:
        sdl_events(sys.argv[2:])
    elif sys.argv[1:2] == ["--worker"]:
        root, work = map(Path, sys.argv[2:4])
        try:
            results = {}
            for name in ("ordinary", "private_window_events"):
                folder = work/name
                folder.mkdir()
                results[name] = worker(root, folder, sys.argv[4], name == "private_window_events")
            write(work/"worker.json", results)
        except BaseException:
            write(work/"worker.json", dict(error=traceback.format_exc()))
            raise
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("archive", type=Path)
        parser.add_argument("--report", type=Path)
        parser.add_argument("--records", type=Path, help="保存两侧原始日志、配对表和进程输出到新的子目录")
        args = parser.parse_args()
        with TemporaryDirectory(prefix="ArmStudio 双沙盒私有桌面 ") as name:
            report = verify(args.archive.resolve(), Path(name), args.records)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            write(args.report, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
