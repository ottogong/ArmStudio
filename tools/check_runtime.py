"""供 Windows 启动器离线检查现有虚拟环境。返回 1 时按项目锁文件安装。"""
from importlib import metadata
from pathlib import Path
import struct
import sys


def mismatches(lock):
    differences = []
    for line in lock.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        package, expected = line.strip().split("==", 1)
        try:
            actual = metadata.version(package)
        except metadata.PackageNotFoundError:
            actual = "missing"
        if actual != expected:
            differences.append(f"{package}: {actual} -> {expected}")
    return differences


if __name__ == "__main__":
    if sys.version_info[:2] != (3,12) or struct.calcsize("P") != 8:
        raise SystemExit(1)
    missing = mismatches(Path(__file__).resolve().parents[1]/"requirements-win.lock")
    if missing:
        print("ArmStudio dependencies:", ", ".join(missing))
    raise SystemExit(int(bool(missing)))
