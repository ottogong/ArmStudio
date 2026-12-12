"""Build an offline relocatable ArmStudio Windows x64 ZIP from a committed app revision."""
import argparse
import base64
import configparser
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory, NamedTemporaryFile
import urllib.request
from zipfile import ZipFile,ZipInfo,ZIP_DEFLATED

ROOT=Path(__file__).resolve().parents[1]
BASE="https://github.com/astral-sh/python-build-standalone/releases/download/20260929/"
PYTHON="cpython-3.12.14+20260929-x86_64-pc-windows-msvc-"
PARTS=[
    (PYTHON+"install_only_stripped.tar.gz",21992568,"f38e68f4d612ade6dd50c894fc80b14c0be0c3b5201145d6fff5f20b9323204d"),
    (PYTHON+"pgo-full.tar.zst",43741185,"129535755f80aca967bda7cdac177cacccad9328cf4570af2a2af42a8b761d0c")]
SUPPLEMENTS=[
    ("pyserial","pyserial-3.5.tar.gz","1e/7d/ae3f0a63f41e4d2f6cb66a5b57197850f919f59e558159a4dd3a818f5082",
     159125,"3c77e014170dfffbd816e6ffc205e9842efb10be9f58ec16d3e8675b4925cddb","pyserial-3.5/LICENSE.txt"),
    ("PyOpenGL","pyopengl-3.1.10.tar.gz","6f/16/912b7225d56284859cd9a672827f18be43f8012f8b7b932bc4bd959a298e",
     1915580,"c4a02d6866b54eb119c8e9b3fb04fa835a95ab802dd96607ab4cdb0012df8335","pyopengl-3.1.10/license.txt")]
APP_FILES=("assets","checks","docs","evidence","examples","studio","tools","main.py","README.md",
           "PROGRESS.md","SPEC.md","requirements-win.lock")
SANDBOX_APP_FILES={"tools/compare_gamepads.py":"compat/compare_gamepads.py","tools/sandbox_launch.py":"launch.py",
                   "studio/gamepad_trace.py":"compat/studio/gamepad_trace.py","studio/gamepad_compare.py":"compat/studio/gamepad_compare.py"}
LAUNCH_ENV='''@echo off
setlocal
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONUSERBASE="
set "PYTHONNOUSERSITE=1"
set "QT_PLUGIN_PATH="
set "QT_QPA_PLATFORM_PLUGIN_PATH="
set "QML2_IMPORT_PATH="
set "PATH=%~dp0runtime;%~dp0runtime\\DLLs;%SystemRoot%\\System32;%SystemRoot%;%SystemRoot%\\System32\\WindowsPowerShell\\v1.0"
'''


