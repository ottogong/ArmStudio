"""Windows 便携 ZIP 黑盒验收。所有成品进程在同一个不可见的私有桌面运行。"""
import argparse
from ast import literal_eval
import csv
import ctypes as ct
from ctypes import wintypes as wt
import hashlib
import json
from math import degrees, dist, radians, sin
import os
import shutil
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns, sleep
import traceback
from zipfile import ZipFile

from portable_cad import readonly_install
from portable_gui_launcher import PrivateDesktop
from portable_runtime import exe_of

EXAMPLE = Path("examples/V2_J1_J2/project.json")
ENTRY = Path("tools/查看V2构型空间.cmd")
SCRIPT = "scripts/03_configuration_space.py"
LIMIT = 100
HIDDEN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def require(condition, details):
    if not condition:
        raise AssertionError(details)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def tree(path):
    return {p.relative_to(path).as_posix(): digest(p) for p in sorted(path.rglob("*")) if p.is_file()}


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def wait_for(check, label, seconds=30):
    end = monotonic() + seconds
    while monotonic() < end:
        value = check()
        if value:
            return value
        sleep(.06)
    raise TimeoutError(label)


def named_desktop():
    u = ct.WinDLL("user32", use_last_error=True)
    k = ct.WinDLL("kernel32", use_last_error=True)
    u.GetThreadDesktop.argtypes = [wt.DWORD]
    u.GetThreadDesktop.restype = wt.HANDLE
    desk = u.GetThreadDesktop(k.GetCurrentThreadId())
    name = ct.create_unicode_buffer(256)
    size = wt.DWORD()
    u.GetUserObjectInformationW.argtypes = [wt.HANDLE, ct.c_int, ct.c_void_p, wt.DWORD, ct.POINTER(wt.DWORD)]
    if not u.GetUserObjectInformationW(desk, 2, name, ct.sizeof(name), ct.byref(size)):
        raise ct.WinError(ct.get_last_error())
    require(name.value == os.environ["ARMSTUDIO_QA_DESKTOP"], (name.value, "未继承专用验收桌面"))
    return u, k, desk


def main_window(u, desk, project_name):
    result = []
    callback = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    u.EnumDesktopWindows.argtypes = [wt.HANDLE, callback, wt.LPARAM]
    u.IsWindowVisible.argtypes = [wt.HWND]
    u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ct.c_int]
    u.GetWindowThreadProcessId.argtypes = [wt.HWND, ct.POINTER(wt.DWORD)]

    @callback
    def visit(hwnd, _):
        title = ct.create_unicode_buffer(512)
        if u.IsWindowVisible(hwnd) and u.GetWindowTextW(hwnd, title, len(title)):
            if project_name in title.value and "ArmStudio" in title.value:
                pid = wt.DWORD()
                u.GetWindowThreadProcessId(hwnd, ct.byref(pid))
                result.append((hwnd, title.value, pid.value))
        return True

    u.EnumDesktopWindows(desk, visit, 0)
    return result[0] if result else None


def process_parent(k, pid):
    k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k.OpenProcess.restype = wt.HANDLE
    k.CloseHandle.argtypes = [wt.HANDLE]
    proc = k.OpenProcess(0x1000, False, pid)
    if not proc:
        raise ct.WinError()
    try:
        query = ct.WinDLL("ntdll").NtQueryInformationProcess
        query.argtypes = [wt.HANDLE, wt.DWORD, ct.c_void_p, wt.ULONG, ct.c_void_p]
        basic = (ct.c_size_t * 6)()
        require(query(proc, 0, ct.byref(basic), ct.sizeof(basic), None) == 0, "无法读取窗口进程父 PID")
        return basic[5]
    finally:
        k.CloseHandle(proc)


