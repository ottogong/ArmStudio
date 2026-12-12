"""使用选定的完整 Windows ZIP 自带的解释器、构建器和检查器，生成并复验独立计算包。"""
import argparse
from contextlib import ExitStack
from hashlib import file_digest
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

sys.path.insert(0,str(Path(__file__).resolve().parent))
from build_compute_portable import names_in


def digest(path):
    with path.open("rb") as f:
        return file_digest(f,"sha256").hexdigest()


def publish(files):
    published=[]
    try:
        for stage,dest in files:
            identity=stage.stat()
            os.rename(stage,dest)  # On Windows an existing destination is never replaced.
            published.append((identity,dest))
    except BaseException:
        for identity,dest in reversed(published):
            if dest.exists() and os.path.samestat(identity,dest.stat()):
                dest.unlink()
        raise


def build_release(full,out,report):
    if os.name!="nt":
        raise ValueError("此命令使用完整 ZIP 内的 Windows x64 解释器，需要在 Windows 上运行")
    full,out,report=(Path(p).resolve() for p in (full,out,report))
    checksum=Path(str(out)+".sha256")
    if out.suffix.lower()!=".zip" or report.suffix.lower()!=".json":
        raise ValueError("成品使用 .zip，验收文件使用 .json")
    for p in (out,checksum,report):
        if p.exists():
            raise FileExistsError(f"输出已存在，将保留原件 · {p}")
    expected=Path(str(full)+".sha256").read_text("utf-8-sig").split()[0].lower()
    if digest(full)!=expected:
        raise ValueError("完整版 ZIP 与随附 SHA-256 不符")
    out.parent.mkdir(parents=True,exist_ok=True)
    report.parent.mkdir(parents=True,exist_ok=True)
    with ExitStack() as work:
        root=Path(work.enter_context(TemporaryDirectory(prefix="原样完整发行 ")))
        generated=Path(work.enter_context(TemporaryDirectory(prefix="计算发布 ",dir=out.parent)))
        proof=Path(work.enter_context(TemporaryDirectory(prefix="计算验收 ",dir=report.parent)))/"report.json"
        with ZipFile(full) as z:
            members=names_in(z,"ArmStudio")
            required=("tools/build_compute_portable.py","checks/portable_compute.py","runtime/python.exe","portable-manifest.json")
            if not all(p in members for p in required):
                raise ValueError("这个早期完整版缺少独立计算包工具，请使用其交付时记录的构建器")
            z.extractall(root,members=members.values())
        package=root/"ArmStudio"
        def child(*args):
            result=subprocess.run([package/"runtime/python.exe","-B","-X","utf8",*args],cwd=package,
                env=dict(os.environ,PYTHONNOUSERSITE="1",PYTHONUTF8="1",PYTHONDONTWRITEBYTECODE="1",
                         ARMSTUDIO_SETTINGS_DIR=str(root/"隔离配置")),
                stdout=subprocess.PIPE,stderr=subprocess.STDOUT,encoding="utf8",errors="replace")
            if result.returncode:
                raise RuntimeError(f"包内验收程序退出 {result.returncode}\n"+result.stdout[-4000:])
        stage=generated/out.name
        child(package/"tools/build_compute_portable.py",full,"--output",stage)
        child(package/"checks/portable_compute.py",stage,"--rebuild-from",full,"--report",proof)
        data=json.loads(proof.read_bytes())
        with ZipFile(stage) as z:
            meta=json.loads(z.read("ArmStudioCompute/portable-manifest.json"))
        if not (data["sha256"]==data["independent_rebuild_sha256"]==digest(stage)
                and meta["builder_sha256"]==digest(package/"tools/build_compute_portable.py")
                and data["input"]["sha256"]==expected):
            raise ValueError("两次构建、原版来源或构建器字节不一致，未发布成品")
        data["release_verification"]=dict(source=full.name,shipped_builder_sha256=meta["builder_sha256"],
                                         shipped_checker_sha256=digest(package/"checks/portable_compute.py"),
                                         shipped_interpreter_sha256=digest(package/"runtime/python.exe"))
        proof.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n","utf8")
        publish([(stage,out),(Path(str(stage)+".sha256"),checksum),(proof,report)])
        return dict(archive=str(out),sha256=data["sha256"],bytes=out.stat().st_size,report=str(report))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("full",type=Path,help="带有同名 .sha256 的完整发行 ZIP")
    p.add_argument("--output",type=Path,required=True,help="生成新的计算 ZIP")
    p.add_argument("--report",type=Path,help="新的验收文件，默认在成品旁生成 .验收.json")
    a=p.parse_args()
    try:
        result=build_release(a.full,a.output,a.report or Path(str(a.output)+".验收.json"))
    except (OSError,ValueError,KeyError,IndexError,RuntimeError) as e:
        p.exit(1,f"计算包未发布 · {e}\n")
    print(json.dumps(result,ensure_ascii=False,indent=2))
