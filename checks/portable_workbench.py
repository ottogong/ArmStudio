"""Run V2 workstation tests with the shipped interpreter on private Windows desktops."""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
from hashlib import sha256
import json
import os
import shutil
import subprocess
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from zipfile import ZipFile

sys.path.insert(0,str(Path(__file__).resolve().parent))
from portable_gui_launcher import PrivateDesktop

# Only these tests accept redirected reports without writing under installation.
STANDARD = ("tip_drag","waypoint_strip","preview_motion","assembly_pinions","controller_panel",
            "teach_keyframes","v2_transmission_trial","motion_trial","v2_practice","trial_comparison",
            "window_health","window_health_exit","precision_target","script_preview",
            "teach_frame_edit","waypoint_recovery","configuration_space","cspace_view",
            "cspace_workbench","cspace_headless","cspace_checkpoint","headless_api","encoder_history","tutorial_window",
            "replay_cspace","cspace_script","cspace_transfer_exit","planning_cspace","cspace_export_stream",
            "cspace_route","cspace_waypoints","headless_batch","cspace_angles","cspace_compact","cspace_encoder",
            "headless_desktop","gamepad_native_interrupts","v2_cad_datums","tip_native_interrupts",
            "cspace_compare_window","path_correspondence","cspace_alternate",
            "v2_live_gamepad","script_compare_paths","headless_stream","headless_handoff","headless_command_window",
            "cspace_keyboard_scaling","waypoint_run","obstacle_crosscheck","session_transitions",
            "teach_holds","encoder_long_rx","gamepad_gaps","cspace_local_cli","cspace_differential",
            "headless_stream_lifecycle","vision_grip_window","cspace_tangent_window","headless_probe","encoder_report",
            "gamepad_trial","script_worker_lifecycle","cspace_plot_window","editor_concurrency",
            "gamepad_recovery","tip_projection_change","headless_probe_batch","full_compute_launcher","waypoint_draft_locks",
            "minimized_display")
# These write evidence beside their own sources. Run only in the disposable extraction.
ARCHIVE_ONLY = ("gamepad_forecast","encoder_live","encoder_rx")
BOOT = """
import os,sys,runpy,faulthandler
from pathlib import Path
sys.stdout=sys.stderr=open(sys.argv.pop(1),'w',encoding='utf8',buffering=1)
faulthandler.enable(file=sys.stderr)
del sys.argv[0]
root=Path.cwd().resolve()
sys.path.insert(0,str(root/'checks'))
import studio
from importlib.util import find_spec
assert Path(studio.__file__).resolve().is_relative_to(root)
assert Path(sys.executable).resolve()==(root/'runtime/pythonw.exe').resolve()
assert Path(find_spec('PySide6').origin).resolve().is_relative_to(root/'runtime')
runpy.run_path(sys.argv[0],run_name='__main__')
"""

def fingerprint(root):
    names = [root/"portable-manifest.json",root/"main.py",root/"ArmStudio.exe"]
    names.extend((root/f) for f in ("compute.cmd","python.cmd","start.cmd") if (root/f).is_file())
    for sub in ("studio","examples","tools","checks","assets","docs"):
        names.extend(file for file in (root/sub).rglob("*")
                     if file.is_file() and "__pycache__" not in file.parts)
    return {str(file.relative_to(root)):sha256(file.read_bytes()).hexdigest() for file in names}


