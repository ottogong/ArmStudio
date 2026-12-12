"""从固定的 ArmStudio 提交和两份已校验的 Linux wheel 离线生成 x86-64 CPython 3.12 计算包。"""
import argparse
from base64 import urlsafe_b64encode
import csv
from hashlib import file_digest,sha256
from io import StringIO
import json
import os
from pathlib import Path,PurePosixPath
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile,ZipInfo,ZIP_DEFLATED


APP=Path(__file__).resolve().parents[1]
NAME="ArmStudioComputeLinux"
WHEELS={
    "mujoco_core-4.1.0-cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl":
    "9c35d8549a606c173328d1a50b0c2fa470e27f6ed0e57dadc2e1f1db1ff674dc",
    "numpy-2.5.5-cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl":
    "704d819265e5d1064d932968e9ee85fff2103ccc78c05b878c06943ba27b8507"}
SOURCE=["studio","tools/compute_console.py","tools/compute_linux_entry.py","tools/requirements-headless.txt",
        "tools/headless_example.py","tools/headless_batch.py","examples/V2_J1_J2","assets/examples/catalog.json",
        "assets/telemetry/encoder-observations.jsonl","examples/bench/input/recordings/keyboard-demo.pad.json",
        "assets/tutorials/双轴离线对照.html","assets/tutorials/手柄试走反馈双图.html",
        "docs/Linux离线计算包.md","docs/无渲染本地进程接口.md",
        "docs/Linux无显示虚拟机复验.md","docs/外部Python只计算会话.md","docs/Python标准库步进客户端.md",
        "docs/双轴路径反向对照.md","docs/按手柄输入带无渲染试走.md","main.py"]
ENTRY='''#!/bin/sh
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
exec "${ARMSTUDIO_PYTHON:-python3}" -I -S -B -X utf8 "$here/tools/compute_linux_entry.py" "$@"
'''
INTRO="""# ArmStudio · Linux 只计算包

在本目录的终端运行 `sh compute.sh verify`，然后运行 `sh compute.sh demo`。需要系统已有 x86-64 的 CPython 3.12。

[命令、手柄复算和离线页面](docs/Linux离线计算包.md) · [本地进程协议](docs/无渲染本地进程接口.md) · [直接打开双轴构型示例](assets/tutorials/双轴离线对照.html)
"""


def digest(path):
    with Path(path).open("rb") as f:
        return file_digest(f,"sha256").hexdigest()


def js(data):
    return (json.dumps(data,ensure_ascii=False,sort_keys=True,indent=2)+"\n").encode("utf8")


def clean_docs(raw,name,names):
    from posixpath import dirname,join,normpath
    from urllib.parse import unquote,urlsplit
    def link(m):
        parts=urlsplit(m[2].strip("<>"))
        if parts.scheme or not parts.path or normpath(join(dirname(name),unquote(parts.path))) in names:
            return m[0]
        return m[1]+"（完整版资料）"
    return re.sub(r"!?\[([^\]\n]*)\]\(([^)\n]+)\)",link,raw.decode("utf8")).encode("utf8")


def publish(src,dest):
    if os.name=="nt":
        os.rename(src,dest)
    else:
        os.link(src,dest)
        src.unlink()