UIA = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$w = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr][long]$env:ARMSTUDIO_QA_HWND)
$nodes = $w.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition)
$rows = foreach ($node in $nodes) {
  $p = $node.Current
  if (-not $p.IsOffscreen -and ($p.Name -match '构型|只转第一轴|固定第二轴|毫米|弧长' -or $p.AutomationId -match 'cspace|configuration')) {
    [pscustomobject]@{name=$p.Name; id=$p.AutomationId; kind=$p.ControlType.ProgrammaticName}
  }
}
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
ConvertTo-Json -Compress -InputObject @($rows)
"""


def accessibility(hwnd, cwd, env):
    ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([ps, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", UIA],
                            cwd=cwd, env=dict(env, ARMSTUDIO_QA_HWND=str(hwnd)), capture_output=True,
                            timeout=35, creationflags=HIDDEN)
    require(result.returncode == 0, result.stderr.decode("utf8", "replace"))
    return json.loads(result.stdout.decode("utf-8-sig"))


def cycles(u, hwnd):
    u.IsIconic.argtypes = [wt.HWND]
    u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    u.SendMessageTimeoutW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT,
                                       ct.POINTER(ct.c_size_t)]
    samples = []
    for _ in range(3):
        row = {}
        for command, minimized, state in [(0xf020, True, "minimized"), (0xf120, False, "restored")]:
            require(u.PostMessageW(hwnd, 0x112, command, 0), "系统菜单操作失败")
            wait_for(lambda: bool(u.IsIconic(hwnd)) == minimized, state, 6)
            started = perf_counter_ns()
            response = ct.c_size_t()
            require(u.SendMessageTimeoutW(hwnd, 0, 0, 0, 2, 2000, ct.byref(response)), state)
            row[state + "_WM_NULL_ms"] = round((perf_counter_ns() - started) / 1e6, 3)
        samples.append(row)
    return samples


def gui(method, root, cwd, base, env,seed=None):
    u, k, desk = named_desktop()
    project = root / EXAMPLE
    conf = json.loads(project.read_bytes())
    cfg = base / (method + " 独立设置")
    require(not cfg.exists(), cfg)
    seeded=None
    if seed is not None:
        clone=cfg/"example-projects"/EXAMPLE.parent.name
        shutil.copytree(seed,clone)
        conf=json.loads((clone/"project.json").read_bytes())
        # A unique title proves the real launcher opened the existing clone.
        conf["name"]="已有个人双轴工程 · 副本"
        save(clone/"project.json",conf)
        seeded=tree(clone)
    env = dict(env, ARMSTUDIO_SETTINGS_DIR=str(cfg))
    exe = root / "ArmStudio.exe"
    via_cmd=method in {"cmd","existing"}
    if via_cmd:
        comspec = str(Path(os.environ["SystemRoot"]) / "System32/cmd.exe")
        command = f'"{comspec}" /D /V:OFF /S /C ""{root / ENTRY}""'
        starter = subprocess.run(command, executable=comspec, cwd=cwd, env=env, creationflags=HIDDEN,
                                 capture_output=False, timeout=20)
        require(starter.returncode == 0, starter.returncode)
    else:
        starter = subprocess.Popen([exe, project, "--tool", "cspace"], cwd=cwd, env=env)
    hwnd, title, pid = wait_for(lambda: main_window(u, desk, conf["name"]), "未发现 V2 裸臂窗口", LIMIT)
    child = exe_of(pid)
    parent = process_parent(k, pid)
    require(child == root / "runtime/pythonw.exe" and exe_of(parent) == exe, (child, exe_of(parent)))
    handle = k.OpenProcess(0x100000 | 0x1000, False, parent)
    require(handle, "无法等待 GUI 启动器")
    k.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    k.GetExitCodeProcess.argtypes = [wt.HANDLE, ct.POINTER(wt.DWORD)]
    try:
        rows = accessibility(hwnd, cwd, env)
        def chart_visible(items):
            return any(n["name"].startswith("关节构型图，横轴") and "纵轴" in n["name"] for n in items)
        require(chart_visible(rows), ("构型图不可见", rows))
        require(any(n["name"] == "只转第一轴" for n in rows), ("构型窗口操作不可见", rows))
        require(any("固定第二轴" in n["name"] and "世界 XYZ" in n["name"] and "81/81" in n["name"]
                    for n in rows), ("示例轨迹未加载", rows))
        timing = cycles(u, hwnd)
        after = accessibility(hwnd, cwd, env)
        require(chart_visible(after), ("恢复后构型图不可见", after))
    finally:
        u.PostMessageW(hwnd, 0x10, 0, 0)
        try:
            require(k.WaitForSingleObject(handle, 18000) == 0, "请求关闭后，成品进程未正常退出")
            code = wt.DWORD()
            require(k.GetExitCodeProcess(handle, ct.byref(code)) and code.value == 0, code.value)
        finally:
            k.CloseHandle(handle)
    if not via_cmd:
        require(starter.wait(timeout=5) == 0, "直接 EXE 退出失败")
    copies = list(cfg.rglob("V2_J1_J2/project.json"))
    require(len(copies) == 1 and json.loads(copies[0].read_bytes()) == conf, copies)
    require(json.loads((cfg/"startup.json").read_bytes())["last"] == EXAMPLE.as_posix(), "工程启动记录不符")
    if seed is None:
        require(conf["transmission"]["payload_kg"] == 0, "示例不是零附加载荷")
    else:
        require(tree(clone)==seeded,"工作台启动、预览或退出时覆盖了旧个人文件")
    return dict(title=title, launcher="ArmStudio.exe", window_process=child.relative_to(root).as_posix(),
                starter=ENTRY.as_posix() if via_cmd else "ArmStudio.exe --tool cspace",
                seeded_files=len(seeded) if seeded is not None else 0,
                settings_copy=copies[0].relative_to(cfg).as_posix(), payload_kg=conf.get("transmission",{}).get("payload_kg",0),
                visible_UIA=rows,
                minimize_restore=timing, chart_visible_after_restore=True, launcher_exitcode=code.value)


def cli(root, cwd, base, env):
    py = root / "runtime/python.exe"
    command = [py, "-X", "utf8", root / "main.py", root / EXAMPLE]
    def execute(args):
        p = subprocess.run(command + args, cwd=cwd, env=env, creationflags=HIDDEN,
                           capture_output=True, timeout=LIMIT)
        require(p.returncode == 0, (p.returncode, p.stderr.decode("utf8", "replace")[-1200:]))
        return p.stdout.decode("utf-8-sig").strip()

    csv_path = base / "构型线.csv"
    raw = execute(["--cspace", "--start-deg", "30", "95", "--end-deg", "110", "95", "--samples", "41",
                   "--grid", "15", "13", "--csv", csv_path])
    data = json.loads(raw)
    line, grid = data["line"], data["grid"]
    samples = line["samples"]
    require(data["format"] == "armstudio.cspace/v1" and data["names"] == ["J1", "J2"] and
            data["units"] == {"joint": "rad", "position": "m"}, "构型输出或单位异常")
    require(len(samples) == 41 and line["complete"] and grid["complete"] and grid["checked"] == 195,
            (len(samples), line["complete"], grid["checked"]))
    for j, s in enumerate(samples):
        require(abs(degrees(s["q"][0]) - (30 + 2*j)) < 1e-7 and abs(degrees(s["q"][1]) - 95) < 1e-7
                and abs(s["xyz"][2] - .12) < 1e-6, (j, s))
    arc = 1000 * sum(dist(a["xyz"], b["xyz"]) for a,b in zip(samples, samples[1:]))
    project = json.loads((root / EXAMPLE).read_bytes())
    axis = project["base"]["pos"][:2]
    radius_mm = 1000 * dist(samples[0]["xyz"][:2], axis)
    require(372 < radius_mm < 375, radius_mm)
    require(all(abs(1000 * dist(s["xyz"][:2], axis) - radius_mm) < .001 for s in samples),
            "J2 固定时端面未保持以 J1 为中心的半径")
    expected_arc = 40 * 2 * radius_mm * sin(radians(1))
    require(abs(arc - expected_arc) < .001, (arc, expected_arc))
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    require(len(rows) == len(samples), len(rows))
    for row, sample in zip(rows, samples):
        require([float(row[k]) for k in ("J1_rad","J2_rad","x_m","y_m","z_m")] == sample["q"]+sample["xyz"], row)
    log = execute(["--no-render", "--script", SCRIPT])
    require("固定 J2" in log and "实际仿真端面 XYZ (mm)" in log, log)
    endpoint = literal_eval(log.split("实际仿真端面 XYZ (mm)")[-1].strip())
    error_mm = dist(endpoint, [1000*v for v in samples[15]["xyz"]])  # J1=60°, J2=95°.
    require(error_mm < 5, ("动力学反馈偏离对应构型", endpoint, error_mm))
    return dict(executable="runtime/python.exe", project=EXAMPLE.as_posix(),
                cspace=dict(exitcode=0, samples=len(samples), grid_checked=grid["checked"], arc_mm=round(arc,3),
                            radius_mm=round(radius_mm,3),
                            height_mm=round(samples[0]["xyz"][2]*1000,3), csv_equal=True),
                script=dict(path=SCRIPT, flags=["--no-render","--script"], exitcode=0, stdout=log,
                            endpoint_mm=endpoint, end_error_to_60_95_mm=round(error_mm,3)))


def private_probe(root, base):
    u, _, desktop = named_desktop()
    cwd = Path.cwd()
    env = dict(os.environ)
    gui_results = [gui(method, root, cwd, base, env) for method in ("cmd", "exe")]
    seed=base/"旧个人工程副本"
    if seed.is_dir():
        gui_results.append(gui("existing",root,cwd,base,env,seed=seed))
    result = cli(root, cwd, base, env)
    require(not main_window(u, desktop, "V2"), "已关闭的私有桌面仍有裸臂窗口")
    return dict(private_desktop=os.environ["ARMSTUDIO_QA_DESKTOP"], gui=gui_results, cli=result)


def job_for(k, process):
    """x64 Windows 的 KILL_ON_JOB_CLOSE；探针启动门在分配完成后才打开。"""
    k.CreateJobObjectW.argtypes = [ct.c_void_p, wt.LPCWSTR]
    k.CreateJobObjectW.restype = wt.HANDLE
    k.SetInformationJobObject.argtypes = [wt.HANDLE, ct.c_int, ct.c_void_p, wt.DWORD]
    k.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
    handle = k.CreateJobObjectW(None, None)
    require(handle, "无法创建私有验收 Job")
    try:
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION on Win64 starts with two LARGE_INTEGERs and LimitFlags.
        require(ct.sizeof(ct.c_void_p) == 8, "需要 Windows x64 Python")
        limits = ct.create_string_buffer(144)
        wt.DWORD.from_buffer(limits, 16).value = 0x2000
        if not k.SetInformationJobObject(handle, 9, limits, len(limits)) or not k.AssignProcessToJobObject(handle, process):
            raise ct.WinError(ct.get_last_error())
        return handle
    except BaseException:
        k.CloseHandle(handle)
        raise


def verify(archive,seed_project=None):
    archive = archive.resolve(strict=True)
    checksum = digest(archive)
    companion = archive.with_suffix(archive.suffix+".sha256")
    if companion.exists():
        require(checksum == companion.read_text(encoding="utf-8-sig").split()[0].lower(), "ZIP 与配套 SHA 不一致")
    with TemporaryDirectory(prefix="构型 交付核验 ") as tmp:
        base = Path(tmp).resolve()
        install = base / "只读 中文 (迁移) & 路径"
        root = install / "ArmStudio"
        with ZipFile(archive) as z:
            for member in z.infolist():
                require((install/member.filename).resolve().is_relative_to(root), member.filename)
            z.extractall(install)
        manifest = json.loads((root/"portable-manifest.json").read_bytes())
        before = tree((root/EXAMPLE).parent)
        original_files={}
        if seed_project:
            seed_project=Path(seed_project).resolve(strict=True)
            require((seed_project/"project.json").is_file(),"已有个人 V2 工程需含 project.json")
            original_files=tree(seed_project)
            shutil.copytree(seed_project,base/"旧个人工程副本")
            require(tree(base/"旧个人工程副本")==original_files,"本次副本与源文件不同")
        cwd = base / "无关 工作目录"
        cwd.mkdir()
        (cwd/"标记.txt").write_text("工作目录不得发生写入", encoding="utf8")
        cwd_before = tree(cwd)
        env = {k:v for k,v in os.environ.items() if not k.upper().startswith(("PYTHON","QT_","ARMSTUDIO","QML"))}
        for key in ("APPDATA","LOCALAPPDATA","USERPROFILE","HOME","TEMP","TMP","ARMSTUDIO_SETTINGS_DIR"):
            path = base / "临时个人环境" / key
            path.mkdir(parents=True)
            env[key] = str(path)
        env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", QT_QPA_PLATFORM="windows", QT_ACCESSIBILITY="1")
        # The new settings override must leave a separate previously-used profile alone.
        personal = Path(env["LOCALAPPDATA"]) / "ArmStudio"
        personal.mkdir()
        original_project = personal / "个人工程" / "project.json"
        original_project.parent.mkdir()
        original_project.write_bytes((root / EXAMPLE).read_bytes())
        save(personal/"startup.json", {"version":1, "restore":True, "last":str(original_project),
                                      "recent":[{"file":str(original_project), "name":"原有个人工程"}]})
        personal_before = tree(personal)
        with readonly_install(root, template=root/EXAMPLE), PrivateDesktop() as d:
            env["ARMSTUDIO_QA_DESKTOP"] = d.name
            # Only this QA observer uses the checker's interpreter. All app entry points run packaged binaries.
            observer = Path(sys.executable).with_name("pythonw.exe")
            d.start(observer, [Path(__file__).resolve(),"--probe",root,base], cwd, env)
            job = job_for(d.kernel, d.proc)
            try:
                (base/"开始").touch()
                require(d.kernel.WaitForSingleObject(d.proc, 260000) == 0, "私有桌面验收超时")
                outcome = json.loads((base/"probe.json").read_bytes())
                require("error" not in outcome, outcome.get("error"))
                code = wt.DWORD()
                require(d.kernel.GetExitCodeProcess(d.proc,ct.byref(code)) and code.value == 0, code.value)
                d.kernel.CloseHandle(d.proc)
                d.proc = None
            finally:
                d.kernel.CloseHandle(job)
        require(before == tree((root/EXAMPLE).parent) and tree(cwd) == cwd_before, "示例或工作目录被改写")
        require(tree(personal) == personal_before, "原有个人配置或工程被改写")
        if seed_project:
            require(tree(seed_project)==original_files,"源个人工程在验收期间改变")
        require(digest(archive) == checksum, "ZIP 在核验期间发生改变")
        return dict(archive=archive.name, sha256=checksum, sidecar_checked=companion.exists(),
                    application_git_commit=manifest["application_git_commit"], install_path=install.name,
                    source_files=len(before), source_content_and_cwd_unchanged=True, other_profile_unchanged=True,
                    original_personal_files_checked=len(original_files),
                    source_tree_sha256=hashlib.sha256(json.dumps(before,sort_keys=True).encode()).hexdigest(),
                    acl_denied=["写入模板 project.json","在运行时目录创建文件"], isolation="独立临时用户配置与桌面",
                    **outcome)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--probe":
        root, base = map(Path, sys.argv[2:])
        try:
            wait_for(lambda:(base/"开始").exists(),"等待验收 Job")
            save(base/"probe.json", private_probe(root,base))
        except BaseException:
            save(base/"probe.json", {"error":traceback.format_exc()})
            sys.exit(1)
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("zip",type=Path)
        parser.add_argument("--report",required=True,type=Path)
        parser.add_argument("--seed-project",type=Path,help="可选的已有 V2 个人工程，只在临时副本测试启动兼容性")
        args = parser.parse_args()
        if args.report.suffix.lower() != ".json":
            parser.error("报告请指定独立的 JSON 文件")
        report = verify(args.zip,args.seed_project)
        save(args.report,report)
        print(f"PASS · {report['sha256']} · {report['cli']['cspace']['samples']} samples")
