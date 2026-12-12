"""核对长构型线在只计算 CLI 中的逐字节兼容性、文件事务与进程峰值内存。"""
import argparse
from ctypes import byref, c_size_t, sizeof, Structure
from ctypes import wintypes
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
START=(-.2,-.3)
END=(.23,.4)


def peak_mib():
    if os.name=="nt":
        import ctypes as ct
        class Info(Structure):
            _fields_=[("cb",wintypes.DWORD),("faults",wintypes.DWORD)]+[(n,c_size_t) for n in
                      ("peak","rss","paged_peak","paged","nonpaged_peak","nonpaged","pagefile","pagefile_peak")]
        stat=Info(cb=sizeof(Info))
        if not ct.windll.psapi.GetProcessMemoryInfo(wintypes.HANDLE(-1),byref(stat),stat.cb):
            raise ct.WinError()
        return stat.peak/2**20
    import resource
    value=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return value/(2**20 if sys.platform=="darwin" else 1024)


def child(project,mode,number,folder):
    from math import degrees,radians
    from time import perf_counter
    from studio.cspace_cli import csv_bytes,make_report
    from studio.headless import open_project,freeze
    from main import main
    prefix=folder/mode
    j,c=prefix.with_suffix(".json"),prefix.with_suffix(".csv")
    start,end=tuple(map(degrees,START)),tuple(map(degrees,END))
    then=perf_counter()
    if mode=="materialized":
        with open_project(project) as s:
            space=freeze(s)
            report=make_report(space,tuple(map(radians,start)),tuple(map(radians,end)),samples=number,grid=(17,13))
            report["snapshot_time_s"]=s.clock
        encoded=(json.dumps(report,ensure_ascii=False,allow_nan=False,separators=(",",":"))+"\n").encode("utf8")
        table=csv_bytes(report)
        j.write_bytes(encoded)
        c.write_bytes(table)
    else:
        sys.argv=["main.py",str(project),"--cspace","--start-deg",*map(str,start),"--end-deg",*map(str,end),
                  "--samples",str(number),"--grid","17","13","--output",str(j),"--csv",str(c)]
        assert main()==0
    result=dict(peak_mib=peak_mib(),wall_s=perf_counter()-then)
    assert "PySide6" not in sys.modules
    print(json.dumps(result))


def digest(file):
    h=sha256()
    with file.open("rb") as src:
        for chunk in iter(lambda:src.read(1024*1024),b""):
            h.update(chunk)
    return dict(bytes=file.stat().st_size,sha256=h.hexdigest())


def interrupt(folder,project):
    from unittest.mock import patch
    from studio.configuration_space import ConfigurationSpace
    from studio.cspace_cli import run
    from types import SimpleNamespace
    original=ConfigurationSpace.line_samples
    def broken(self,*args,**kwargs):
        total,points=original(self,*args,**kwargs)
        def rows():
            for i,p in enumerate(points):
                if i==12:
                    raise OSError("模拟输出过程中断")
                yield p
        return total,rows()
    files=[folder/"保留.json",folder/"保留.csv"]
    for path in files:
        path.write_bytes(b"keep")
    params=SimpleNamespace(output=files[0],csv=files[1],overwrite=True,from_checkpoint=None,
                           start_deg=None,end_deg=None,samples=37,grid=None)
    with patch.object(ConfigurationSpace,"line_samples",broken):
        try:
            run(project,params)
        except OSError as err:
            assert str(err)=="模拟输出过程中断"
        else:
            raise AssertionError("故障未透出")
    assert all(path.read_bytes()==b"keep" for path in files)
    assert not list(folder.glob(".armstudio-export-*"))


def exercise(number):
    from studio.project import Project
    from studio.scene import make_object
    with TemporaryDirectory(prefix="ArmStudio 长构型导出 ") as temp:
        folder=Path(temp)
        p=Project.open(APP/"examples/bench").save_as(folder/"构型输出工程")
        wall=make_object("横挡","obstacle")
        wall.update(pos=[.165,0,.041],size=[.09,.075,.075])
        p.data["scene"].append(wall)
        p.save()
        project=p.root/"project.json"
        env=dict(os.environ,PYTHONUTF8="1",ARMSTUDIO_NO_RENDER="1",MUJOCO_GL="disable")
        modes={}
        for mode in ("materialized","stream"):
            result=subprocess.run([sys.executable,"-B","-X","utf8",__file__,"--child",mode,
                    "--samples",str(number),"--project",str(project),"--folder",str(folder)],
                    env=env,capture_output=True,encoding="utf8",timeout=170)
            assert result.returncode==0,result.stderr
            modes[mode]=json.loads(result.stdout)
        hashes={}
        for suffix in ("json","csv"):
            a=digest(folder/("stream."+suffix))
            assert digest(folder/("materialized."+suffix))==a,suffix
            hashes[suffix]=a
        saved=modes["materialized"]["peak_mib"]-modes["stream"]["peak_mib"]
        if number>=40000:
            assert saved>20,(saved,modes)
        interrupt(folder,project)
        return dict(samples=number,grid=[17,13],raw_files=hashes,processes=modes,
                    peak_mib_saved=saved,two_existing_files_preserved_on_interruption=True)


if __name__=="__main__":
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument("--samples",type=int,default=65001)
    a.add_argument("--report",type=Path)
    a.add_argument("--child",choices=("materialized","stream"))
    a.add_argument("--project",type=Path)
    a.add_argument("--folder",type=Path)
    opts=a.parse_args()
    if opts.child:
        child(opts.project,opts.child,opts.samples,opts.folder)
    else:
        data=exercise(opts.samples)
        out=json.dumps(data,ensure_ascii=False,indent=2)
        if opts.report:
            opts.report.write_text(out+"\n",encoding="utf8")
        print(out)
