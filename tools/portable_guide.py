"""在包内生成离线版首页，按实际目录验证 V2 用法、截图、实录与证据的本地链接。"""
from hashlib import sha256
import json
from pathlib import Path
import posixpath
import re
from urllib.parse import unquote,urlsplit

GUIDES=("离线版使用.md","README.md","docs/离线便携版.md","docs/双轴构型空间与无渲染运行.md",
        "docs/外部Python只计算会话.md","docs/V2交互与操作验收.md","docs/V2编码器实时对照.md",
        "docs/V2装配轴与端面基准.md","docs/末端毫米定位与微调.md","assets/tutorials/操作短片.md",
        "docs/手柄窗口响应诊断.md","docs/无渲染本地进程接口.md","docs/无渲染逐步试走路点.md",
        "docs/双轴路径反向对照.md","docs/终端录制与窗口复现.md","docs/只计算运行入口.md",
        "docs/双轴构型局部映射.md","docs/构型图上的端面切向.md","docs/只计算便携版.md")
LINK=re.compile(r'\]\((<[^>]+>|[^()]+)\)')
NAMED=re.compile(r'(!?)\[([^\[\]\n]*)\]\((<[^>\n]+>|[^()\n]+)\)')


def local(link):
    token=link.strip("<>")
    if token.startswith(("#","/","//")) or urlsplit(token).scheme:
        return None
    return token


def install(root):
    source=root/"docs/离线便携版.md"
    def adjust(match):
        target=local(match[1])
        if not target:
            return match[0]
        location,sep,fragment=target.partition("#")
        return "]("+posixpath.normpath("docs/"+location)+sep+fragment+")"
    (root/"离线版使用.md").write_text(LINK.sub(adjust,source.read_text("utf8")),"utf8")
    prepare_references(root)


def documents(root,starts):
    """遍历离线读者从入口实际可以打开的 Markdown，允许文档相互引用。"""
    todo=list(starts)
    visited=set()
    while todo:
        page=todo.pop()
        if page in visited:
            continue
        visited.add(page)
        path=root/page
        data=path.read_text("utf8")
        yield page,data
        for link in LINK.findall(data):
            target=local(link)
            if not target:
                continue
            dest=(path.parent/unquote(target.partition("#")[0])).resolve()
            if dest.is_relative_to(root) and dest.suffix.lower()==".md" and dest.is_file():
                todo.append(dest.relative_to(root).as_posix())


def prepare_references(root):
    root=Path(root).resolve()
    refs={}
    index=root/"docs/原工作区资料索引.md"
    lock=root/"sandbox-addon/source-lock.json"
    locked=json.loads(lock.read_bytes())["legacy_sources_lf_sha256"] if lock.is_file() else {}
    for page,data in documents(root,GUIDES):
        path=root/page
        def replace(match):
            image,title,link=match.groups()
            target=local(link)
            if not target:
                return match[0]
            name,sep,fragment=target.partition("#")
            canonical=posixpath.normpath(posixpath.join(posixpath.dirname(page),unquote(name)))
            if not canonical.startswith("../"):
                return match[0]
            legacy=canonical.removeprefix("../状态机/block_sandbox/")
            if legacy!=canonical and legacy in locked:
                candidate=root/"sandbox-addon/sandbox"/legacy
                if candidate.is_file() and sha256(candidate.read_bytes().replace(b"\r\n",b"\n")).hexdigest()==locked[legacy]:
                    actual=posixpath.relpath(candidate.relative_to(root).as_posix(),posixpath.dirname(page) or ".")
                    return f"{image}[{title}]({actual}{sep}{fragment})"
            # Preserve exact source-workspace references without linking portable readers into a missing directory.
            number=refs.setdefault(canonical,len(refs)+1)
            actual=posixpath.relpath(index.relative_to(root).as_posix(),posixpath.dirname(page) or ".")
            return f"[{title}（原工作区）]({actual}#ws-{number})"
        adapted=NAMED.sub(replace,data)
        if adapted!=data:
            path.write_text(adapted,"utf8")
    if refs:
        lines=["# 原工作区资料索引","",
               "这些材料单独保存在开发工作区，例如原始 CAD、相机照片和历次发行验收。下面保留它们相对于 ArmStudio 源代码目录的位置。"
               "只使用便携包即可运行已随包提供的示例。","","| 编号 | 原资料位置 |","| --- | --- |"]
        lines.extend(f'| <a id="ws-{n}"></a>{n} | `{ref}` |' for ref,n in refs.items())
        index.write_text("\n".join(lines)+"\n","utf8")


def inspect(root):
    root=Path(root).resolve()
    checked={}
    missing=[]
    for guide,data in documents(root,GUIDES):
        source=root/guide
        count=0
        for m in LINK.finditer(data):
            target=local(m[1])
            if not target:
                continue
            dest=(source.parent/unquote(target.partition("#")[0])).resolve()
            if not dest.is_relative_to(root) or not dest.exists():
                missing.append((guide,target))
            count+=1
        checked[guide]=count
    return checked,missing
