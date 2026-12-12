"""Verify the pre-repair Windows DLLs and copy the notices from their locked archives."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import struct
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from zipfile import ZipFile


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _member(value):
    p = PurePosixPath(value)
    if not value or p.is_absolute() or ".." in p.parts or "\\" in value or ":" in value:
        raise ValueError(f"许可清单成员路径无效：{value}")
    return str(p)


def _imports(data):
    """Read PE32+ import and delay-import module names in loader table order."""
    pe = struct.unpack_from("<I",data,0x3c)[0]
    if data[pe:pe+4]!=b"PE\0\0" or struct.unpack_from("<H",data,pe+24)[0]!=0x20b:
        raise ValueError("CAD 原生模块不是 Windows PE32+")
    count = struct.unpack_from("<H",data,pe+6)[0]
    header = struct.unpack_from("<H",data,pe+20)[0]
    sections = []
    for i in range(count):
        off = pe+24+header+i*40
        _,rva,size,filepos = struct.unpack_from("<IIII",data,off+8)
        sections.append((rva,size,filepos))
    def offset(rva):
        for start,size,filepos in sections:
            if start<=rva<start+size:
                return filepos+rva-start
        raise ValueError("导入目录指向 PE 文件节外")
    names = []
    for directory,stride,name_offset in ((1,20,12),(13,32,4)):
        rva,length = struct.unpack_from("<II",data,pe+24+112+8*directory)
        if not rva:
            continue
        start = offset(rva)
        for entry in range(start,start+length,stride):
            if not any(data[entry:entry+stride]):
                break
            name = struct.unpack_from("<I",data,entry+name_offset)[0]
            if directory==13 and not struct.unpack_from("<I",data,entry)[0]&1:
                name -= struct.unpack_from("<Q",data,pe+24+24)[0]
            i = offset(name)
            names.append(data[i:data.index(b"\0",i)].decode("ascii").lower())
    return names


def repair_fingerprint(original,patched):
    """Reproduce delvewheel 1.13.1 _hashfile with the ordered renamed direct dependencies."""
    h = hashlib.sha256()
    for name in _imports(patched):
        match = re.fullmatch(r".+-([0-9a-f]{32})\.dll",name)
        if match:
            h.update(match[1].encode("ascii")+b"\0")
    h.update(original)
    return h.hexdigest()[:32]


def _read_conda(archive,rows,work):
    result = {}
    with ZipFile(archive) as container:
        for component in {r["stream"] for r in rows}:
            names = [n for n in container.namelist() if n.startswith(component+"-") and n.endswith(".tar.zst")]
            if len(names)!=1:
                raise ValueError(f"{archive.name} 中未找到唯一 {component} 流")
            temp = Path(work)/(component+".tar.zst")
            temp.write_bytes(container.read(names[0]))
            for r in rows:
                if r["stream"]==component:
                    member = _member(r["member"])
                    result[member] = subprocess.check_output(["tar","-xOf",str(temp),member])
    return result


def install_notices(lock,cache,notices_package_dir,wheel_path):
    """Read locked inputs only. Return installed paths relative to the package notice directory."""
    wheel_path,cache,dest = Path(wheel_path),Path(cache),Path(notices_package_dir)
    if wheel_path.name!=lock["wheel"]["filename"] or _sha(wheel_path.read_bytes())!=lock["wheel"]["sha256"]:
        raise ValueError("CAD 原生许可与当前 wheel 不匹配")
    files = {}
    covered = set()
    with ZipFile(wheel_path) as wheel, TemporaryDirectory() as temp:
        native = {n for n in wheel.namelist() if n.startswith("cadquery_ocp_novtk.libs/")
                  and n.lower().endswith(".dll") and not PurePosixPath(n).name.upper().startswith("TK")}
        for pack in lock["packages"]:
            filename = _member(pack["filename"])
            archive = cache/filename
            if archive.stat().st_size!=pack["size"] or _sha(archive.read_bytes())!=pack["sha256"]:
                raise ValueError(f"第三方分发件哈希不符：{filename}")
            rows = pack["licenses"] + pack.get("dlls",[])
            if filename.endswith(".conda"):
                blobs = _read_conda(archive,rows,temp)
            else:
                with tarfile.open(archive,"r:*") as tar:
                    blobs = {}
                    for row in rows:
                        member = tar.getmember(_member(row["member"]))
                        if not member.isfile():
                            raise ValueError("许可文本须为普通文件")
                        blobs[row["member"]] = tar.extractfile(member).read()
            for dll in pack.get("dlls",[]):
                n = dll["wheel_member"]
                if n not in native or n in covered:
                    raise ValueError(f"遗漏或重复的 CAD 原生库映射：{n}")
                original,patched = blobs[dll["member"]],wheel.read(n)
                if _sha(original)!=dll["original_sha256"] or _sha(patched)!=dll["wheel_sha256"]:
                    raise ValueError(f"CAD DLL 哈希不匹配：{n}")
                expected = repair_fingerprint(original,patched)
                if expected!=dll["delvewheel_fingerprint"] or not n.lower().endswith("-"+expected+".dll"):
                    raise ValueError(f"无法由上游 DLL 重现 delvewheel 指纹：{n}")
                covered.add(n)
            for row in pack["licenses"]:
                content = blobs[row["member"]]
                if len(content)!=row["size"] or _sha(content)!=row["sha256"]:
                    raise ValueError(f"许可文本哈希不符：{row['member']}")
                rel = "native-libraries/"+_member(row["install_as"])
                if rel in files:
                    raise ValueError(f"许可文本输出重名：{rel}")
                files[rel] = content
    if native!=covered:
        raise ValueError("仍有 CAD 原生 DLL 没有已核对的来源")
    files["native-libraries/SOURCES.json"] = (json.dumps(lock,ensure_ascii=False,indent=2)+"\n").encode("utf8")
    for rel,data in files.items():
        path = dest/rel
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(data)
    return sorted(files)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description="用现有离线缓存核对 CAD 原生 DLL 和随包许可")
    parser.add_argument("cache",type=Path)
    parser.add_argument("notices",type=Path)
    args = parser.parse_args()
    lock = json.loads(Path(__file__).with_name("portable-cad-native-licenses.json").read_bytes())
    paths = install_notices(lock,args.cache,args.notices,args.cache/lock["wheel"]["filename"])
    print(f"已核对并输出 {len(paths)} 份许可与来源文件。")
