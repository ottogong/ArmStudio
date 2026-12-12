"""为 Windows x64 ArmStudio 生成不覆盖主程序的小型二维附包。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory

from build_portable import ROOT, SANDBOX_APP_FILES, checked_child, cmd, digest, install_wheel, make_zip, obtain


def copy_locked_sources(lock, sandbox, addon, ref):
    def write(dest, data, expected):
        data = data.replace(b"\r\n", b"\n")
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"运行源码与基线清单不符，请核对版本 · {dest.name}")
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_bytes(data)

    for path, expected in lock["legacy_sources_lf_sha256"].items():
        write(checked_child(addon/"sandbox",path),checked_child(sandbox,path).read_bytes(),expected)
    if set(SANDBOX_APP_FILES) != set(lock["app_sources_lf_sha256"]):
        raise ValueError("附包启动模块清单不匹配")
    for path, dest in SANDBOX_APP_FILES.items():
        data = (subprocess.check_output(["git","show",f"{ref}:{path}"],cwd=ROOT)
                if ref else (ROOT/path).read_bytes())
        write(addon/dest,data,lock["app_sources_lf_sha256"][path])


def prepare_dependencies(lock,cache,addon):
    runtime = addon/"deps"
    site = runtime/"Lib/site-packages"
    notices = addon/"THIRD-PARTY"
    (runtime/"Scripts").mkdir(parents=True)
    for spec in lock["wheels"]:
        install_wheel(cache/spec["filename"],spec,runtime,notices)
    # The original program requests Windows Consolas. Do not redistribute any system,
    # built-in fallback, test or example fonts. Omit pygame's unrelated demo assets.
    for path in (site/"pygame/tests",site/"pygame/examples",site/"pygame/docs",runtime/"Scripts"):
        target = path.resolve()
        if not target.is_relative_to(runtime.resolve()):
            raise ValueError(f"依赖路径越界 · {target}")
        if target.is_dir():
            shutil.rmtree(target)
    for path in site.rglob("*"):
        if path.is_file() and path.suffix.lower() in (".ttf",".ttc",".otf",".woff",".woff2"):
            path.unlink()
    # Keep installed distribution inventories consistent with this runtime subset.
    for record in site.glob("*.dist-info/RECORD"):
        with record.open(encoding="utf8", newline="") as stream:
            entries = [r for r in csv.reader(stream) if (site/r[0]).is_file()]
        with record.open("w",encoding="utf8",newline="") as stream:
            csv.writer(stream).writerows(entries)
    pygame_notices = notices/"pygame-ce"
    with tarfile.open(cache/lock["pygame_source"]["filename"],"r:gz") as source:
        for member in source.getmembers():
            parts = PurePosixPath(member.name).parts
            if member.isfile() and (parts[1:] == ("docs","LGPL.txt") or parts[1:3] == ("docs","licenses")):
                dest = checked_child(pygame_notices,"/".join(parts[1:]))
                dest.parent.mkdir(parents=True,exist_ok=True)
                dest.write_bytes(source.extractfile(member).read())
    for row in lock["notices"]:
        shutil.copyfile(cache/row["filename"],pygame_notices/row["filename"])
    (notices/"README.txt").write_text(
        "Pygame Community Edition 2.5.8 · LGPL 2.1；其 docs/LGPL.txt、docs/licenses/ 来自相同版本的源码发行包。"
        "补充的 SDL_ttf、纹理和声音库许可来自其上游 Windows 依赖目录。Shapely 附有 BSD、GEOS 和 Windows 发行版许可。"
        "全套依赖 URL、公开源码地址、SHA-256 见 ../source-lock.json。\n"
        "旧沙盒调用 pygame.font.SysFont('consolas', 16)，由 Windows 提供。附包未包含字体文件。"
        "二维扩展以独立 DLL 和 Python 模块形式装在 deps 中。pygame 的 examples、tests、docs 和字体不参与此运行。\n"
        "pygame-ce https://github.com/pygame-community/pygame-ce/tree/2.5.8\n"
        "Shapely https://github.com/shapely/shapely/tree/2.2.0\n",encoding="utf8")


def build(out,sandbox,offline,ref):
    out = out.resolve()
    if out.is_relative_to(ROOT):
        raise ValueError("请将发布目录设在 ArmStudio 仓库之外")
    cache = out/"_cache"
    cache.mkdir(parents=True,exist_ok=True)
    path = "tools/portable-sandbox-lock.json"
    if ref:
        sha = subprocess.check_output(["git","rev-parse","--verify","--end-of-options",ref+"^{commit}"],
                                      cwd=ROOT,text=True).strip()
        index = subprocess.check_output(["git","show",f"{sha}:{path}"],cwd=ROOT)
    else:
        sha = None
        index = (ROOT/path).read_bytes().replace(b"\r\n",b"\n")
    lock = json.loads(index)
    identifier = hashlib.sha256(index).hexdigest()[:12]
    export = out/f"ArmStudio-sandbox-addon-{identifier}-win64.zip"
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda row:obtain(cache,row,offline),[*lock["wheels"],lock["pygame_source"],*lock["notices"]]))
    with TemporaryDirectory(prefix="addon-stage-",dir=out) as tmp:
        base = Path(tmp)/"ArmStudio"
        addon = base/"sandbox-addon"
        addon.mkdir(parents=True)
        copy_locked_sources(lock,sandbox,addon,sha)
        prepare_dependencies(lock,cache,addon)
        (addon/"source-lock.json").write_bytes(index)
        for name,mode in (("打开二维沙盒.cmd","sandbox"),("双沙盒手柄联调.cmd","pair")):
            cmd(addon/name,'@echo off\nsetlocal\nchcp 65001 >nul\n'
                'pushd "%~dp0.." || exit /b 1\n'
                f'call ".\\python.cmd" -X utf8 -u "sandbox-addon\\launch.py" {mode} %*\n'
                'set "result=%errorlevel%"\npopd\nif not "%result%"=="0" pause\nexit /b %result%')
        guide = "docs/双沙盒便携附包.md"
        (addon/"使用说明.md").write_bytes(subprocess.check_output(["git","show",f"{sha}:{guide}"],cwd=ROOT)
                                    if sha else (ROOT/guide).read_bytes().replace(b"\r\n",b"\n"))
        inventory = {p.relative_to(addon).as_posix():digest(p) for p in sorted(addon.rglob("*")) if p.is_file()}
        (addon/"files-sha256.json").write_text(json.dumps(inventory,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
        staged = Path(tmp)/"addon.zip"
        make_zip(base,staged)
        if export.exists():
            if digest(export)!=digest(staged):
                raise FileExistsError("同名附包的内容不同，请用新的 --out 保留两次发布")
        else:
            staged.rename(export)
    export.with_suffix(".zip.sha256").write_text(f"{digest(export)}  {export.name}\n",encoding="ascii")
    return export


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sandbox",type=Path,default=ROOT.parent/"状态机/block_sandbox")
    p.add_argument("--out",type=Path,default=ROOT.parent/"releases/ArmStudio")
    p.add_argument("--offline",action="store_true")
    p.add_argument("--ref",help="从指定 ArmStudio 提交读清单和应用模块；默认读哈希匹配的当前文件")
    a = p.parse_args()
    product = build(a.out,a.sandbox,a.offline,a.ref)
    print(f"{product}\n{product.stat().st_size} bytes\nSHA256 {digest(product)}",flush=True)
