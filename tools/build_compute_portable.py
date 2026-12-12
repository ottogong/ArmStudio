"""从一份已核验的正式 Windows ZIP 离线生成独立的只计算 ZIP。"""
import argparse
from base64 import urlsafe_b64encode
import csv
from hashlib import file_digest, sha256
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT=Path(__file__).resolve().parents[1]
BUILDER_DIGEST=sha256(Path(__file__).read_bytes()).hexdigest()
NAME="ArmStudioCompute"
SITE="runtime/Lib/site-packages/"
COMMAND=b'''@echo off
setlocal
set "PYTHONHOME="
set "PYTHONPATH="
set "MUJOCO_GL=disable"
set "ARMSTUDIO_NO_RENDER=1"
"%~dp0runtime\\python.exe" -B -X utf8 "%~dp0main.py" %*
exit /b %errorlevel%
'''.replace(b"\n",b"\r\n")
WAYPOINTS='''from math import radians
from pathlib import Path
import sys
from studio.headless import open_project
from studio.waypoints import Plan, compiled_spec
root=Path(sys.argv[1])
with open_project(root) as arm:
    start={n:j["target"] for n,j in arm.joints().items() if j["target"] is not None}
    if set(start)!={"J1","J2"}:
        raise ValueError("计算包的 V2 路点要求原生双轴模板")
    goal={n:q+radians(d) for (n,q),d in zip(sorted(start.items()),(8,-10))}
    dest=root/"motions/demo.waypoints.json"
    dest.parent.mkdir(exist_ok=True)
    Plan(compiled_spec(arm),[(.65,goal),(1.3,start)]).save(dest)
'''


def digest(path):
    with Path(path).open("rb") as f:
        return file_digest(f,"sha256").hexdigest()


def names_in(z, root):
    found={}
    used=set()
    for entry in z.infolist():
        if entry.is_dir():
            continue
        name=entry.filename
        if not name.startswith(root+"/"):
            raise ValueError("ZIP 根目录不匹配 · "+name)
        relative=name[len(root)+1:]
        p=PurePosixPath(relative)
        if (not p.parts or str(p)!=relative or ".." in p.parts or p.is_absolute()
                or "\\" in relative or ":" in relative or relative.casefold() in used
                or any(part.endswith((" ",".")) or re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?",part,re.I)
                       for part in p.parts)):
            raise ValueError("ZIP 包含重复或无效路径 · "+name)
        found[relative]=entry
        used.add(relative.casefold())
    return found


def dump(obj):
    return (json.dumps(obj,ensure_ascii=False,indent=2,sort_keys=True)+"\n").encode("utf8")


def runtime_file(path):
    rel=PurePosixPath(path.removeprefix("runtime/"))
    if rel.parts[0]=="Lib":
        return len(rel.parts)>1 and rel.parts[1] not in (
            "site-packages","idlelib","tkinter","turtledemo","ensurepip","turtle.py")
    if rel.parts[0]=="DLLs":
        return rel.name not in ("_tkinter.pyd","tcl86t.dll","tk86t.dll")
    return len(rel.parts)==1 and (rel.suffix in (".dll","._pth") or rel.name in ("python.exe","LICENSE.txt"))


def save_zip(root, output):
    with ZipFile(output,"x",compression=ZIP_DEFLATED,compresslevel=6) as z:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                info=ZipInfo(NAME+"/"+path.relative_to(root).as_posix(),(2020,1,1,0,0,0))
                info.create_system=0
                info.external_attr=0x20
                z.writestr(info,path.read_bytes(),compress_type=ZIP_DEFLATED,compresslevel=6)


def verify(path):
    with ZipFile(path) as z:
        members=names_in(z,NAME)
        listed=json.loads(z.read(members["compute-files.json"]))["files"]
        if set(members)-{"compute-files.json"}!=set(listed):
            raise ValueError("文件清单与实际目录不符")
        for name,expected in listed.items():
            entry=members[name]
            with z.open(entry) as f:
                actual=file_digest(f,"sha256").hexdigest()
            if entry.file_size!=expected["size"] or actual!=expected["sha256"]:
                raise ValueError("文件核验失败 · "+name)
        manifest=json.loads(z.read(members["portable-manifest.json"]))
        return dict(files=len(members),expanded_bytes=sum(i.file_size for i in members.values()),
                    zip_bytes=Path(path).stat().st_size,sha256=digest(path),
                    application_git_commit=manifest["application_git_commit"],input=manifest["input"])


