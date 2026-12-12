"""Windows 普通用户用临时 QEMU TCG 启动无网、无显示的 Ubuntu x86-64 计算验收。"""
import argparse
import base64
import gzip
from hashlib import file_digest, sha256
from io import BytesIO
import json
from math import dist
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.request import urlopen
from zipfile import ZipFile

APP = Path(__file__).resolve().parents[1]
PYPI = "https://files.pythonhosted.org/packages/"
INPUTS = {
    "qemu": (
        "https://qemu.weilnetz.de/w64/2025/qemu-w64-setup-20250826.exe", "sha512",
        "5e6b88318ab1233e6d9cea187f657a8d69c5007fbaaee18c57383abbadf080c2731ccdcfe5c12b021b344b285b4bf2d69f6c80124714a2ac7d5f6a46b7297ccc"),
    "ubuntu": (
        "https://cloud-images.ubuntu.com/minimal/releases/noble/release-20261203/ubuntu-24.04-minimal-cloudimg-amd64.img",
        "sha256", "104057a8e744fa36b713544e6b8e73dc7af2ecbfd4fc24914b518b708906041d"),
    "core": (PYPI+"b8/e1/b90937bb2347e1badf51b57b586db6d1b73000146f37d9f7d4747b9958f8/"
             "mujoco_core-4.1.0-cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl", "sha256",
             "9c35d8549a606c173328d1a50b0c2fa470e27f6ed0e57dadc2e1f1db1ff674dc"),
    "numpy": (PYPI+"99/61/522b973ba38987b22a4a71beaed2ea6ac9fd4f687baaa2bc9a45100625e0/"
              "numpy-2.5.5-cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl", "sha256",
              "704d819265e5d1064d932968e9ee85fff2103ccc78c05b878c06943ba27b8507"),
    "iso_tool": (PYPI+"6a/38/0cf20ad9d8371f5a73ebe63891ea3bff92ca9b56948bd686d4ea7c55a5e5/"
                 "pycdlib-1.23.0-py3-none-any.whl", "sha256",
                 "c45d8b18b49a9845e1548c697441632dbd87b29f20ecee819837577f11724a77"),
}


def digest(path, algo="sha256"):
    with path.open("rb") as stream:
        return file_digest(stream, algo).hexdigest()


def sources(directory, fetch):
    directory.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name,(url, algo, expected) in INPUTS.items():
        path = directory/url.rsplit("/", 1)[1]
        if not path.is_file() and fetch:
            with TemporaryDirectory(dir=directory) as scratch:
                temp = Path(scratch)/"download"
                with urlopen(url, timeout=240) as response, temp.open("wb") as out:
                    shutil.copyfileobj(response, out, 1024*1024)
                if digest(temp, algo) != expected:
                    raise ValueError(f"下载文件摘要不符 {url}")
                temp.rename(path)
        if not path.is_file() or digest(path, algo) != expected:
            raise ValueError(f"缓存缺失或摘要不符，请核对 {url} 对应的 {path}")
        paths[name] = path
    return paths