def digest(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def checked_child(root,name):
    rel=PurePosixPath(name)
    path=(root/rel).resolve()
    if rel.is_absolute() or "\\" in name or not path.is_relative_to(root.resolve()):
        raise ValueError("归档路径超出目标目录："+name)
    return path


def obtain(cache,row,offline):
    path=cache/row["filename"]
    if path.is_file() and path.stat().st_size==row["size"] and digest(path)==row["sha256"]:
        return
    if offline:
        raise ValueError("离线缓存缺少已核验归档："+path.name)
    with NamedTemporaryFile(dir=cache,delete=False) as f:
        tmp=Path(f.name)
        try:
            with urllib.request.urlopen(row["url"],timeout=120) as src:
                if row.get("transport")=="github-blob":
                    blob=json.load(src)
                    f.write(base64.b64decode("".join(blob["content"].split()),validate=True))
                else:
                    shutil.copyfileobj(src,f)
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if tmp.stat().st_size!=row["size"] or digest(tmp)!=row["sha256"]:
            raise ValueError("发布文件长度或 SHA-256 不匹配："+path.name)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def cmd(path,body):
    path.write_bytes((body.replace("\r\n","\n").rstrip()+"\n").replace("\n","\r\n").encode("ascii"))


def write_launcher(payload):
    cmd(payload/"start.cmd",LAUNCH_ENV+'"%~dp0runtime\\python.exe" "%~dp0main.py" %*\nset "ARMSTUDIO_EXIT=%errorlevel%"\nif not "%ARMSTUDIO_EXIT%"=="0" pause\nexit /b %ARMSTUDIO_EXIT%')
    if (payload/"tools/compute_console.py").is_file():
        cmd(payload/"compute.cmd",LAUNCH_ENV+'set "MUJOCO_GL=disable"\nset "ARMSTUDIO_NO_RENDER=1"\n'
            '"%~dp0runtime\\python.exe" -B -X utf8 "%~dp0tools\\compute_console.py" %*\nexit /b %errorlevel%')


def license_member(name):
    p=PurePosixPath(name)
    n=p.name.casefold()
    return (("licenses" in [s.casefold() for s in p.parts]
             or re.search(r"(^|[_-])(licen[cs]e|copying|copyright|notice)",n))
            and p.suffix.lower() in ("",".txt",".md",".rst",".src"))


def install_wheel(path,spec,runtime,notices):
    site=runtime/"Lib/site-packages"
    found=[]
    with ZipFile(path) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            name=info.filename
            parts=PurePosixPath(name).parts
            if parts[0].endswith(".data"):
                spread={"platlib":site,"purelib":site,"data":runtime,"scripts":runtime/"Scripts",
                        "headers":runtime/"Include"/spec["name"]}
                target=checked_child(spread[parts[1]],"/".join(parts[2:]))
            else:
                target=checked_child(site,name)
            target.parent.mkdir(parents=True,exist_ok=True)
            if target.exists():
                if not target.is_file() or target.read_bytes()!=z.read(name):
                    raise ValueError("发行包文件冲突："+name)
            else:
                with z.open(info) as source,target.open("xb") as dest:
                    shutil.copyfileobj(source,dest)
            if license_member(name) or name.endswith(".dist-info/METADATA"):
                dest=checked_child(notices/spec["name"],name)
                dest.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(target,dest)
                if not name.endswith(".dist-info/METADATA"):
                    found.append(name)
            if name.endswith(".dist-info/entry_points.txt"):
                groups=configparser.ConfigParser(interpolation=None)
                groups.optionxform=str
                groups.read_string(target.read_text(encoding="utf8"))
                for group in ("gui_scripts","console_scripts"):
                    for entry in groups[group] if groups.has_section(group) else ():
                        if not re.fullmatch(r"[A-Za-z0-9_.-]+",entry):
                            raise ValueError("无效的控制台入口")
                        cmd(runtime/"Scripts"/(entry+".cmd"),
                            f'@echo off\n"%~dp0..\\python.exe" "%~dp0entry.py" {spec["name"]} {group} {entry} %*')
    return sorted(found)


def make_zip(source,dest):
    with ZipFile(dest,"x",compression=ZIP_DEFLATED,compresslevel=6,allowZip64=True) as z:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                name="ArmStudio/"+path.relative_to(source).as_posix()
                info=ZipInfo(name,(2020,1,1,0,0,0))
                info.create_system=0
                info.compress_type=ZIP_DEFLATED
                with path.open("rb") as reader,z.open(info,"w") as writer:
                    shutil.copyfileobj(reader,writer)


def add_sandbox(payload, archive):
    archive = Path(archive).resolve()
    companion = archive.with_suffix(".zip.sha256")
    if not companion.is_file():
        raise ValueError("缺少与二维附包同名的 .zip.sha256")
    checksum = digest(archive)
    if companion.read_text(encoding="utf-8-sig").strip().split(maxsplit=1) != [checksum,archive.name]:
        raise ValueError("二维附包 ZIP 文件名或 SHA-256 与发布校验文件不同")
    dest = payload/"sandbox-addon"
    if dest.exists():
        raise ValueError("本次 Git 归档已有 sandbox-addon 目录，不能覆盖")
    prefix = "ArmStudio/sandbox-addon/"
    with ZipFile(archive) as z:
        entries = z.infolist()
        names = [i.filename for i in entries]
        if any(i.is_dir() or not i.filename.startswith(prefix) for i in entries):
            raise ValueError("二维附包只能包含 ArmStudio/sandbox-addon 下的文件")
        paths = [n[len(prefix):] for n in names]
        if (len(set(p.casefold() for p in paths))!=len(paths)
                or any(not p or any(part in ("",".","..") or ":" in part or part.endswith((" ","."))
                                    for part in p.split("/")) for p in paths)):
            raise ValueError("二维附包出现重复或无效的路径")
        inventory = json.loads(z.read(prefix+"files-sha256.json"))
        if not isinstance(inventory,dict) or set(inventory)!=(set(paths)-{"files-sha256.json"}):
            raise ValueError("二维附包的逐文件清单与归档成员不同")
        lock = z.read(prefix+"source-lock.json")
        expected = payload/"tools/portable-sandbox-lock.json"
        if not expected.is_file():
            expected = ROOT/"tools/portable-sandbox-lock.json"
        if lock.replace(b"\r\n",b"\n")!=expected.read_bytes().replace(b"\r\n",b"\n"):
            raise ValueError("二维附包的来源或依赖版本与构建清单不符")
        for relative,entry in zip(paths,entries):
            target=checked_child(dest,relative)
            target.parent.mkdir(parents=True,exist_ok=True)
            with z.open(entry) as reader,target.open("xb") as writer:
                shutil.copyfileobj(reader,writer)
            if relative in inventory and digest(target)!=inventory[relative]:
                raise ValueError("二维附包文件哈希不匹配 · "+relative)
    baseline=json.loads(lock)
    for name,h in baseline["legacy_sources_lf_sha256"].items():
        if digest(checked_child(dest/"sandbox",name))!=h:
            raise ValueError("二维源码与基线不同 · "+name)
    for name,h in baseline["app_sources_lf_sha256"].items():
        if digest(checked_child(dest,SANDBOX_APP_FILES[name]))!=h:
            raise ValueError("双沙盒启动模块与源码基线不同 · "+name)
    return dict(file=archive.name,sha256=checksum,files=len(inventory),
                source_lock_sha256=hashlib.sha256(lock).hexdigest(),root="sandbox-addon")


def build(ref,out,offline,label,sandbox_addon=None):
    if sys.platform!="win32" or sys.version_info<(3,12):
        raise ValueError("请在 Windows 上用 Python 3.12+ 构建")
    out=out.resolve()
    if out.is_relative_to(ROOT):
        raise ValueError("请选择 ArmStudio Git 仓库之外的发布目录")
    out.mkdir(parents=True,exist_ok=True)
    cache=out/"_cache"
    cache.mkdir(exist_ok=True)
    sha=subprocess.check_output(["git","rev-parse","--verify","--end-of-options",ref+"^{commit}"],cwd=ROOT,text=True).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}",label):
        raise ValueError("构建标签仅含英文、数字、下划线或连字符")
    export=out/f"ArmStudio-{sha[:12]}-win64-{label}.zip"
    if export.exists():
        raise FileExistsError(f"已存在 {export.name}，请使用新的 --label")
    def locked_file(name):
        return subprocess.check_output(["git","show",f"{sha}:tools/{name}"],cwd=ROOT)
    wheel_lock=locked_file("portable-wheels.json")
    wheels=json.loads(wheel_lock)
    qt_licenses=json.loads(locked_file("portable-qt-licenses.json"))
    step_licenses=(json.loads(locked_file("portable-step-licenses.json"))
                   if any(r["name"]=="cadquery-ocp-novtk" for r in wheels) else [])
    native_lock_name="portable-cad-native-licenses.json"
    has_native_lock=subprocess.check_output(["git","ls-tree","--name-only",sha,"--",f"tools/{native_lock_name}"],cwd=ROOT)
    native_lock=json.loads(locked_file(native_lock_name)) if has_native_lock else None
    inputs=[dict(filename=n,size=s,sha256=h,url=BASE+n.replace("+","%2B")) for n,s,h in PARTS]
    for name,filename,key,size,h,_ in SUPPLEMENTS:
        url=f"https://files.pythonhosted.org/packages/{key}/{filename}"
        inputs.append(dict(filename=filename,size=size,sha256=h,url=url))
    inputs+=wheels
    inputs+=qt_licenses
    inputs+=step_licenses
    if native_lock:
        inputs.extend({key:row[key] for key in ("filename","url","size","sha256")}
                      for row in native_lock["packages"])
    with ThreadPoolExecutor(max_workers=4) as jobs:
        list(jobs.map(lambda r:obtain(cache,r,offline),inputs))
    with TemporaryDirectory(dir=out,prefix="stage-") as temporary:
        tmp=Path(temporary)
        payload=tmp/"ArmStudio"
        payload.mkdir()
        src_archive=tmp/"tracked.zip"
        shortcuts=subprocess.check_output(["git","ls-tree","--name-only",sha,"--","V1-gamepad.cmd"],cwd=ROOT,text=True).splitlines()
        subprocess.run(["git","archive","--format=zip","-o",str(src_archive),sha,"--",*APP_FILES,*shortcuts],cwd=ROOT,check=True)
        with ZipFile(src_archive) as z:
            z.extractall(payload)
        for shortcut in shortcuts:
            launcher=payload/shortcut
            cmd(launcher,launcher.read_text(encoding="ascii"))
        locked={s.strip() for s in (payload/"requirements-win.lock").read_text(encoding="utf-8-sig").splitlines()
                if s.strip() and not s.startswith("#")}
        if locked!={f"{r['name']}=={r['version']}" for r in wheels}:
            raise ValueError("所选 Git 版本的包清单与便携 wheel 哈希清单不匹配")
        with tarfile.open(cache/PARTS[0][0],"r:gz") as tar:
            tar.extractall(tmp,filter="data")
        runtime=payload/"runtime"
        (tmp/"python").rename(runtime)
        # Keep standard-library source files. Shipped bytecode records build-host paths.
        for folder in sorted(runtime.rglob("__pycache__"),reverse=True):
            if folder.is_dir() and folder.resolve().is_relative_to(runtime.resolve()):
                shutil.rmtree(folder)
        notices=payload/"THIRD-PARTY"
        py_license=notices/"CPython"
        py_license.mkdir(parents=True)
        subprocess.run(["tar","-xf",str(cache/PARTS[1][0]),"-C",str(tmp),"python/licenses","python/PYTHON.json"],check=True)
        shutil.copytree(tmp/"python/licenses",py_license/"licenses")
        shutil.copyfile(tmp/"python/PYTHON.json",py_license/"PYTHON.json")
        shutil.copyfile(runtime/"LICENSE.txt",py_license/"LICENSE.txt")
        vendor={}
        for w in wheels:
            vendor[w["name"]]=install_wheel(cache/w["filename"],w,runtime,notices)
        for name,filename,_,_,_,member in SUPPLEMENTS:
            with tarfile.open(cache/filename,"r:gz") as tar:
                dest=notices/name/"UPSTREAM-LICENSE.txt"
                dest.write_bytes(tar.extractfile(member).read())
                vendor[name].append(dest.name)
        for name in ("PySide6_Essentials","shiboken6"):
            for row in qt_licenses:
                rel="upstream-LICENSES/"+row["upstream_name"]
                dest=checked_child(notices/name,rel)
                dest.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(cache/row["filename"],dest)
                vendor[name].append(rel)
        for row in step_licenses:
            for name in row["packages"]:
                rel="upstream-LICENSES/"+row["upstream_name"]
                dest=checked_child(notices/name,rel)
                dest.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(cache/row["filename"],dest)
                vendor[name].append(rel)
        if native_lock:
            package_dir=notices/"cadquery-ocp-novtk"
            subprocess.run([sys.executable,"-B",str(payload/"tools/cad_native_notices.py"),str(cache),str(package_dir)],check=True)
            vendor["cadquery-ocp-novtk"].extend(sorted(p.relative_to(package_dir).as_posix()
                                                for p in (package_dir/"native-libraries").rglob("*") if p.is_file()))
        if any(not v for v in vendor.values()):
            raise ValueError("缺少发行包许可文本："+str([n for n,v in vendor.items() if not v]))
        (runtime/"python312._pth").write_text(".\nDLLs\nLib\nLib/site-packages\n..\n",encoding="ascii")
        (runtime/"Scripts/entry.py").write_text(
            "from importlib.metadata import distribution\nimport sys\n"
            "dist, group, name = sys.argv[1:4]\nsys.argv = [name, *sys.argv[4:]]\n"
            "fn = distribution(dist).entry_points.select(group=group, name=name)[name].load()\nraise SystemExit(fn())\n",encoding="utf8")
        write_launcher(payload)
        cmd(payload/"python.cmd",LAUNCH_ENV+'"%~dp0runtime\\python.exe" %*\nexit /b %errorlevel%')
        manifest=dict(application_git_commit=sha,python="3.12.14",target="win-amd64",
                      builder_sha256=digest(__file__),wheel_lock_sha256=hashlib.sha256(wheel_lock).hexdigest(),
                      downloads=inputs,third_party_license_paths=vendor)
        gui_builder=payload/"tools/portable_gui_launcher.py"
        if gui_builder.is_file():
            manifest["gui_launcher"]=runpy.run_path(str(gui_builder))["build_gui_launcher"](payload)
        if sandbox_addon:
            manifest["sandbox_addon"]=add_sandbox(payload,sandbox_addon)
        (payload/"portable-manifest.json").write_text(json.dumps(manifest,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
        (notices/"README.txt").write_text("CPython、扩展和关联库的许可见 CPython/。每个发行包目录保留 wheel 许可及 METADATA。"
            "PyOpenGL 与 pyserial 补充了对应版本源发行包根目录的许可。来源与哈希见 ../portable-manifest.json。"
            "PySide6 和 shiboken6 附带上游 v6.12.1 全部 LICENSES 文本。Qt 原始动态库和 SBOM 位于 runtime/Lib/site-packages，可按上游条款检查或替换。\n"
            "Qt 6.12.1 源码 https://download.qt.io/official_releases/qt/6.12/6.12.1/single/\n"
            "PySide6/Shiboken 对应源码 https://github.com/qtproject/pyside-pyside-setup/tree/v6.12.1\n",encoding="utf8")
        guide_tool=payload/"tools/portable_guide.py"
        guide_helpers=runpy.run_path(str(guide_tool)) if guide_tool.is_file() else None
        if guide_helpers:
            guide_helpers["install"](payload)
        else:
            shutil.copyfile(payload/"docs/离线便携版.md",payload/"离线版使用.md")
        if sandbox_addon:
            guide=payload/"离线版使用.md"
            title,body=guide.read_text(encoding="utf8").split("\n",1)
            guide.write_text(title+"\n\n此集成版还可直接双击 [打开二维沙盒](sandbox-addon/打开二维沙盒.cmd)"
                             " 或 [双沙盒手柄联调](sandbox-addon/双沙盒手柄联调.cmd)。"
                             "操作、录制输入和独立记录目录见[二维与联调说明](sandbox-addon/使用说明.md)。\n"+body,
                             encoding="utf8")
        if guide_helpers:
            checked,missing=guide_helpers["inspect"](payload)
            if missing:
                raise ValueError(f"便携版说明包含不可打开的链接 · {missing}")
            print(f"已核对 {len(checked)} 份离线说明、{sum(checked.values())} 个本地链接。")
        with NamedTemporaryFile(dir=out,suffix=".zip",delete=False) as placeholder:
            temp_zip=Path(placeholder.name)
        temp_zip.unlink()
        try:
            make_zip(payload,temp_zip)
            temp_zip.rename(export)
        finally:
            temp_zip.unlink(missing_ok=True)
    h=digest(export)
    export.with_suffix(".zip.sha256").write_text(h+"  "+export.name+"\n",encoding="ascii")
    print(f"{export}\nSHA256 {h}\n{export.stat().st_size} bytes",flush=True)
    return export


if __name__=="__main__":
    parser=argparse.ArgumentParser(description="从受版本控制的工程源码构建 Windows x64 离线 ZIP")
    parser.add_argument("--ref",default="HEAD")
    parser.add_argument("--out",type=Path,default=ROOT.parent/"releases/ArmStudio")
    parser.add_argument("--label",default="preview")
    parser.add_argument("--offline",action="store_true",help="仅使用已核验缓存，禁止下载")
    parser.add_argument("--sandbox-addon",type=Path,help="集成已构建的二维 / 双沙盒联调 ZIP，校验其相邻 .zip.sha256 和包内清单")
    args=parser.parse_args()
    build(args.ref,args.out,args.offline,args.label,args.sandbox_addon)