def build(source, output, expected=None):
    source,output=Path(source).resolve(),Path(output).resolve()
    sidecar=output.with_name(output.name+".sha256")
    if output.suffix.lower()!=".zip" or output.exists() or sidecar.exists():
        raise ValueError("请选择新的 .zip 输出文件；已有成品或校验文件会保留")
    if expected is None:
        expected=source.with_name(source.name+".sha256").read_text("utf-8-sig").split()[0]
    if not re.fullmatch("[0-9a-fA-F]{64}",expected) or digest(source)!=expected.lower():
        raise ValueError("输入正式 ZIP 的 SHA-256 不匹配")
    output.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix="ArmStudio compute ",dir=output.parent) as tmp:
        stage=Path(tmp)/NAME
        stage.mkdir()
        def put(name,data):
            path=stage/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(data)

        with ZipFile(source) as z:
            members=names_in(z,"ArmStudio")
            full=json.loads(z.read(members["portable-manifest.json"]))
            if full["target"]!="win-amd64" or full["python"]!="3.12.14":
                raise ValueError("此构建工具针对已核验的 Windows x64 CPython 3.12.14 基线")
            extra=set()
            downloads=[row for row in full["downloads"] if row["filename"].startswith("cpython-")]
            for pkg in ("mujoco-core","numpy"):
                wheel=next(row for row in full["downloads"] if row.get("name")==pkg)
                downloads.append(wheel)
                label=pkg.replace("-","_")+"-"+wheel["version"]+".dist-info/"
                rec=SITE+label+"RECORD"
                rows=csv.reader(io.StringIO(z.read(members[rec]).decode("utf8")))
                for name,encoded,size in rows:
                    rel=SITE+name
                    entry=members[rel]
                    data=z.read(entry)
                    if rel!=rec:
                        hashed="sha256="+urlsafe_b64encode(sha256(data).digest()).decode("ascii").rstrip("=")
                        if encoded!=hashed or int(size)!=len(data):
                            raise ValueError("正式包中的二进制文件与 wheel RECORD 不符 · "+rel)
                    put(rel,data)
                for license_rel in full["third_party_license_paths"][pkg]:
                    extra.add("THIRD-PARTY/"+pkg+"/"+license_rel)
            fixed={"assets/examples/catalog.json","tools/headless_example.py","tools/headless_batch.py",
                   "tools/requirements-headless.txt","examples/V2_J1_J2/project.json"}
            if "studio/encoder_report.py" in members:
                fixed.add("assets/telemetry/encoder-observations.jsonl")
            if "studio/cspace_plot.py" in members:
                fixed.add("studio/assets/cspace_plot.html")
            if "studio/cspace_trial_plot.py" in members:
                fixed.update({"assets/tutorials/双轴离线对照.html","assets/tutorials/手柄试走反馈双图.html"})
            for name,entry in members.items():
                if ((name.startswith("runtime/") and runtime_file(name))
                    or name.startswith(("THIRD-PARTY/CPython/","THIRD-PARTY/numpy/","THIRD-PARTY/mujoco-core/",
                                        "studio/","examples/V2_J1_J2/"))
                    or name in fixed):
                    put(name,z.read(entry))
            for needed in extra|fixed|{"runtime/python312._pth","THIRD-PARTY/CPython/LICENSE.txt"}:
                if not (stage/needed).is_file():
                    raise ValueError("来源缺少运行文件或许可 · "+needed)
            inputs=dict(filename=source.name,sha256=expected.lower(),files=len(members),
                        zip_bytes=source.stat().st_size,expanded_bytes=sum(i.file_size for i in members.values()))
            # Recent full releases include their own adapter and matching guide. Older releases
            # predate compute-only packaging and were first shipped with the builder's adapters.
            adapters={}
            if "studio/gamepad_trial.py" in members:
                name="examples/bench/input/recordings/keyboard-demo.pad.json"
                data=z.read(members[name])
                dest="assets/telemetry/keyboard-demo.pad.json"
                put(dest,data)
                adapters[dest]=dict(source="input_zip",path=name,sha256=sha256(data).hexdigest())
            for dest,name in (("main.py","tools/compute_console.py"),("使用说明.md","docs/只计算便携版.md")):
                origin="input_zip" if name in members else "builder"
                data=z.read(members[name]) if name in members else (ROOT/name).read_bytes()
                if origin=="builder" and dest.endswith(".md") and "studio/cspace_differential.py" not in members:
                    data=b"".join(line for line in data.splitlines(keepends=True) if b"--local" not in line)
                if origin=="builder" and dest.endswith(".md") and "studio/cspace_plot.py" not in members:
                    data=b"".join(line for line in data.splitlines(keepends=True) if b"compute.cmd chart" not in line)
                put(dest,data)
                adapters[dest]=dict(source=origin,path=name,sha256=sha256(data).hexdigest())
            logger=dict(format="armstudio.compute-portable/v1",target=full["target"],python=full["python"],
                        application_git_commit=full["application_git_commit"],input=inputs,downloads=downloads,
                        third_party_license_paths={k:full["third_party_license_paths"][k] for k in ("mujoco-core","numpy")},
                        python_licenses="THIRD-PARTY/CPython",builder_sha256=BUILDER_DIGEST,adapters=adapters,
                        adaptations=["main.py、compute.cmd、使用说明.md 采用计算包入口及说明",
                           "studio/__init__.py 固定为只计算；studio/vision.py 报告缺少图像组件",
                           "V2 motions/demo.waypoints.json 使用此包编译的模型指纹生成"])
            put("portable-manifest.json",dump(logger))
        put("compute.cmd",COMMAND)
        init=stage/"studio/__init__.py"
        init.write_bytes(init.read_bytes()+b'\nimport os as _os\n_os.environ["ARMSTUDIO_NO_RENDER"]="1"\n_os.environ["MUJOCO_GL"]="disable"\n')
        put("studio/vision.py",'"""此发行只提供机械仿真计算。"""\nraise RuntimeError("只计算便携版不含图像显示、录像和 OpenCV，请使用完整版运行视觉脚本")\n'.encode("utf8"))
        subprocess.run([stage/"runtime/python.exe","-B","-X","utf8","-c",WAYPOINTS,stage/"examples/V2_J1_J2"],
                       cwd=stage,check=True,timeout=60)
        inventory={p.relative_to(stage).as_posix():dict(size=p.stat().st_size,sha256=digest(p))
                   for p in stage.rglob("*") if p.is_file()}
        put("compute-files.json",dump(dict(format="armstudio.compute-files/v1",files=inventory)))
        archive=Path(tmp)/"build.zip"
        save_zip(stage,archive)
        result=verify(archive)
        checksum=Path(tmp)/"build.sha256"
        checksum.write_text(result["sha256"]+"  "+output.name+"\n","utf8")
        # Windows rename refuses an existing destination, even if it appeared during the build.
        archive.rename(output)
        checksum.rename(sidecar)
        return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input",type=Path)
    parser.add_argument("--output",type=Path)
    parser.add_argument("--input-sha256",help="缺省读取正式 ZIP 旁的 .zip.sha256")
    parser.add_argument("--verify",action="store_true",help="核对已有计算包的完整文件清单")
    args=parser.parse_args()
    if not args.verify and args.output is None:
        parser.error("构建时需要 --output")
    try:
        print(json.dumps(verify(args.input) if args.verify else build(args.input,args.output,args.input_sha256),
                         ensure_ascii=False,indent=2))
    except (OSError,ValueError,KeyError,IndexError,StopIteration,subprocess.SubprocessError) as exc:
        parser.exit(1,f"计算包未完成 · {exc}\n")