def build(ref,cache,output):
    commit=subprocess.check_output(["git","rev-parse","--verify","--end-of-options",ref+"^{commit}"],cwd=APP,text=True).strip()
    output=output.resolve()
    side=Path(str(output)+".sha256")
    if output.suffix!=".zip" or output.exists() or side.exists():
        raise ValueError("请选择新的 ZIP 文件名，原有 ZIP 和校验文件会保留")
    output.parent.mkdir(parents=True,exist_ok=True)
    for name,expected in WHEELS.items():
        if digest(cache/name)!=expected:
            raise ValueError("wheel 摘要不符 · "+name)
    with TemporaryDirectory(prefix="ArmStudio-linux-build-",dir=output.parent) as d:
        tmp=Path(d)
        src=tmp/"snapshot.zip"
        known=subprocess.check_output(["git","show",commit+":tools/build_linux_compute.py"],cwd=APP)
        if known.replace(b"\r\n",b"\n")!=Path(__file__).read_bytes().replace(b"\r\n",b"\n"):
            raise ValueError("请使用选定提交中的构建工具，避免复验时更换版本")
        subprocess.run(["git","archive","--format=zip","--output",str(src),commit,"--",*SOURCE],cwd=APP,check=True)
        outfile=tmp/"linux.zip"
        inventory={}
        def put(z,n,data,mode=0o644):
            if not n or n in inventory or PurePosixPath(n).as_posix()!=n or "\\" in n or ".." in PurePosixPath(n).parts or n.startswith("/"):
                raise ValueError("包内路径重复或格式无效 · "+n)
            item=ZipInfo(NAME+"/"+n,(2020,1,1,0,0,0))
            item.create_system=3
            item.external_attr=(0o100000|mode)<<16
            z.writestr(item,data,compress_type=ZIP_DEFLATED,compresslevel=5)
            inventory[n]=dict(bytes=len(data),sha256=sha256(data).hexdigest())
        with ZipFile(outfile,"x") as z:
            with ZipFile(src) as source:
                paths={e.filename for e in source.infolist() if not e.is_dir()}
                missing=set(n for n in SOURCE if PurePosixPath(n).suffix and n not in paths)
                if missing: raise ValueError("所选版本缺少计算入口或样例 · "+str(sorted(missing)))
                for n in sorted(paths):
                    data=source.read(n)
                    if n.startswith("docs/"): data=clean_docs(data,n,paths)
                    if n=="studio/vision.py":
                        data='raise RuntimeError("只计算版没有 OpenCV、图像记录或桌面组件")\n'.encode()
                    put(z,n,data)
            for name in sorted(WHEELS):
                with ZipFile(cache/name) as wheel:
                    record,=[n for n in wheel.namelist() if n.endswith(".dist-info/RECORD")]
                    rows=list(csv.reader(StringIO(wheel.read(record).decode("utf8"))))
                    if {x[0] for x in rows}!={e.filename for e in wheel.infolist() if not e.is_dir()}:
                        raise ValueError("wheel 文件清单不完整 · "+name)
                    for n,hashed,size in sorted(rows):
                        data=wheel.read(n)
                        if n!=record and (hashed!="sha256="+urlsafe_b64encode(sha256(data).digest()).decode().rstrip("=")
                                          or len(data)!=int(size)):
                            raise ValueError("wheel RECORD 不符 · "+n)
                        if re.search(r"(^|/)[^/]+\.data/",n):
                            raise ValueError("此版本的 wheel 需要专用安装布局 · "+n)
                        put(z,"vendor/"+n,data)
            put(z,"compute.sh",ENTRY.encode(),0o755)
            put(z,"使用说明.md",INTRO.encode())
            put(z,"portable-manifest.json",js(dict(format="armstudio.linux-compute/v1",target="linux-x86_64",
                python="CPython 3.12",application_git_commit=commit,wheels=WHEELS,
                builder_sha256=sha256(known).hexdigest(),renderer=False,bundled_python=False,
                adaptations=["studio/vision.py 提示此分发不提供图像功能","文档中包外资料标注为完整版资料"])))
            put(z,"compute-files.json",js(dict(format="armstudio.linux-compute-files/v1",commit=commit,files=inventory)))
        with ZipFile(outfile) as built:
            if built.testzip(): raise ValueError("成品 ZIP CRC 验证失败")
            keys={e.filename[len(NAME)+1:] for e in built.infolist()}
            if keys!=set(inventory): raise ValueError("成品文件列表不一致")
        h=digest(outfile)
        tag=tmp/"sum"
        tag.write_bytes((h+"  "+output.name+"\n").encode())
        identity=outfile.stat()
        publish(outfile,output)
        try:
            publish(tag,side)
        except BaseException:
            if output.is_file() and os.path.samestat(output.stat(),identity): output.unlink()
            raise
    return dict(commit=commit,sha256=h,bytes=output.stat().st_size,files=len(inventory),output=str(output))


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ref",required=True)
    ap.add_argument("--cache",required=True,type=Path,help="包含两份经 SHA-256 核对的 manylinux wheel 的现有目录")
    ap.add_argument("--output",required=True,type=Path)
    a=ap.parse_args()
    try:
        print(json.dumps(build(a.ref,a.cache,a.output),ensure_ascii=False))
    except (OSError,ValueError,subprocess.CalledProcessError) as exc:
        ap.exit(2,"生成失败 · "+str(exc)+"\n")
