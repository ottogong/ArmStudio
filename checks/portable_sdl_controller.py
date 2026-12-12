"""用正式包内的 pygame-ce 与 SDL 虚拟控制器运行原二维 F6 验收。"""
import argparse
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import runpy
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def child(install, case):
    runtime = install/"runtime"
    packages = install/"sandbox-addon/deps/Lib/site-packages"
    assert Path(sys.executable).resolve() == runtime/"python.exe"
    assert sys.flags.isolated and sys.flags.dont_write_bytecode
    sys.path.insert(0, str(packages))
    import pygame
    from pygame._sdl2 import controller

    pygame_dir = Path(pygame.__file__).resolve().parent
    assert pygame_dir == packages/"pygame" and Path(controller.__file__).resolve().is_relative_to(pygame_dir)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    kernel.GetModuleHandleW.restype = ctypes.c_void_p
    kernel.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint]
    handle = kernel.GetModuleHandleW("SDL2.dll")
    name = ctypes.create_unicode_buffer(32768)
    assert handle and kernel.GetModuleFileNameW(handle, name, len(name))
    dll = Path(name.value).resolve()
    assert dll == pygame_dir/"SDL2.dll"
    pygame.display.init()
    assert pygame.display.get_driver() == "dummy"
    pygame.display.quit()
    runpy.run_path(str(case/"checks/gamepad_three.py"), run_name="__main__")
    for name in ("world", "sandbox_pad"):
        assert Path(sys.modules[name].__file__).resolve() == case/(name+".py")
    # The original app appends a sibling Pocket3 path for its optional vision mode.
    # Place that path inside this fresh temporary layout and prove it stayed absent.
    pocket = case.parents[1]/"Pocket3"
    assert not pocket.exists()
    assert all(Path(p).resolve().is_relative_to(install) or Path(p).resolve() in (case, pocket) for p in sys.path)
    for module in sys.modules.values():
        name = getattr(module, "__file__", None)
        if name and Path(name).is_file():
            path = Path(name).resolve()
            assert path.is_relative_to(install) or path.is_relative_to(case) or path == Path(__file__), path
    files = [runtime/"python.exe", Path(pygame.__file__), Path(controller.__file__), dll]
    metadata = dict(driver="dummy", python=sys.version.split()[0], virtual_device="SDL_JoystickAttachVirtual",
                    bundled_native_files={p.relative_to(install).as_posix():digest(p) for p in files})
    (case/"checks/runtime.json").write_text(json.dumps(metadata), encoding="utf8")


def verify(archive, install, original, output):
    archive, install, original, output = (p.resolve() for p in (archive, install, original, output))
    if output.is_relative_to(install):
        raise ValueError("验收输出请选择安装目录以外的位置")
    archive_sha = digest(archive)
    assert archive_sha == archive.with_suffix(".zip.sha256").read_text("utf-8-sig").split()[0].lower()
    output.mkdir(exist_ok=True, parents=True)
    prefix = "ArmStudio/sandbox-addon/sandbox/"
    with ZipFile(archive) as package, TemporaryDirectory(prefix="手柄 F6 成品验收-") as temporary:
        case = Path(temporary)/"状态机/block_sandbox"
        case.mkdir(parents=True)
        app_files = {}
        for entry in package.namelist():
            if not entry.startswith(prefix) or entry.endswith("/"):
                continue
            rel = entry.removeprefix(prefix)
            if not (case/rel).resolve().is_relative_to(case):
                raise ValueError("归档文件须位于二维工程目录内")
            path = install/"sandbox-addon/sandbox"/rel
            with package.open(entry) as zipped:
                checksum = hashlib.file_digest(zipped, "sha256").hexdigest()
            assert digest(path) == checksum, f"解包的文件与正式 ZIP 不同 {rel}"
            (case/rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, case/rel)
            assert digest(case/rel) == checksum
            app_files[rel] = checksum
        assert {"main.py", "sandbox_pad.py", "world.py"} <= app_files.keys()
        (case/"checks").mkdir(exist_ok=True)
        shutil.copyfile(original, case/"checks/gamepad_three.py")
        original_sha = digest(original)
        assert original_sha == digest(case/"checks/gamepad_three.py")
        driver = Path(temporary)/"probe.py"
        shutil.copyfile(__file__, driver)
        env = os.environ.copy()
        env.update(SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy", SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS="1",
                   PYGAME_HIDE_SUPPORT_PROMPT="1")
        proc = subprocess.run([str(install/"runtime/python.exe"), "-B", "-X", "utf8", str(driver), "--child",
                               str(install), str(case)], cwd=case, env=env, creationflags=subprocess.CREATE_NO_WINDOW,
                              capture_output=True, timeout=85)
        if proc.returncode:
            raise RuntimeError((proc.stdout+proc.stderr).decode("utf8", errors="replace")[-4500:])
        measured = json.loads((case/"checks/gamepad-three.json").read_bytes())
        runtime = json.loads((case/"checks/runtime.json").read_bytes())
        for name, checksum in runtime["bundled_native_files"].items():
            with package.open("ArmStudio/"+name) as zipped:
                assert hashlib.file_digest(zipped,"sha256").hexdigest() == checksum
        manifest = json.loads(package.read("ArmStudio/portable-manifest.json"))
        preview = output/"portable-f6-controller.png"
        shutil.copyfile(case/"scenes/gamepad-three.png", preview)
        size = struct.unpack(">II", preview.read_bytes()[16:24])
        return dict(ok=True, zip=archive.name, zip_sha256=archive_sha, commit=manifest["application_git_commit"],
                    addon_sha256=manifest["sandbox_addon"]["sha256"], packaged_sandbox_files=app_files,
                    original_check=original.name, original_check_sha256=original_sha, runtime=runtime,
                    input_route="F6 / SDL GameController virtual joystick", measured=measured,
                    cube_displacement_mm=math.dist(measured["cube_3_initial_mm"], measured["cube_3_released_mm"]),
                    preview=preview.name, preview_size=size, preview_sha256=digest(preview))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        child(*(Path(p).resolve() for p in sys.argv[2:]))
    else:
        cli = argparse.ArgumentParser(description=__doc__)
        for name in ("archive","install","original_check","output"):
            cli.add_argument(name, type=Path)
        args = cli.parse_args()
        result = verify(args.archive, args.install, args.original_check, args.output)
        (args.output/"portable-f6-controller.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf8")
        print(json.dumps(result["measured"],ensure_ascii=True))