def launch(root, output, name, scale, cycles):
    report = output/f"{name}.json"
    log = output/f"{name}.log"
    runtime = root/"runtime"
    options = [] if name in ARCHIVE_ONLY else ["--report",report]
    if name=="controller_panel":
        options.extend(["--cycles",str(cycles)])
    if name=="waypoint_run":
        options.extend(["--portable",root])
    if name=="headless_probe_batch" and shutil.which("pwsh"):
        options.extend(["--pwsh",Path(shutil.which("pwsh"))])
    with TemporaryDirectory(prefix="ArmStudio 验收 ") as tmp, PrivateDesktop() as desktop:
        if name=="headless_command_window":
            caller=Path(sys._base_executable)
            probe="import sys,importlib.util as u;sys.exit(int(any(u.find_spec(n) is not None for n in ('PySide6','numpy','mujoco'))))"
            if subprocess.run([caller,"-I","-S","-B","-c",probe],creationflags=subprocess.CREATE_NO_WINDOW).returncode:
                # An embedded Python's ._pth can explicitly expose site-packages even with -S.
                # Build an actual stdlib-only caller beside this test, without changing the shipped runtime.
                isolated=Path(tmp)/"独立调用者"
                isolated.mkdir()
                for file in [runtime/"python.exe",*runtime.glob("*.dll")]:
                    shutil.copyfile(file,isolated/file.name)
                (isolated/"python312._pth").write_text(str(runtime/"Lib")+"\n"+str(runtime/"DLLs")+"\n",encoding="utf8")
                caller=isolated/"python.exe"
            options.extend(["--caller",caller])
        env=dict(os.environ,ARMSTUDIO_SETTINGS_DIR=tmp,QT_QPA_PLATFORM="windows",
                 QT_SCALE_FACTOR=str(scale),PYTHONNOUSERSITE="1",PYTHONUTF8="1",
                 PYTHONDONTWRITEBYTECODE="1")
        for key in ("PYTHONHOME","PYTHONPATH","PYTHONUSERBASE","QT_PLUGIN_PATH",
                    "QT_QPA_PLATFORM_PLUGIN_PATH","QML2_IMPORT_PATH"):
            env.pop(key,None)
        system = Path(os.environ["SystemRoot"])
        env["PATH"]=os.pathsep.join(map(str,(runtime,runtime/"DLLs",system/"System32",system,
                                             system/"System32/WindowsPowerShell/v1.0")))
        started=monotonic()
        desktop.start(runtime/"pythonw.exe",
                      ["-B","-X","utf8","-c",BOOT,log,root/"checks"/(name+".py"),*options],root,env)
        # The long teach replay itself allows six 45 s waits for its independent worker.
        timeout_s=330 if name=="teach_holds" else 180
        if desktop.kernel.WaitForSingleObject(desktop.proc,timeout_s*1000):
            return dict(test=name,passed=False,error=f"{timeout_s} s timeout",windows=desktop.windows())
        code=wt.DWORD()
        desktop.kernel.GetExitCodeProcess(desktop.proc,ct.byref(code))
        desktop.kernel.CloseHandle(desktop.proc)
        desktop.proc=None
        text=log.read_text("utf8") if log.is_file() else ""
        ok = (code.value==0 and (name in ARCHIVE_ONLY or report.is_file())
              and "Traceback (most recent call last)" not in text)
        item = dict(test=name,seconds=round(monotonic()-started,3),exit_code=code.value,
                    scale=scale,passed=ok)
        if not ok:
            item["diagnostic"] = text[-1200:]
        return item


def check(root, output, args, archive_hash):
    before=fingerprint(root)
    manifest=json.loads((root/"portable-manifest.json").read_bytes())
    data=dict(version=manifest["application_git_commit"],archive_sha256=archive_hash,
              path=str(args.product.resolve()),hardware=False,interpreter="runtime/pythonw.exe",tests=[])
    catalog = STANDARD + (ARCHIVE_ONLY if archive_hash else ())
    allowed = tuple(n for n in catalog if (root/"checks"/(n+".py")).is_file())
    data["unavailable_in_version"]=[n for n in catalog if n not in allowed]
    chosen = args.only or allowed
    for name in chosen:
        if name not in allowed:
            raise ValueError(f"该版本不含 {name} 或此检查需要一次性 ZIP 解压目录")
        item = launch(root,output,name,args.scale,args.cycles)
        data["tests"].append(item)
        print(json.dumps(item,ensure_ascii=False),flush=True)
        (output/"report.json").write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf8")
    after=fingerprint(root)
    data["source_count"]=len(before)
    data["changed_files"]=[k for k in sorted(before.keys()|after.keys()) if before.get(k)!=after.get(k)]
    data["passed"]=not data["changed_files"] and all(t["passed"] for t in data["tests"])
    (output/"report.json").write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    return data["passed"]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("product",type=Path,help="安装目录（包含 ArmStudio.exe）或 ZIP")
    p.add_argument("--output",type=Path,required=True,help="新的输出目录")
    p.add_argument("--scale",type=float,default=1.)
    p.add_argument("--cycles",type=int,default=6)
    p.add_argument("--only",nargs="+",choices=STANDARD+ARCHIVE_ONLY)
    args=p.parse_args()
    output=args.output.resolve()
    if output.exists() and any(output.iterdir()):
        p.error("输出目录中已有文件，请使用空目录")
    output.mkdir(parents=True,exist_ok=True)
    product=args.product.resolve()
    if product.is_dir():
        return check(product,output,args,None)
    digest=sha256()
    with product.open("rb") as f:
        for block in iter(lambda:f.read(1024*1024),b""):
            digest.update(block)
    expected=Path(str(product)+".sha256").read_text("utf8").split()[0].lower()
    if digest.hexdigest()!=expected:
        raise ValueError("ZIP 的 SHA256 与发布记录不一致")
    with TemporaryDirectory(prefix="ArmStudio 离线解压 ") as d:
        with ZipFile(product) as z:
            z.extractall(d)
        return check(Path(d)/"ArmStudio",output,args,expected)


if __name__=="__main__":
    raise SystemExit(0 if main() else 1)