def seed_iso(work, files, revision, mode):
    sys.path.insert(0, str(files["iso_tool"]))
    import pycdlib
    commit = subprocess.check_output(["git","rev-parse","--verify","--end-of-options",revision+"^{commit}"],
                                     cwd=APP,text=True).strip()
    source = work/"source.zip"
    tracked = ["main.py","studio","examples/V2_J1_J2","tools/requirements-headless.txt"]
    if mode in ("baseline", "both"):
        tracked.extend(["examples/V1_B125", "checks/minimal_compute.py"])
    if mode in ("incremental", "both"):
        tracked.extend(["tools/compute_console.py", "assets/telemetry/encoder-observations.jsonl"])
    if mode == "daily":
        tracked.extend(["tools/compute_console.py","examples/Arm500_R2","examples/xy_obstacle","examples/pose_stage",
                        "examples/bench/input/recordings/keyboard-demo.pad.json"])
    subprocess.run(["git","archive","--format=zip",f"--output={source}",commit,"--",*tracked],
                   cwd=APP, check=True)
    guest = APP/"checks/linux_compute_guest.py"
    payload = {"source.zip":source,"numpy.whl":files["numpy"],"core.whl":files["core"],"guest.py":guest}
    if mode == "daily":
        payload["daily.py"] = APP/"checks/linux_compute_daily.py"
    if mode in ("lifetime", "legacy-lifetime"):
        payload["lifetime.py"] = APP/"checks/linux_worker_lifetime.py"
    if mode == "pipe-close":
        previous = "141185d"
        old_archive = work/"stream-before.zip"
        subprocess.run(["git","archive","--format=zip",f"--output={old_archive}",previous,"--",
                        "studio","examples/V2_J1_J2"], cwd=APP, check=True)
        payload.update({"before.zip":old_archive,"pipe.py":APP/"checks/linux_stdio_pipe.py"})
    if mode == "pad-io":
        old_sandbox = APP.parent/"状态机/block_sandbox/gamepad_exchange.py"
        lock = json.loads(subprocess.check_output(["git","show",f"{commit}:tools/portable-sandbox-lock.json"], cwd=APP))
        data = old_sandbox.read_bytes().replace(b"\r\n", b"\n")
        if sha256(data).hexdigest() != lock["legacy_sources_lf_sha256"]["gamepad_exchange.py"]:
            raise ValueError("二维维护源文件与所选提交的锁清单不匹配")
        duplicate = work/"gamepad_exchange.py"
        duplicate.write_bytes(data)
        payload.update({"pad.py":APP/"checks/gamepad_snapshot_sharing.py","legacy.py":duplicate})
    stamp = dict(commit=commit, mode=mode, sha256={name:digest(path) for name,path in payload.items()})
    # cloud-init recognises a read-only CIDATA volume. The guest sends its result to an emulated
    # serial port backed by a host file; there are no network devices or shared host folders.
    config = """#cloud-config
ssh_deletekeys: false
ssh_genkeytypes: []
package_update: false
package_upgrade: false
runcmd:
  - [sh, -c, 'mkdir -p /mnt/armstudio; mount -o ro /dev/sr0 /mnt/armstudio && /usr/bin/python3 -B -X utf8 /mnt/armstudio/guest.py /mnt/armstudio > /dev/ttyS0 2>&1; sync; systemctl poweroff']
"""
    text = {"meta-data":f"instance-id: armstudio-{commit[:12]}\nlocal-hostname: armstudio-test\n",
            "user-data":config,"network-config":"version: 2\nethernets: {}\n",
            "manifest.json":json.dumps(stamp)}
    image = pycdlib.PyCdlib()
    image.new(interchange_level=3, vol_ident="CIDATA", rock_ridge="1.09")
    for name,path in payload.items():
        image.add_file(str(path), iso_path="/"+name.upper()+";1", rr_name=name)
    buffers = []
    for i,(name,value) in enumerate(text.items()):
        buf = BytesIO(value.encode("utf8"))
        buffers.append(buf)
        image.add_fp(buf, len(buf.getvalue()), iso_path=f"/ITEM{i}.TXT;1", rr_name=name)
    iso = work/"seed.iso"
    image.write(str(iso))
    image.close()
    return iso, stamp


