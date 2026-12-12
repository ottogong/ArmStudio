"""在独立临时目录从真实 ZIP 打开二维 SDL 窗口，并核对双进程共享的源帧。"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
from hashlib import file_digest
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from PySide6 import QtGui as G
from gamepad_pair import foreground
from portable_runtime import exe_of, until
from portable_cad import readonly_install

ROOT = Path(__file__).resolve().parents[1]


def sha(path):
    with path.open("rb") as stream:
        return file_digest(stream,"sha256").hexdigest()


def sandbox_window(exe):
    user = ct.WinDLL("user32")
    cb = ct.WINFUNCTYPE(wt.BOOL,wt.HWND,wt.LPARAM)
    result = []

    @cb
    def inspect(hwnd,_):
        name = ct.create_unicode_buffer(128)
        user.GetWindowTextW(wt.HWND(hwnd),name,len(name))
        if user.IsWindowVisible(wt.HWND(hwnd)) and name.value=="Block Pushing Sandbox V0":
            pid = wt.DWORD()
            user.GetWindowThreadProcessId(wt.HWND(hwnd),ct.byref(pid))
            if exe_of(pid.value)==exe:
                result.append((hwnd,pid.value))
        return True
    user.EnumWindows(inspect,0)
    return result


def run(base_zip,addon_zip,temp,evidence,sample_out=None):
    root = temp/"ArmStudio"
    with ZipFile(base_zip) as z:
        z.extractall(temp)
    starts = {n:sha(root/n) for n in ("start.cmd","python.cmd","main.py","runtime/python.exe")}
    manifest=json.loads((root/"portable-manifest.json").read_bytes())
    if addon_zip:
        with ZipFile(addon_zip) as z:
            for entry in z.infolist():
                target = (temp/entry.filename).resolve()
                assert target.is_relative_to(root/"sandbox-addon") and not target.exists(),entry.filename
            z.extractall(temp)
        addon_meta=dict(file=addon_zip.name,sha256=sha(addon_zip))
    else:
        addon_meta=manifest["sandbox_addon"]
        assert len(addon_meta["sha256"])==64 and addon_meta["root"]=="sandbox-addon"
        assert "双沙盒手柄联调.cmd" in (root/"离线版使用.md").read_text(encoding="utf8")
    addon = root/"sandbox-addon"
    inventory = json.loads((addon/"files-sha256.json").read_bytes())
    expected = {p.relative_to(addon).as_posix() for p in addon.rglob("*") if p.is_file()}-{"files-sha256.json"}
    assert set(inventory)==expected
    assert all(sha(addon/p)==digest for p,digest in inventory.items())
    if addon_zip is None:
        assert addon_meta["source_lock_sha256"]==sha(addon/"source-lock.json") and addon_meta["files"]==len(inventory)
    assert not any(Path(p).suffix.lower() in (".ttf",".otf",".ttc",".woff",".woff2") for p in inventory)
    assert starts=={n:sha(root/n) for n in starts}
    assert not (root.parent/"状态机").exists() and not (root.parent/"Pocket3").exists()
    personal = json.loads((addon/"source-lock.json").read_bytes()).get("default_pair_project") == "personal-v1"
    if not addon_zip:
        assert personal, "集成版内的旧附包仍需显式 --out，请换用支持个人 V1 副本的附包"
    template = root/"examples/V1_B125"
    def snapshot():
        return {p.relative_to(template).as_posix():sha(p) for p in template.rglob("*") if p.is_file()}
    original = snapshot()
    with readonly_install(root,template=template/"project.json"):
        results = check_receivers(root,addon,temp,evidence,personal,sample_out)
        assert snapshot() == original
    return dict(base=base_zip.name,base_sha256=sha(base_zip),addon=addon_meta["file"],addon_sha256=addon_meta["sha256"],
                addon_bytes=addon_zip.stat().st_size if addon_zip else None,verified_addon_files=len(inventory),
                installed_from_single_zip=addon_zip is None,overlay_preserved_base_launchers=True if addon_zip else None,
                readonly_sid_acl_verified=True,unchanged_template_files=len(original),**results)


def check_receivers(root,addon,temp,evidence,personal,sample_out):
    env = os.environ.copy()
    system = Path(os.environ["SystemRoot"])
    profile=temp/"新用户 配置"
    workspace=profile/"example-projects/V1_B125"
    assert not profile.exists()
    env.update(PATH=str(system/"System32"),PYTHONPATH=str(temp/"does-not-exist"),PYTHONHOME=str(temp/"no-python"),
               HTTP_PROXY="http://127.0.0.1:1",HTTPS_PROXY="http://127.0.0.1:1",APPDATA=str(temp/"隔离配置"),
               LOCALAPPDATA=str(temp/"本地配置"),ARMSTUDIO_SETTINGS_DIR=str(profile),PYTHONDONTWRITEBYTECODE="1")
    def cmd(name,*args):
        return [str(system/"System32/cmd.exe"),"/d","/c",name,*args]
    checked = subprocess.run(cmd("python.cmd","-X","utf8","sandbox-addon/launch.py","check"),
                             cwd=root,env=env,capture_output=True,timeout=30)
    assert not checked.returncode,checked.stderr.decode("utf8",errors="replace")
    state = json.loads(checked.stdout.decode("utf8"))
    exe = (root/"runtime/python.exe").resolve()
    assert Path(state["python"]).resolve()==exe
    for k in ("shapely_path","pygame_path"):
        assert Path(state[k]).is_relative_to(addon/"deps")
    assert Path(state["numpy_path"]).is_relative_to(root/"runtime")
    assert (state["numpy"],state["pygame_ce"],state["shapely"])==("2.5.5","2.5.8","2.2.0")
    assert Path(state["font"]).is_file() and not Path(state["font"]).is_relative_to(root)
    app = G.QGuiApplication.instance() or G.QGuiApplication([])
    # Start the real double-click launcher, then inspect the native window and process image.
    with subprocess.Popen(cmd("打开二维沙盒.cmd"),cwd=addon,env=env,stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE,stderr=subprocess.STDOUT) as scene:
        try:
            hwnd,pid = until(lambda:sandbox_window(exe),seconds=30)[0]
            assert foreground(pid)
            # Workspace construction is asynchronous to native window creation.
            screen = app.primaryScreen()
            def drawn():
                shot = screen.grabWindow(hwnd).toImage()
                if shot.isNull():
                    return False
                colorful = sum(1 for x in range(15,shot.width(),15) for y in range(15,shot.height(),15)
                               if shot.pixelColor(x,y).getHsv()[1]>90)
                return shot if colorful>30 else False
            image = until(drawn,app.processEvents,seconds=35)
            image.save(str(evidence/"portable-sandbox-window.png"))
            ct.windll.user32.PostMessageW(wt.HWND(hwnd),0x10,0,0)
            stdout = scene.communicate(timeout=10)[0]
            assert scene.returncode==0,stdout.decode("utf8",errors="replace")
        finally:
            for hwnd,_ in sandbox_window(exe):
                ct.windll.user32.PostMessageW(wt.HWND(hwnd),0x10,0,0)
            if scene.poll() is None:
                scene.terminate()
    out = workspace/"runs/pad-compare" if personal else temp/"配对记录"
    args = [] if personal else ["--out",str(out)]
    def play(seconds):
        if not personal:
            return run_pair(cmd("双沙盒手柄联调.cmd",*args,"--seconds",str(seconds)),addon,env,exe,out)
        result=temp/f"结果 {seconds}.json"
        signal=temp/f"停止 {seconds}"
        stop_early=seconds>1
        command=cmd("双沙盒手柄联调.cmd","--seconds",str(45 if stop_early else seconds),
                    "--stop-file",str(signal),"--result-file",str(result))
        folder,pids=run_pair(command,addon,env,exe,out,stop=signal if stop_early else None)
        selected=json.loads(result.read_bytes())
        assert Path(selected["folder"])==folder.resolve() and Path(selected["summary"])==(folder/"summary.json").resolve()
        return folder,pids
    if personal:
        assert not workspace.exists()
        first, _ = play(1)
        config=workspace/"input/gamepad.json"
        original_mapping=config.read_bytes()
        assert original_mapping==(root/"examples/V1_B125/input/gamepad.json").read_bytes()
        defaults=json.loads((first/"summary.json").read_bytes())["receivers"]["3d"]["header"]["mapping"]
        changed=json.loads(original_mapping)
        lx=next(b for b in changed["bindings"] if b["axis"]=="LX")
        lx.update(rate=.34,inverse=True)
        config.write_text(json.dumps(changed,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    folder,pids=play(16)
    report = json.loads((folder/"summary.json").read_bytes())
    assert report["common_active_frames"]>=4 and report["conflicting_frames"]==0,report
    assert len(report["source_sessions"])==1
    assert all(side["dropped"]==0 for side in report["receivers"].values())
    mapping=report["receivers"]["3d"]["header"]["mapping"]
    if personal:
        assert set(mapping)==set(defaults) and defaults["LX"]["inverse"] is False
        assert mapping["LX"]["inverse"] is True and abs(mapping["LX"]["rate"]-.34)<1e-9, mapping
        assert folder.parent==out and first!=folder
    if sample_out is not None:
        sample_out.mkdir(parents=True,exist_ok=True)
        sample_folder=sample_out/folder.name
        sample_folder.mkdir()
        for name in ("summary.json","paired.csv","2d.jsonl","3d.jsonl"):
            shutil.copyfile(folder/name,sample_folder/name)
        print("联调样件",sample_folder,flush=True)
    return dict(ordinary_window=[image.width(),image.height()],native_window_closed_normally=True,
                legacy_checkout_absent=True,processes_use_packaged_python=True,
                dependency_versions={k:state[k] for k in ("pygame_ce","shapely","numpy")},
                system_font=Path(state["font"]).name,shipped_font_files=0,paired_receivers=pids,
                fresh_user_default_workspace=personal,existing_user_mapping=personal,
                  explicit_stop_completed=personal,atomic_result_matched=personal,
                record_relative_to_profile=folder.relative_to(profile).as_posix() if personal else None,
                same_source_frames=report["common_frames"],both_active_frames=report["common_active_frames"],
                source_content_conflicts=report["conflicting_frames"],receivers=report["receivers"],
                physical_gamepad_used=False)


def run_pair(command,addon,env,exe,out,stop=None):
    previous = set(out.glob("pad-*"))
    def new_folders():
        return set(out.glob("pad-*")) - previous
    with subprocess.Popen(command,
                          cwd=addon,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT) as pair:
        def opened():
            if pair.poll() is not None:
                logs = [log for p in new_folders() for log in p.glob("*.log")]
                raise AssertionError((pair.stdout.read()[-1000:],[(p.name,p.read_text(encoding="utf8",errors="replace")[-900:]) for p in logs]))
            for path in new_folders():
                p=path/"2d.jsonl"
                other=p.with_name("3d.jsonl")
                if p.is_file() and p.stat().st_size and other.is_file() and other.stat().st_size:
                    return p.parent
        try:
            folder = until(opened,seconds=50)
            pids=[]
            for name in ("2d","3d"):
                with (folder/f"{name}.jsonl").open(encoding="utf8") as stream:
                    pids.append(json.loads(stream.readline())["pid"])
            assert len(set(pids))==2 and all(exe_of(pid)==exe for pid in pids)
            until(lambda:foreground(pids[0]),seconds=4)
            if stop is not None:
                # The tape takes over for ~0.8 s and ends automatically after release.
                # Signal on observed motion, while both real receivers are still live.
                def received_motion():
                    assert pair.poll() is None, "显式停止前联调提前结束"
                    return all((folder/f"{side}.jsonl").read_bytes().count(b'"phase":"active"')>=12
                               for side in ("2d","3d"))
                until(received_motion,seconds=16)
                stop.touch()
            stdout = pair.communicate(timeout=30)[0]
            assert pair.returncode==0,stdout.decode("utf8",errors="replace")
        finally:
            for p in new_folders():
                (p/"STOP").touch()
            if pair.poll() is None:
                pair.terminate()
    return folder,pids


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base",type=Path)
    parser.add_argument("addon",type=Path,nargs="?",help="验证单一集成 ZIP 时省略")
    parser.add_argument("--evidence",type=Path,default=ROOT/"evidence")
    parser.add_argument("--sample-out",type=Path,help="选填，将本次真实配对的 CSV、摘要和两侧原始 JSONL 复制到独立子目录")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="双沙盒 独立解压 ") as name:
        args.evidence.mkdir(parents=True,exist_ok=True)
        report=run(args.base,args.addon,Path(name),args.evidence,args.sample_out)
    content=json.dumps(report,indent=2,ensure_ascii=False)
    name="portable-sandbox.json" if args.addon else "portable-sandbox-integrated.json"
    (args.evidence/name).write_text(content+"\n",encoding="utf8")
    print(content)
