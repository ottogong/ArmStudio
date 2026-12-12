"""用实际发给使用者的 Linux ZIP 制作只读光盘并在无显示客机中复验。"""
import argparse
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

sys.path.insert(0,str(Path(__file__).resolve().parent))
import linux_compute_vm as vm


def seed(work,files,package,mode):
    sys.path.insert(0,str(files["iso_tool"]))
    import pycdlib
    package=Path(package).resolve()
    h=vm.digest(package)
    if h!=Path(str(package)+".sha256").read_text("utf-8-sig").split()[0]:
        raise ValueError("Linux 计算 ZIP 与随附 SHA-256 不一致")
    with ZipFile(package) as z:
        metadata=json.loads(z.read("ArmStudioComputeLinux/portable-manifest.json"))
    commit=metadata["application_git_commit"]
    guest=Path(__file__).with_name("linux_release_guest.py")
    layout=guest.with_name("compute_layout_contract.py")
    stamp=dict(commit=commit,filename=package.name,sha256=h,guest_sha256=vm.digest(guest),
               layout_check_sha256=vm.digest(layout),package_bytes=package.stat().st_size)
    config="""#cloud-config
ssh_deletekeys: false
ssh_genkeytypes: []
package_update: false
package_upgrade: false
runcmd:
  - [sh, -c, 'mkdir -p /mnt/armstudio; mount -o ro /dev/sr0 /mnt/armstudio && /usr/bin/python3 -B -X utf8 /mnt/armstudio/guest.py /mnt/armstudio > /dev/ttyS0 2>&1; sync; systemctl poweroff']
"""
    text={"meta-data":f"instance-id: armstudio-release-{commit[:12]}\nlocal-hostname: armstudio-package\n",
          "user-data":config,"network-config":"version: 2\nethernets: {}\n","manifest.json":json.dumps(stamp)}
    cd=pycdlib.PyCdlib()
    cd.new(interchange_level=3,vol_ident="CIDATA",rock_ridge="1.09")
    for name,path in (("release.zip",package),("guest.py",guest)):
        cd.add_file(str(path),iso_path="/"+name.upper()+";1",rr_name=name,file_mode=0o100444)
    cd.add_file(str(layout),iso_path="/LAYOUT.PY;1",rr_name="compute_layout_contract.py",file_mode=0o100444)
    buffers=[]
    for n,(name,value) in enumerate(text.items()):
        buf=BytesIO(value.encode("utf8"))
        buffers.append(buf)
        cd.add_fp(buf,len(buf.getvalue()),iso_path=f"/ITEM{n}.TXT;1",rr_name=name,file_mode=0o100444)
    iso=work/"release.iso"
    cd.write(str(iso))
    cd.close()
    return iso,stamp


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("ref",type=Path,help="已经生成并带 SHA-256 的 Linux 计算 ZIP")
    ap.add_argument("--cache",type=Path,required=True)
    ap.add_argument("--sevenzip",type=Path,required=True)
    ap.add_argument("--report",type=Path,required=True)
    ap.add_argument("--log",type=Path,required=True)
    a=ap.parse_args()
    if any(p.exists() for p in (a.log,a.report)):
        ap.exit(2,"请使用新的日志和报告路径\n")
    a.mode="package"
    a.download=False
    with TemporaryDirectory(prefix="ArmStudio-linux-release-QA-") as d:
        report=vm.check(a,Path(d),seed_builder=seed)
    a.report.parent.mkdir(parents=True,exist_ok=True)
    with a.report.open("x",encoding="utf8") as f:
        f.write(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps(dict(ok=report["ok"],elapsed=report["guest_wall_s"],guest=report["guest"]),ensure_ascii=False))
    raise SystemExit(0 if report["ok"] else 1)