def check(args, work, seed_builder=seed_iso):
    files = sources(args.cache.resolve(), args.download)
    iso, stamp = seed_builder(work, files, args.ref, args.mode)
    extract = work/"qemu"
    extract.mkdir()
    archiver = args.sevenzip or shutil.which("7z.exe")
    if not archiver:
        raise ValueError("请用 --sevenzip 提供现有 7z.exe 的路径（需支持 NSIS）")
    subprocess.run([archiver, "x", "-y", "-bd", f"-o{extract}", files["qemu"]],
                   check=True, stdout=subprocess.DEVNULL)
    runner = extract/"qemu-system-x86_64.exe"
    version = subprocess.check_output([runner, "--version"], text=True).splitlines()[0]
    # The pinned official image has a separate XBOOTLDR partition (GPT entry 3.img in 7-Zip).
    # Read its own kernel and root identifier; skip systemd's wait for an intentionally absent NIC.
    subprocess.run([archiver, "x", "-y", "-bd", f"-o{work}", files["ubuntu"], "3.img"],
                   stdout=subprocess.DEVNULL, check=True)
    boot = work/"3.img"
    grub = subprocess.check_output([archiver, "e", "-so", boot, "grub/grub.cfg"])
    found = re.search(rb"^\s*linux\s+/([a-zA-Z0-9._-]+)\s+root=(PARTUUID=[a-fA-F0-9-]+)", grub, re.M)
    if not found:
        raise ValueError("镜像内没有可辨认的 GRUB 内核与根分区")
    kernel, rootid = (x.decode("ascii") for x in found.groups())
    subprocess.run([archiver,"e","-y","-bd",f"-o{work}",boot,kernel,"microcode.cpio"],
                   stdout=subprocess.DEVNULL, check=True)
    boot.unlink()
    log = args.log.resolve()
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.exists():
        raise FileExistsError(f"串口日志已存在 {log}")
    # Doubling commas escapes them in QEMU's -drive key/value syntax.
    image = str(files["ubuntu"]).replace(",", ",,")
    command = [runner,"-accel","tcg,thread=multi","-cpu","max","-smp","2","-m","2304",
               "-display","none","-vga","none","-nic","none","-monitor","none","-no-reboot",
               "-kernel",work/kernel, "-initrd",work/"microcode.cpio","-append",
               f"root={rootid} ro console=ttyS0 systemd.mask=systemd-networkd-wait-online.service",
               "-serial","file:guest-serial.log","-drive",f"file={image},format=qcow2,if=virtio,snapshot=on",
               "-cdrom",iso]
    started = monotonic()
    try:
        proc = subprocess.run(command, cwd=extract, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=2400 if args.mode=="package" else 1200, creationflags=subprocess.CREATE_NO_WINDOW)
    finally:
        capture = extract/"guest-serial.log"
        if capture.is_file():
            shutil.copyfile(capture, log)
    serial = log.read_bytes() if log.is_file() else b""
    data = re.search(rb"ARMSTUDIO_GUEST_RESULT=([A-Za-z0-9+/=]+)", serial)
    if not data:
        raise RuntimeError(f"未收到 Linux 验收结果，QEMU 退出 {proc.returncode}，检查 {log}\n"
                           +proc.stderr.decode(errors="replace")[-1200:])
    result = json.loads(base64.b64decode(data[1], validate=True))
    assert (not result["ok"] or result["commit"] == stamp["commit"]) and digest(files["ubuntu"]) == INPUTS["ubuntu"][2]
    diagnostic = re.search(rb"ARMSTUDIO_NATIVE_ABI=(\{[^\r\n]+\})", serial)
    report = dict(ok=bool(result["ok"] and proc.returncode==0), guest=result,
                native_backend=json.loads(diagnostic[1]) if diagnostic else None,
                package_sources={k:{"url":url,algo:h} for k,(url,algo,h) in INPUTS.items()},
                media=stamp, qemu=version, accelerator="TCG", guest_wall_s=round(monotonic()-started, 2),
                guest_ram_mib=2304, guest_cpus=2, host_os=os.name, cloud_disk_unchanged=True,
                serial_sha256=digest(log), emulator_exit=proc.returncode)
    if args.mode == "daily" and report["ok"]:
        daily = result["result"]["daily"]
        zipped = re.search(rb"ARMSTUDIO_GUEST_HTML=([A-Za-z0-9+/=]+)", serial)
        assert zipped
        html = gzip.decompress(base64.b64decode(zipped[1],validate=True))
        assert len(html) == daily["short_compare"]["html_bytes"] and sha256(html).hexdigest() == daily["short_compare"]["html_sha256"]
        if args.html:
            args.html.parent.mkdir(parents=True,exist_ok=True)
            with args.html.open("xb") as f:
                f.write(html)
        checked = work/"windows-same-commit"
        with ZipFile(work/"source.zip") as z:
            z.extractall(checked)
        output = subprocess.check_output([sys.executable,"-B","-X","utf8",APP/"checks/linux_compute_daily.py",
                                          checked,work/"Windows tests","--models-only"], encoding="utf8", timeout=90)
        windows = json.loads(output)["models"]
        max_delta = 0.
        for name,row in windows.items():
            linux = daily["models"][name]
            for key in ("kinds","passive","cspace_axes","local_rank","planar_mapping"):
                assert row.get(key) == linux.get(key), (name,key)
            for key in ("world_xyz_m","master_follower_m"):
                if row.get(key) is not None:
                    max_delta = max(max_delta,dist(row[key],linux[key]))
        assert max_delta < 1e-8
        report["same_revision_windows_models"] = windows
        report["windows_linux_position_max_difference_m"] = max_delta
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True, help="五个带摘要的公开二进制缓存路径")
    parser.add_argument("--download", action="store_true", help="下载缓存中缺少的公开文件")
    parser.add_argument("--sevenzip", type=Path, help="本机已有的 7z.exe，仅用于解压 QEMU，不执行安装器")
    parser.add_argument("--ref", default="HEAD", help="只从所选 Git 提交提取程序和两个内置工程")
    parser.add_argument("--mode", choices=("baseline","incremental","both","daily","lifetime","legacy-lifetime","pipe-close","pad-io"),
                        default="baseline", help="核心回归、增量、日常操作或宿主突然退出。legacy-lifetime 仅用于对照旧版")
    parser.add_argument("--log", type=Path, required=True, help="新的本地串口日志文件，不覆盖")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--html", type=Path, help="保存 daily 模式真实由客机生成的小图，不覆盖")
    args = parser.parse_args()
    if args.html and (args.mode != "daily" or args.html.exists()):
        parser.error("--html 仅用于 daily 模式，请选择一个尚不存在的新文件")
    with TemporaryDirectory(prefix="ArmStudio Linux TCG ") as directory:
        result = check(args, Path(directory))
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf8")
    print("Linux", result["guest"]["kernel"], "通过" if result["ok"] else "失败", args.report)
    sys.exit(0 if result["ok"] else 1)
