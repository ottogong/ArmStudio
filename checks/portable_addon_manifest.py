"""验证主包构建器会拒绝摘要、成员、内容或来源错误的二维附包。"""
import argparse
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tools"))
from build_portable import add_sandbox, digest


def run(source):
    with TemporaryDirectory(prefix="附包校验 ") as temp:
        base=Path(temp)
        completed=add_sandbox(base/"正常",source)
        for reason in ("摘要","成员","内容","来源"):
            target=base/f"{reason}.zip"
            with ZipFile(source) as original,ZipFile(target,"w") as modified:
                for entry in original.infolist():
                    value=original.read(entry)
                    if reason=="内容" and entry.filename.endswith("/launch.py"):
                        value+=b"\n# changed"
                    if reason=="来源" and entry.filename.endswith("/source-lock.json"):
                        value=b"{}"
                    modified.writestr(entry,value)
                if reason=="成员":
                    modified.writestr("ArmStudio/start.cmd",b"changed")
            sha="0"*64 if reason=="摘要" else digest(target)
            target.with_suffix(".zip.sha256").write_text(f"{sha}  {target.name}\n",encoding="utf8")
            try:
                add_sandbox(base/f"暂存{reason}",target)
            except ValueError as exc:
                print(reason,exc)
            else:
                raise AssertionError(f"接受了有错误的附包 · {reason}")
        return completed


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("addon",type=Path)
    print(run(parser.parse_args().addon))
