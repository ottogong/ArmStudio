"""只读模板复制后可继续写个人脚本、另存和编辑配置，原件的位和内容不变。"""
import json
import os
from pathlib import Path
import shutil
import stat
import sys
from tempfile import TemporaryDirectory

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.example_workspace import copy_template
from studio.project import Project


def run(tmp):
    src=tmp/"分发模板"
    shutil.copytree(ROOT/"examples/V2_J1_J2",src)
    def tree():
        return {p.relative_to(src).as_posix():(p.stat().st_mode,p.read_bytes() if p.is_file() else None)
                for p in [src,*src.rglob("*")]}
    for p in sorted([src,*src.rglob("*")],key=lambda p:len(p.parts),reverse=True):
        p.chmod(0o555 if p.is_dir() else 0o444)
    initial=tree()
    try:
        a=copy_template(src,tmp/"个人工程")
        b=Project.open(src).save_as(tmp/"另存工程")
        for p in (a,b):
            p.data["name"]="复制后的名字"
            p.save()
            for name in p.data["scripts"]:
                f=p.root/name
                old=f.read_bytes()
                f.write_bytes(old+b"\n# user copy\n")
                assert f.read_bytes().startswith(old)
            assert all(f.stat().st_mode&stat.S_IWUSR for f in p.root.rglob("*") if f.is_file())
        assert tree()==initial
    finally:
        for p in [src,*src.rglob("*")]:
            p.chmod(0o755 if p.is_dir() else 0o644)
    return dict(os=os.name,source_files=sum(data is not None for _,data in initial.values()),
                source_template_modes_and_bytes_unchanged=True,both_personal_copies_writable=True)


if __name__=="__main__":
    with TemporaryDirectory() as t:
        print(json.dumps(run(Path(t))))
