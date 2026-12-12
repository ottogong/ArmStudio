"""在不可写安装、独立工作目录和隔离依赖下，使用所给 ZIP 的 Windows 解释器复验 STEP。"""
import argparse
import base64
from contextlib import contextmanager
import csv
import ctypes
from ctypes import wintypes
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import traceback
from zipfile import ZipFile


CAD_PACKAGES = ("cadquery-ocp-novtk", "cadquery-ocp-proxy")


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def loaded_modules():
    """Inspect this interpreter's loaded PE images, including delay-loaded CAD dependencies."""
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    process = kernel.GetCurrentProcess()
    psapi.EnumProcessModules.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE),
                                        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    psapi.GetModuleFileNameExW.argtypes = [wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    n = 128
    while True:
        modules = (wintypes.HMODULE*n)()
        required = wintypes.DWORD()
        if not psapi.EnumProcessModules(process, modules, ctypes.sizeof(modules), ctypes.byref(required)):
            raise ctypes.WinError(ctypes.get_last_error())
        n = required.value // ctypes.sizeof(wintypes.HMODULE)
        if n <= len(modules):
            break
    paths = []
    for h in modules[:n]:
        buf = ctypes.create_unicode_buffer(32768)
        if not psapi.GetModuleFileNameExW(process, h, buf, len(buf)):
            raise ctypes.WinError(ctypes.get_last_error())
        paths.append(Path(buf.value).resolve())
    return paths


def probe(root):
    import OCP
    import OCP.OCP
    from studio.step_geometry import StepAssembly

    assert Path(sys.executable).resolve() == root/"runtime/python.exe", sys.executable
    import site
    assert sys.flags.isolated and not Path.cwd().resolve().is_relative_to(root), (sys.flags, Path.cwd(), root)
    # A directly launched interpreter and a launcher may set the flags differently.
    # The prepared external directory must stay outside the effective module search path.
    user_site = Path(site.getusersitepackages()).resolve()
    assert user_site.is_dir(), f"验收未准备实际的用户 site-packages 目录 {user_site}"
    assert user_site not in [Path(p).resolve() for p in sys.path], f"便携解释器读入了包外的用户依赖目录 {user_site}"
    assert all(p and Path(p).resolve().is_relative_to(root) for p in sys.path), sys.path
    manifest = json.loads((root/"portable-manifest.json").read_bytes())
    versions, verified, libraries = {}, 0, set()
    for package in CAD_PACKAGES:
        dist = metadata.distribution(package)
        versions[package] = dist.version
        record = next(row for row in manifest["downloads"] if row.get("name") == package)
        assert dist.version == record["version"], (package, dist.version, record["version"])
        for rel in dist.files:
            if rel.hash is None:
                continue
            path = Path(dist.locate_file(rel)).resolve()
            assert path.is_relative_to(root/"runtime") and path.is_file(), (package, rel)
            with path.open("rb") as stream:
                raw = hashlib.file_digest(stream, rel.hash.mode).digest()
            actual = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
            assert actual == rel.hash.value and path.stat().st_size == rel.size, f"wheel RECORD 校验失败 {rel}"
            verified += 1
            if path.suffix.lower() == ".dll":
                libraries.add(path)
    assert libraries, "CAD wheel 未包含原生 DLL"
    tree = StepAssembly(root/"assets/import/paired_carriers.step")
    modules = loaded_modules()
    bundled_names = {q.name.lower() for q in libraries}
    cad_images = [p for p in modules if p.name.lower() in bundled_names]
    assert cad_images and all(p in libraries for p in cad_images), cad_images
    foreign_occt = [p for p in modules if p.suffix.lower() == ".dll" and p.stem.startswith("TK")
                    and p not in libraries]
    assert not foreign_occt, f"进程同时加载了包外 Open CASCADE DLL {foreign_occt}"
    assert Path(OCP.OCP.__file__).resolve() in modules
    assert Path(OCP.OCP.__file__).resolve().is_relative_to(root/"runtime")
    for component in ("tkdestep", "tkernel", "tkmesh"):
        assert any(p.stem.lower().partition("-")[0] == component for p in cad_images), component
    return dict(python=sys.version.split()[0], isolated=sys.flags.isolated, no_site_flag=sys.flags.no_site,
                no_user_site_flag=sys.flags.no_user_site,
                user_site_on_path=False, python_relative=Path(sys.executable).relative_to(root).as_posix(),
                ocp_extension=Path(OCP.OCP.__file__).relative_to(root).as_posix(), distributions=versions,
                verified_wheel_files=verified, bundled_cad_dlls=len(libraries), loaded_cad_dlls=len(cad_images),
                other_native_images_outside_bundle_or_windows=[p.name for p in modules
                    if not p.is_relative_to(root) and not p.is_relative_to(Path(os.environ["SYSTEMROOT"]).resolve())],
                loaded_occt_sample=sorted(p.name for p in cad_images if p.stem.lower().startswith(("tkdestep","tkernel","tkmesh"))),
                bundled_auxiliary_dlls=sorted(p.name for p in libraries if not p.stem.lower().startswith("tk")),
                placed_items=len(tree.records), isolated_search_paths=[Path(p).resolve().relative_to(root).as_posix() for p in sys.path])


def check_licenses(root, manifest):
    lock = json.loads((root/"tools/portable-step-licenses.json").read_bytes())
    docs = {}
    for package in CAD_PACKAGES:
        entries = manifest["third_party_license_paths"].get(package, [])
        assert entries, f"发行清单没有 {package} 许可"
        folder = root/"THIRD-PARTY"/package
        for rel in entries:
            path = (folder/rel).resolve()
            assert path.is_relative_to(folder) and path.is_file(), path
        docs[package] = {}
        for item in lock:
            if package not in item["packages"]:
                continue
            rel = "upstream-LICENSES/" + item["upstream_name"]
            assert rel in entries, f"{package} 许可未列入发行清单 {rel}"
            file = folder/rel
            expected = next(row for row in manifest["downloads"] if row["filename"] == item["filename"])
            assert file.stat().st_size == item["size"] and sha(file) == item["sha256"] == expected["sha256"], rel
            docs[package][rel] = item["sha256"]
    names = set(docs[CAD_PACKAGES[0]])
    assert all("upstream-LICENSES/"+k in names for k in (
        "packaging-LICENSE.txt", "OCP-LICENSE.txt", "OCCT-LGPL21.txt", "OCCT-LGPL-exception.txt")), names
    native = root/"tools/portable-cad-native-licenses.json"
    if native.is_file():
        library = CAD_PACKAGES[0]
        base = root/"THIRD-PARTY"/library
        entries = manifest["third_party_license_paths"][library]
        sources = json.loads(native.read_bytes())
        assert json.loads((base/"native-libraries/SOURCES.json").read_bytes()) == sources
        downloads = {r["filename"]:r for r in manifest["downloads"]}
        for package in sources["packages"]:
            assert downloads[package["filename"]]["sha256"] == package["sha256"]
            for notice in package["licenses"]:
                rel = "native-libraries/"+notice["install_as"]
                assert rel in entries and sha(base/rel) == notice["sha256"], rel
                docs[library][rel] = notice["sha256"]
    return docs


@contextmanager
def readonly_install(root, *, template=None):
    row = next(csv.reader([subprocess.check_output(["whoami","/user","/fo","csv","/nh"],encoding="oem").strip()]))
    sid = "*" + row[-1]
    def acl(*args):
        subprocess.run(["icacls",root,*args],check=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    try:
        acl("/deny", f"{sid}:(OI)(CI)(WD,AD,WEA,WA,DC,DE)")
        try:
            with (template or root/"assets/import/paired_carriers.step").open("r+b"):
                raise AssertionError("实际安装模板仍可写")
        except PermissionError:
            pass
        try:
            with (root/"runtime/拒绝创建.tmp").open("xb"):
                raise AssertionError("实际运行时目录仍可创建文件")
        except PermissionError:
            pass
        yield
    finally:
        acl("/remove:d", sid)


def call(args, work, env, phase, worker_result=None):
    start = monotonic()
    proc = subprocess.run(args, cwd=work, env=env, capture_output=True, timeout=120,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode:
        tail = (proc.stdout+proc.stderr)[-4000:].decode("utf-8",errors="replace")
        if worker_result is not None and worker_result.is_file():
            tail += "\n" + worker_result.read_text(encoding="utf-8", errors="replace")[-2000:]
        raise RuntimeError(f"{phase}失败，便携子进程退出码 {proc.returncode}。{tail}")
    return round(monotonic()-start,3)


def stl_corners(path):
    data = path.read_bytes()
    count, = struct.unpack_from("<I", data, 80)
    assert count == 12 and len(data) == 84+50*count
    corners = set()
    for i in range(count):
        for j in range(3):
            corners.add(struct.unpack_from("<3f", data, 84+50*i+12+12*j))
    return corners


def verify(archive, parent):
    from itertools import product
    calculated = sha(archive)
    companion = archive.with_suffix(archive.suffix+".sha256")
    if companion.is_file():
        expected = companion.read_text(encoding="utf-8-sig").split()[0].lower()
        assert calculated == expected, "交付 ZIP 与相邻 SHA-256 文件不符"
    with ZipFile(archive) as z, TemporaryDirectory(prefix="便携 CAD ", dir=parent) as folder:
        manifest = json.loads(z.read("ArmStudio/portable-manifest.json"))
        if not set(CAD_PACKAGES) <= {r.get("name") for r in manifest["downloads"]}:
            raise ValueError("指定 ZIP 的发行清单缺少 STEP 原生依赖，请使用含 CAD 的交付版本")
        base = Path(folder).resolve()
        install = base/"共享 中文 安装"
        for member in z.infolist():
            target = (install/member.filename).resolve()
            if not target.is_relative_to(install/"ArmStudio"):
                raise ValueError("发行 ZIP 内路径越出 ArmStudio")
        z.extractall(install)
        root = install/"ArmStudio"
        work = base/"个人 实验"
        work.mkdir()
        isolated = base/"空 Python 路径"
        (isolated/"Python312/site-packages").mkdir(parents=True)
        temp = base/"临时 文件"
        temp.mkdir()
        profile = base/"个人设置"
        (profile/"Roaming/Python/Python312/site-packages").mkdir(parents=True)
        env = {k:os.environ[k] for k in ("SystemRoot","WINDIR","COMSPEC","SYSTEMDRIVE") if k in os.environ}
        env.update(PATH=str(isolated), PYTHONHOME=str(isolated), PYTHONPATH=str(isolated),
                   PYTHONUSERBASE=str(isolated), USERPROFILE=str(profile), TMP=str(temp), TEMP=str(temp),
                   APPDATA=str(profile/"Roaming"), LOCALAPPDATA=str(profile/"Local"),
                   HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="")
        fixture = root/"assets/import/paired_carriers.step"
        original = sha(fixture)
        script = work/"运行时核验.py"
        shutil.copyfile(__file__, script)
        interpreter = root/"runtime/python.exe"
        with readonly_install(root):
            licenses = check_licenses(root, manifest)
            diag_time = call([interpreter, "-X", "utf8", script, "--probe", root, work/"probe.json"], work, env, "本机 DLL 与 wheel 来源核验")
            scan_time = call([interpreter, "-X", "utf8", "-m", "studio.step_worker", "scan", fixture, "树.json"], work, env, "读取 STEP 树", work/"树.json")
            tree = json.loads((work/"树.json").read_bytes())
            blocks = [n for n in tree["nodes"] if n["part_name"] == "Gauge 12x7x5"]
            assert tree["ok"] and tree["sha256"] == original and len(blocks) == 2
            assert blocks[0]["definition"] == blocks[1]["definition"] and all(n["id"].count("/") == 2 for n in blocks)
            ids = [n["id"] for n in blocks]
            (work/"请求.json").write_text(json.dumps(dict(ids=ids,sha256=original)),encoding="utf-8")
            shutil.copyfile(fixture, work/"重复 支架.step")
            mesh_time = call([env["COMSPEC"], "/d","/c","call",root/"python.cmd","-X","utf8",
                              "-m","studio.step_worker","tessellate","重复 支架.step","网格.json",
                              "--request","请求.json","--out","选件 网格"], work, env, "选件 STL 导出", work/"网格.json")
            result = json.loads((work/"网格.json").read_bytes())
            assert result["ok"] and result["units"] == "mm" and result["sha256"] == original
            assert [m["id"] for m in result["meshes"]] == ids
            bounds = [((32,13,2), (37,25,9)), ((-28,21,10), (-21,26,22))]
            for mesh, (lo, hi) in zip(result["meshes"], bounds):
                path = (work/"选件 网格"/mesh["file"]).resolve()
                assert path.is_relative_to(work/"选件 网格") and path.is_file(), mesh["file"]
                assert stl_corners(path) == set(product(*zip(lo, hi))), mesh
            assert sha(fixture) == original
        diagnostics = json.loads((work/"probe.json").read_bytes())
        return dict(ok=True, zip=archive.name, sha256=calculated, bytes=archive.stat().st_size,
                    adjacent_digest_verified=companion.is_file(), commit=manifest["application_git_commit"],
                    native=diagnostics, core_license_files=licenses, readonly_sid_acl_verified=True,
                    nondeveloper_cwd=True, hostile_python_paths=True, http_proxy_unreachable=True,
                    fixture_sha256=original, ids=ids, target_bounds_mm=bounds, corners_verified=16,
                    probe_s=diag_time, scan_s=scan_time, tessellate_via_python_cmd_s=mesh_time)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--probe"]:
        data = probe(Path(sys.argv[2]).resolve())
        Path(sys.argv[3]).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("zip", type=Path)
        parser.add_argument("--work-parent", type=Path, help="可选，解包所用的临时目录父级")
        parser.add_argument("--report", type=Path)
        args = parser.parse_args()
        if os.name != "nt":
            parser.error("该检查需要 Windows 的 ACL 与进程模块枚举")
        try:
            result = verify(args.zip.resolve(strict=True), args.work_parent)
        except Exception as exc:
            last = traceback.extract_tb(exc.__traceback__)[-1]
            result = dict(ok=False, zip=args.zip.name, error=str(exc) or repr(exc),
                          check=f"{Path(last.filename).name}:{last.lineno} {last.line}")
        report = json.dumps(result, ensure_ascii=False, indent=2)
        if args.report:
            args.report.write_text(report+"\n", encoding="utf-8")
        print(report)
        raise SystemExit(0 if result["ok"] else 1)
