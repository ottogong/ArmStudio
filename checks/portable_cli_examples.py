"""在完整便携副本与真实 Windows ACL 中检查两种脚本入口的工程和输出位置。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from portable_cad import readonly_install

ROOT=Path(__file__).resolve().parents[1]
FILES=("main.py","studio/cli_run.py","studio/example_workspace.py")
ENTRY=Path("scripts/验收定位.py")
ADDED=Path("scripts/新版独立入口.py")
OUTPUT="运行产物.json"

# Applies at import time in both the launcher and Windows spawn worker. Test output stays
# in an isolated profile even when exercising the genuine default-directory lookup.
GUARD='''import os,sys
from pathlib import Path
class Guard:
    def find_spec(self,name,*args):
        if name.split(".")[0] in {"PySide6","shiboken6","glfw","OpenGL"} or name in {"mujoco.glfw","mujoco.egl","mujoco.osmesa"}:
            raise RuntimeError("COLD_BLOCKED="+name)
sys.meta_path.insert(0,Guard())
if __name__=="__main__":
    if "CHECK_DEFAULT" in os.environ:
        import studio.example_workspace as ew
        original=ew.settings_directory
        def isolated():
            assert original()==Path(os.environ["CHECK_DEFAULT"])
            return Path(os.environ["CHECK_PROFILE"])
        ew.settings_directory=isolated
    from main import main
    raise SystemExit(main())
'''
SOURCE='''from pathlib import Path
import json,os,sys
tag="来自安装模板"
assert os.environ["ARMSTUDIO_NO_RENDER"]=="1" and os.environ["MUJOCO_GL"]=="disable"
assert not any(n.split(".")[0] in {"PySide6","shiboken6","OpenGL","glfw"} for n in sys.modules)
try:
    arm.capture()
except (RuntimeError,ValueError) as exc:
    assert "无渲染" in str(exc),str(exc)
else:
    raise AssertionError("不应创建渲染器")
arm.set_target("J1",.6)
arm.wait(.08)
value=dict(cwd=str(Path.cwd()),file=__file__,exe=sys.executable,tag=tag,time=arm.state()["time"])
Path("运行产物.json").write_text(json.dumps(value,ensure_ascii=False),encoding="utf8")
print("脚本来源",tag)
'''


def hashes(directory):
    return {f.relative_to(directory).as_posix():hashlib.sha256(f.read_bytes()).hexdigest()
            for f in sorted(directory.rglob("*")) if f.is_file()}


def check(installed,work,overlay):
    if not (installed/"portable-manifest.json").is_file():
        raise ValueError("请传入已解压的 ArmStudio 便携目录")
    root=work/"只读安装 副本"
    shutil.copytree(installed,root)
    pkg=json.loads((root/"portable-manifest.json").read_bytes())
    py=root/"runtime/python.exe"
    template=root/"examples/V2_J1_J2"
    (template/ENTRY).write_text(SOURCE,"utf8")
    guard=work/"冷启动.py"
    guard.write_text(GUARD,"utf8")
    cwd=work/"外部工作目录"
    cwd.mkdir()
    env={k:v for k,v in os.environ.items() if not k.upper().startswith(("PYTHON","ARMSTUDIO","QT_","MUJOCO_","CHECK_"))}
    profile=work/"隔离用户"
    personal=profile/"example-projects/V2_J1_J2"
    def python(args,*,extra=None,ok=True):
        p=subprocess.run([py,"-B","-X","utf8",*args],env=dict(env,**(extra or {})),
                         cwd=cwd,capture_output=True,encoding="utf8",timeout=60)
        assert (p.returncode==0)==ok,(p.returncode,p.stdout[-700:],p.stderr[-1300:])
        return p
    def run(project,entry,*args,extra=None,ok=True):
        return python([guard,project,"--no-render","--script",entry,*args],
                      extra=extra if extra is not None else {"ARMSTUDIO_SETTINGS_DIR":str(profile)},ok=ok)
    def produced(folder,tag,path):
        rec=json.loads((folder/OUTPUT).read_bytes())
        assert Path(rec["cwd"])==folder and Path(rec["file"])==path and Path(rec["exe"])==py,rec
        assert rec["tag"]==tag and abs(rec["time"]-.08)<1e-8,rec
        return rec
    def recording(p,expected):
        log=Path(next(line.removeprefix("RUN_RECORD=") for line in p.stdout.splitlines() if line.startswith("RUN_RECORD=")))
        assert log.parent==expected/"runs"
        assert json.loads(log.read_text("utf8").splitlines()[-1])["result"]=="脚本完成"
    qt_path=python(["-c",'from pathlib import Path; from PySide6.QtCore import QStandardPaths as P; '
                         'print(Path(P.writableLocation(P.GenericDataLocation))/"ArmStudio")']).stdout.strip()
    result=dict(bundle_commit=pkg["application_git_commit"],runtime=pkg["python"],qt_default=qt_path,
                fixture="独立完整包目录、V2 裸臂、附加的相对写盘脚本、未接硬件",applied_source_sha256={})
    default={"CHECK_DEFAULT":qt_path,"CHECK_PROFILE":str(profile)}
    if overlay:
        run(template,ENTRY)
        produced(template,"来自安装模板",template/ENTRY)
        (template/OUTPUT).unlink()
        bad=run(template,ENTRY,"--record",extra=default,ok=False)
        assert "COLD_BLOCKED=PySide6" in bad.stderr,bad.stderr
        result["before"]={"direct_output":"安装模板/运行产物.json","record_default_import":"PySide6"}
        for rel in FILES:
            shutil.copyfile(ROOT/rel,root/rel)
            result["applied_source_sha256"][rel]=hashlib.sha256((root/rel).read_bytes()).hexdigest()
    native=python(["-c",'from studio.example_workspace import settings_directory as s; import sys; '
                        'print(s()); assert "PySide6" not in sys.modules']).stdout.strip()
    assert Path(native)==Path(qt_path)
    # Existing personal code survives a software update. Its initial template is the real V2.
    run(template,ENTRY)
    produced(personal,"来自安装模板",personal/ENTRY)
    edited=SOURCE.replace('tag="来自安装模板"','tag="我的旧个人修改"')
    (personal/ENTRY).write_text(edited,"utf8")
    (template/ADDED).write_text(SOURCE,"utf8")
    plain=work/"显式普通工程"
    shutil.copytree(template,plain)
    (plain/ENTRY).write_text(edited,"utf8")
    original=hashes(template)
    old_manifest=(personal/"project.json").read_bytes()
    with readonly_install(root,template=template/"project.json"):
        for args in ((),("--record",)):
            p=run(template/"project.json",ENTRY,*args,extra=default)
            produced(personal,"我的旧个人修改",personal/ENTRY)
            if args:
                recording(p,personal)
            p=run(plain,ENTRY,*args)
            produced(plain,"我的旧个人修改",plain/ENTRY)
            if args:
                recording(p,plain)
            missing=run(template,ADDED,*args,ok=False)
            assert missing.returncode==2 and "--example-copy" in missing.stderr and str(personal) in missing.stderr
        # An absolute Python path still selects those exact bytes. Relative output stays in the working project.
        run(template,template/ENTRY)
        produced(personal,"来自安装模板",template/ENTRY)
        new=work/"独立新版"
        p=run(template,ADDED,"--example-copy",new,"--record")
        produced(new,"来自安装模板",new/ADDED)
        recording(p,new)
        refusal=run(template,ADDED,"--example-copy",new,ok=False)
        assert "空目录" in refusal.stderr and (new/OUTPUT).is_file()
        (new/ADDED).write_text(edited,"utf8")
        run(new,ADDED)
        produced(new,"我的旧个人修改",new/ADDED)
    assert (personal/ENTRY).read_text("utf8")==edited and not (personal/ADDED).exists()
    assert (personal/"project.json").read_bytes()==old_manifest and hashes(template)==original
    assert not list(cwd.iterdir())
    result.update(default_matches_qt=True,real_profile_write=False,readonly_acl=True,template_unchanged=True,
                  explicit_absolute_uses_exact_file=True,old_personal_scripts_preserved=True,
                  direct_and_record_destinations=["个人副本","显式普通工程"],missing_new_relative_exit_code=2,
                  independent_copy_runs_and_reopens=True,nonempty_copy_refused=True,
                  headless_guard="父进程与 spawn 子进程禁止 Qt、GLFW、OpenGL。两种入口拒绝相机采集，真实仿真 0.08 s")
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("install",type=Path)
    parser.add_argument("--overlay-source",action="store_true",help="在 R6 副本复现旧行为，再仅覆盖三份已修的源码")
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="便携命令行工程 ") as tmp:
        report=json.dumps(check(args.install.resolve(),Path(tmp),args.overlay_source),ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(report+"\n","utf8")
    print(report)
