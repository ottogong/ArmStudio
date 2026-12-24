"""在临时副本运行选定的离线检查。旧测试写入的截图和记录不会覆盖工作区。"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[1]


def run(opts):
    results = []
    with TemporaryDirectory(prefix="ArmStudio-suite-") as tmp:
        root = Path(tmp)
        for part in ("studio", "examples", "checks", "assets", "tools", "docs"):
            if (ROOT/part).is_dir():
                shutil.copytree(ROOT/part, root/part, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for file in ("main.py", "requirements-win.lock", "start.cmd"):
            if (ROOT/file).exists():
                shutil.copyfile(ROOT/file, root/file)
        (root/"evidence").mkdir()
        for name in opts.names:
            start = time.perf_counter()
            check, *args = name.split()
            env = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
                       QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR=opts.scale,
                       ARMSTUDIO_SETTINGS_DIR=str(root/"settings"/check))
            try:
                proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "checks/"+check+".py", *args],
                                      cwd=root, env=env, capture_output=True, timeout=opts.timeout)
                code = proc.returncode
                err = proc.stderr.decode("utf8", "replace")
                out = proc.stdout.decode("utf8", "replace")
                if "Traceback (most recent call last)" in err and code == 0:
                    code = "traceback"
                note = (out+"\n"+err)[-1400:] if code else out.strip()[-350:]
            except subprocess.TimeoutExpired as exc:
                code = "timeout"
                note = (exc.stderr or b"").decode("utf8", "replace")[-800:]
            row = dict(check=name, scale=opts.scale, exit=code, seconds=round(time.perf_counter()-start,2),
                       detail=note.replace(str(root),"<temp>").replace(str(ROOT),"<source>"))
            results.append(row)
            print(name, code, row["seconds"], row["detail"][-320:] if code else "", flush=True)
            opts.report.write_text(json.dumps(results, ensure_ascii=False, indent=2)+"\n", encoding="utf8")
    return int(any(row["exit"] for row in results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("names", nargs="+")
    parser.add_argument("--scale", default="1")
    parser.add_argument("--timeout", type=int, default=330)
    sys.exit(run(parser.parse_args()))
