"""便携附包入口。安装位置是 ArmStudio/sandbox-addon/launch.py。"""
import importlib.util
import os
from pathlib import Path
import runpy
import sys


def main():
    addon = Path(__file__).resolve().parent
    root = addon.parent
    sandbox = addon / "sandbox"
    mode, *args = sys.argv[1:]
    expected = (root / "runtime/python.exe").resolve()
    if Path(sys.executable).resolve() != expected:
        raise SystemExit("请通过包内 python.cmd 或双击二维/联调启动器运行")
    if mode == "pair":
        path = addon/"compat/compare_gamepads.py"
        spec = importlib.util.spec_from_file_location("compare_gamepads",path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.ROOT = root
        sys.argv = [str(path),*args]
        module.main()
        return
    if mode == "receiver":
        import studio
        # 主程序优先，旧预览才从附包内补入对应协议的接收器和反馈模块。
        studio.__path__.append(str(addon/"compat/studio"))
        from studio.gamepad_compare import receive
        receive(*(Path(p).resolve() for p in args))
        return
    if mode not in ("sandbox","check"):
        raise SystemExit("可用模式为 sandbox、pair、receiver 和 check")
    sys.path[:0] = [str(sandbox), str(addon/"deps/Lib/site-packages")]
    os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
    import numpy, pygame, shapely
    pygame.font.init()
    font = pygame.font.match_font("consolas")
    if not font:
        raise SystemExit("原二维界面使用 Windows Consolas 字体，请先在系统字体中安装 Consolas")
    if mode == "check":
        import json
        print(json.dumps(dict(python=sys.executable,pygame_ce=pygame.version.ver,shapely=shapely.__version__,
                              numpy=numpy.__version__,pygame_path=pygame.__file__,shapely_path=shapely.__file__,
                              numpy_path=numpy.__file__,font=font),ensure_ascii=False))
        return
    os.chdir(sandbox)
    script = sandbox/"main.py"
    sys.argv = [str(script),*(args or ["--three"])]
    runpy.run_path(str(script),run_name="__main__")


if __name__ == "__main__":
    main()
