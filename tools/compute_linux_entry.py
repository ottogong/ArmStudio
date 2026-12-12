"""使用 Linux 系统的 CPython 3.12 和同目录随包提供的两份原生库启动仿真。"""
import hashlib
import json
import os
from pathlib import Path
import platform
import sys


ROOT=Path(__file__).resolve().parents[1]


def verify():
    manifest=json.loads((ROOT/"compute-files.json").read_text("utf8"))
    assert manifest["format"]=="armstudio.linux-compute-files/v1"
    for name,entry in manifest["files"].items():
        part=Path(name)
        if part.is_absolute() or ".." in part.parts or (ROOT/part).is_symlink():
            raise ValueError("清单包含非包内文件")
        p=ROOT/part
        with p.open("rb") as stream:
            actual=hashlib.file_digest(stream,"sha256").hexdigest()
        if p.stat().st_size!=entry["bytes"] or actual!=entry["sha256"]:
            raise ValueError("文件与发行清单不一致 · "+name)
    return dict(ok=True,checked_files=len(manifest["files"]),commit=manifest["commit"])


def main(args):
    if (sys.implementation.name!="cpython" or sys.version_info[:2]!=(3,12)
        or sys.platform!="linux" or platform.machine().lower() not in ("x86_64","amd64")):
        print("此包使用 Linux x86-64 原生库，需要该系统的 CPython 3.12。可用 ARMSTUDIO_PYTHON 指定其路径。",
              file=sys.stderr)
        return 2
    if args[:1]==["verify"]:
        if len(args)!=1:
            print("verify 不接受额外参数",file=sys.stderr)
            return 2
        try:
            print(json.dumps(verify(),ensure_ascii=False))
        except (OSError,KeyError,ValueError,AssertionError) as e:
            print("校验失败 · "+str(e),file=sys.stderr)
            return 2
        return 0
    package=[str(ROOT),str(ROOT/"vendor")]
    sys.path[:0]=package
    os.environ["PYTHONPATH"]=os.pathsep.join(package)
    os.environ.pop("PYTHONHOME",None)
    os.environ.update(MUJOCO_GL="disable",ARMSTUDIO_NO_RENDER="1",PYTHONNOUSERSITE="1",
                      PYTHONDONTWRITEBYTECODE="1",PYTHONUTF8="1")
    if args[:1]==["python"]:
        os.execv(sys.executable,[sys.executable,"-s","-S","-B","-X","utf8",*args[1:]])
    from compute_console import main as dispatch
    return dispatch(args)


if __name__=="__main__":
    # -I -S skips the script directory. Insert this single adapter directory explicitly.
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    raise SystemExit(main(sys.argv[1:]))
