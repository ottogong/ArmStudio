"""从便携 CPython 内的 distlib Windows GUI 启动器生成可迁移的 ArmStudio.exe。"""
import ctypes as ct
from ctypes import wintypes as wt
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo


MEMBER = "pip/_vendor/distlib/w64.exe"
STUBS = {
    "55b21889fd3d28799b834fba3d29482e7aa1b0519864b790e3914af7cdda666b": "0.4.2",
    "7a319ffaba23a017d7b1e18ba726ba6c54c53d6446db55f92af53c279894f8ad": "0.3.9",
}
LICENSE_HASH = "3c1aefb3b8aa251822749ca9b058016453f88f02e87df75a8c5fc5c254e6eb71"
SHEBANG = b"#!<launcher_dir>\\runtime\\pythonw.exe -I -B\n"
ENTRY = '''import multiprocessing
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    runtime = Path(sys.executable).resolve().parent
    windows = Path(os.environ["SystemRoot"])
    for key in ("PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE", "QT_PLUGIN_PATH",
                "QT_QPA_PLATFORM_PLUGIN_PATH", "QML2_IMPORT_PATH", "QML_IMPORT_PATH"):
        os.environ.pop(key, None)
    os.environ["PYTHONNOUSERSITE"] = "1"
    os.environ["PATH"] = os.pathsep.join(map(str, (runtime, runtime/"DLLs",
        windows/"System32", windows, windows/"System32/WindowsPowerShell/v1.0")))
    from main import main
    raise SystemExit(main())
'''


def _source(payload):
    runtime = payload/"runtime"
    path = runtime/"Lib/site-packages"/MEMBER
    if path.is_file():
        return path.read_bytes(), path.relative_to(payload).as_posix()
    wheels = list((runtime/"Lib/ensurepip/_bundled").glob("pip-*.whl"))
    if len(wheels) != 1:
        raise ValueError("便携运行库缺少唯一可识别的 ensurepip/pip wheel")
    with ZipFile(wheels[0]) as archive:
        return archive.read(MEMBER), wheels[0].relative_to(payload).as_posix()+"!/"+MEMBER


def _set_icon(path, icon):
    """更新锁定 w64 的中性语言图标组 101，保留其清单和版本资源。"""
    reserved, kind, count = struct.unpack_from("<HHH", icon)
    if reserved or kind != 1 or not 1 <= count <= 256 or len(icon) < 6+16*count:
        raise ValueError("应用 ICO 缺少有效图像目录")
    group = bytearray(icon[:6])
    resources = []
    for n in range(count):
        start = 6+16*n
        size, offset = struct.unpack_from("<II", icon, start+8)
        if not size or offset < 6+16*count or offset+size > len(icon):
            raise ValueError("应用 ICO 的图像长度或偏移无效")
        resources.append((3, n+1, icon[offset:offset+size]))
        group.extend(icon[start:start+12]+struct.pack("<H", n+1))
    resources.append((14, 101, bytes(group)))
    k = ct.WinDLL("kernel32", use_last_error=True)
    k.BeginUpdateResourceW.argtypes = [wt.LPCWSTR, wt.BOOL]
    k.BeginUpdateResourceW.restype = wt.HANDLE
    k.UpdateResourceW.argtypes = [wt.HANDLE, ct.c_void_p, ct.c_void_p, wt.WORD, ct.c_void_p, wt.DWORD]
    k.EndUpdateResourceW.argtypes = [wt.HANDLE, wt.BOOL]
    handle = k.BeginUpdateResourceW(str(path), False)
    if not handle:
        raise ct.WinError(ct.get_last_error())
    try:
        for kind, name, content in resources:
            if not k.UpdateResourceW(handle, kind, name, 0, content, len(content)):
                raise ct.WinError(ct.get_last_error())
    except BaseException:
        k.EndUpdateResourceW(handle, True)
        raise
    if not k.EndUpdateResourceW(handle, False):
        raise ct.WinError(ct.get_last_error())


def build_gui_launcher(payload):
    """构建到临时发行根目录，返回可写入 portable-manifest.json 的相对来源清单。"""
    payload = Path(payload).resolve()
    if not (payload/"runtime/pythonw.exe").is_file():
        raise FileNotFoundError("便携解释器缺少 runtime/pythonw.exe")
    stub, source = _source(payload)
    digest = sha256(stub).hexdigest()
    if digest not in STUBS:
        raise ValueError("未知的 distlib Windows GUI 启动器，需核对来源和许可证：" + digest)
    license_text = Path(__file__).with_name("distlib-launcher-LICENSE.txt").read_bytes().replace(b"\r\n", b"\n")
    if sha256(license_text).hexdigest() != LICENSE_HASH:
        raise ValueError("distlib 启动器的原始 BSD-2-Clause 许可文本校验失败")
    icon = (payload/"assets/armstudio.ico").read_bytes()
    contents = BytesIO()
    with ZipFile(contents, "w") as archive:
        archive.writestr(ZipInfo("__main__.py", (1980, 1, 1, 0, 0, 0)), ENTRY.encode("utf8"))
    with TemporaryDirectory(dir=payload) as name:
        staged = Path(name)/"ArmStudio.exe"
        staged.write_bytes(stub)
        _set_icon(staged, icon)
        with staged.open("ab") as f:
            f.write(SHEBANG)
            f.write(contents.getvalue())
        dest = payload/"ArmStudio.exe"
        staged.replace(dest)
    notice = payload/"THIRD-PARTY/distlib-launcher/LICENSE.txt"
    notice.parent.mkdir(parents=True, exist_ok=True)
    notice.write_bytes(license_text)
    return dict(file=dest.name, sha256=sha256(dest.read_bytes()).hexdigest(),
                stub=source, stub_sha256=digest, distlib_version=STUBS[digest],
                license=notice.relative_to(payload).as_posix(), license_sha256=LICENSE_HASH,
                license_source=f"https://github.com/pypa/distlib/blob/{STUBS[digest]}/PC/launcher.c",
                icon="assets/armstudio.ico", icon_sha256=sha256(icon).hexdigest())
