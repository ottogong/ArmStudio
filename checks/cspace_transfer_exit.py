"""Windows reclaims the private F5 result after even an abrupt writer or reader exit."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep

HERE=Path(__file__).resolve()
ROOT=HERE.parents[1]
sys.path.insert(0,str(ROOT))


def await_file(p,process):
    end=monotonic()+25
    while not p.is_file():
        if process.poll() is not None or monotonic()>end:
            raise RuntimeError("测试子进程没有发出就绪信号")
        sleep(.01)
    return p


def child(folder,mode):
    from studio.script_cspace import ConfigurationJob,open_rows
    from studio.control import Session
    if mode=="owner":
        arm=Session.load(ROOT/"examples/V2_J1_J2",render=False)
        job=ConfigurationJob(arm,[.55,1.5],[1.,1.4],4097)
        job.start()
        job.join()
        assert not job.error
        path=job.path
        (folder/"info.tmp").write_text(json.dumps([str(path),path.stat().st_size]),"utf8")
        (folder/"info.tmp").replace(folder/"info.json")
        while not (folder/"exit-owner").exists():
            sleep(.01)
        os._exit(67)
    path=Path(json.loads((folder/"info.json").read_bytes())[0])
    with open_rows(path) as stream:
        (folder/"reading").touch()
        while not (folder/"exit-reader").exists():
            sleep(.01)
        lines=[s for group in stream for s in json.loads(group)]
        assert len(lines)==4097 and lines[0]["q"]==[.55,1.5] and lines[-1]["q"]==[1.,1.4]
        os._exit(68)


def run(folder,reader):
    folder.mkdir()
    env=dict(os.environ,TMP=str(folder),TEMP=str(folder),MUJOCO_GL="disable",PYTHONUTF8="1")
    exe=Path(sys.executable).with_name("python.exe")
    argv=[exe,"-B","-X","utf8",HERE,"--child",folder]
    processes=[]
    try:
        owner=subprocess.Popen([*argv,"--mode","owner"],cwd=folder,env=env)
        processes.append(owner)
        path,size=json.loads(await_file(folder/"info.json",owner).read_bytes())
        p=Path(path)
        assert p.parent==folder and p.name.startswith("armstudio-cspace-") and size>300000
        if reader:
            client=subprocess.Popen([*argv,"--mode","reader"],cwd=folder,env=env)
            processes.append(client)
            await_file(folder/"reading",client)
        (folder/"exit-owner").touch()
        assert owner.wait(10)==67
        if reader:
            (folder/"exit-reader").touch()
            assert client.wait(10)==68
        end=monotonic()+3
        while p.exists() and monotonic()<end:
            sleep(.03)
        assert not list(folder.glob("armstudio-cspace-*.jsonl")),list(folder.iterdir())
        return dict(owner_abrupt_exit=True,reader_after_owner=reader,bytes=size,remaining_transfers=0)
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.kill()
                proc.wait(5)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--child",type=Path)
    parser.add_argument("--mode",choices=("owner","reader"))
    args=parser.parse_args()
    if args.child:
        child(args.child,args.mode)
    else:
        if os.name!="nt":
            parser.error("此检查验证 Windows 自动关闭和删除语义")
        with TemporaryDirectory(prefix="ArmStudio 结果回收 ") as td:
            out=json.dumps([run(Path(td)/"写完退出",False),run(Path(td)/"读到一半退出",True)],indent=2)
        if args.report:
            args.report.write_text(out+"\n","utf8")
        print(out)
