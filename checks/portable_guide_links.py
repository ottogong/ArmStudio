"""验证跨层离线链接、原始工作区资料及锁定二维源文件的重定向。"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tools import portable_guide as guide


def verify(root):
    root=root.resolve()
    pages,missing=guide.inspect(root)
    assert not missing,missing
    refs=0
    for page,body in guide.documents(root,guide.GUIDES):
        for link in guide.LINK.findall(body):
            target=guide.local(link)
            if not target:
                continue
            location,_,anchor=target.partition("#")
            if anchor.startswith("ws-"):
                index=(root/page).parent/location
                assert f'id="{anchor}"' in index.read_text("utf8"),(page,link)
                refs+=1
    return dict(guides=len(pages),links=sum(pages.values()),workspace_references=refs,missing=missing)


def synthetic(root):
    (root/"docs").mkdir(parents=True)
    source=root/"docs/离线便携版.md"
    source.write_text("[入门](入门.md) · [原始 STEP](../../工程/arm.step) · [网络](https://example.invalid)\n","utf8")
    (root/"docs/入门.md").write_text("[内层](层二.md) · [源码](../../状态机/block_sandbox/world.py)\n","utf8")
    (root/"docs/层二.md").write_text("[留在本页](#轴) · [循环](入门.md) · [原始 STEP](../../工程/arm.step)\n","utf8")
    addon=root/"sandbox-addon"
    (addon/"sandbox").mkdir(parents=True)
    code=b"line one\nline two\n"
    (addon/"sandbox/world.py").write_bytes(code.replace(b"\n",b"\r\n"))
    (addon/"source-lock.json").write_text(json.dumps(dict(legacy_sources_lf_sha256={"world.py":sha256(code).hexdigest()})))
    with patch.object(guide,"GUIDES",("离线版使用.md","docs/离线便携版.md")):
        guide.install(root)
        first=verify(root)
        assert first["workspace_references"]==3 and first["guides"]==5,first
        assert "../sandbox-addon/sandbox/world.py" in (root/"docs/入门.md").read_text("utf8")
        assert (root/"docs/原工作区资料索引.md").read_text("utf8").count("arm.step")==1
        guide.install(root)
        assert verify(root)==first
        last=root/"docs/层二.md"
        last.write_text(last.read_text("utf8")+"[缺失素材](图/丢失.png)\n","utf8")
        assert guide.inspect(root)[1]==[("docs/层二.md","图/丢失.png")]
    return dict(**first,cycles_handled=True,archive_source_lock_verified=True,missing_nested_asset_detected=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive",type=Path,help="检验原样完整版 ZIP 中的可达离线说明")
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="离线路径 ") as tmp:
        folder=Path(tmp)
        result={"fixture":synthetic(folder/"fixture")}
        if args.archive:
            dest=folder/"archive"
            with ZipFile(args.archive) as z:
                assert all((dest/n).resolve().is_relative_to(dest.resolve()/"ArmStudio") for n in z.namelist())
                z.extractall(dest)
            root=dest/"ArmStudio"
            result["archive"]=verify(root)
            result["archive"]["version"]=json.loads((root/"portable-manifest.json").read_bytes())["application_git_commit"]
    data=json.dumps(result,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(data+"\n","utf8")
    print(data)
