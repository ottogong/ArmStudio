"""用真实 V2 连杆与障碍对照长路线命令行导出的峰值内存、字节和失败发布。"""
import argparse
import csv
from io import BytesIO
import json
from math import cos, radians, sin
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile

from cspace_export_stream import peak_mib,digest

ROOT=Path(__file__).resolve().parents[1]
BASE="9e15dba"


def old_source(folder):
    archive=subprocess.check_output(["git","archive","--format=zip",BASE,"--","main.py","studio"],cwd=ROOT)
    with ZipFile(BytesIO(archive)) as z:
        z.extractall(folder)
    return folder


def fixture(folder):
    from studio.project import Project
    from studio.scene import make_object
    project=Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"带柱的裸臂")
    post=make_object("细立柱","obstacle")
    post.update(pos=[.30*cos(radians(10)),-.15+.30*sin(radians(10))+.244,.12],size=[.008,.008,.08])
    project.data["scene"].append(post)
    project.save()
    return project.root


def run_child(source,project,folder,n,failed=False):
    sys.path.insert(0,str(source))
    from main import main
    a,b=(("-51","150"),("117","150")) if failed else (("-35","80"),("55","80"))
    sys.argv=["main.py",str(project),"--cspace","--compare-paths","--start-deg",*a,"--end-deg",*b,
              "--samples",str(n),"--output",str(folder/"路线.json"),"--csv",str(folder/"路线.csv")]
    started=perf_counter()
    assert main()==0
    print(json.dumps(dict(peak_working_set_mib=round(peak_mib(),2),elapsed_s=round(perf_counter()-started,3))))


def measure(source,project,n,folder,failed=False):
    folder.mkdir()
    command=[sys.executable,"-B","-X","utf8",str(Path(__file__).resolve()),"--child",str(source),
             str(project),str(n),str(folder)]
    if failed:
        command+=["--partial"]
    child=subprocess.run(command,cwd=folder,env=dict(os.environ,MUJOCO_GL="disable",ARMSTUDIO_NO_RENDER="1"),
                         capture_output=True,timeout=240)
    assert child.returncode==0,child.stderr.decode("utf8","replace")
    metrics=json.loads(child.stdout)
    files={ext:digest(folder/("路线."+ext)) for ext in ("json","csv")}
    counts=dict(joint=0,cartesian=0)
    blocked=dict.fromkeys(counts,0)
    failure = ""
    with (folder/"路线.csv").open(encoding="utf-8-sig",newline="") as f:
        for row in csv.DictReader(f):
            route=row["route"]
            assert int(row["index"])==counts[route]
            counts[route]+=1
            blocked[route]+=int(row["blocked"])
            failure=row["failure_code"]
    assert counts["joint"]==n
    if failed:
        assert failure=="joint_limit" and 0<counts["cartesian"]<n
    else:
        assert counts["cartesian"]==n and blocked["joint"]>0 and blocked["cartesian"]==0
    return dict(**metrics,files=files,rows=counts,blocked=blocked,last_failure=failure)


def check(numbers,baseline_only):
    with TemporaryDirectory(prefix="ArmStudio 双路线批量 ") as temp:
        folder=Path(temp)
        old=old_source(folder/"基线")
        project=fixture(folder)
        source=old/"studio/path_correspondence.py"
        original=source.read_text("utf8")
        assert original.count("2 <= samples <= 10000")==1
        result={}
        for n,partial in [(n,False) for n in numbers]+[(181,True)]:
            # Above the real legacy limit the only change in the temporary baseline is this number.
            source.write_text(original.replace("2 <= samples <= 10000","2 <= samples <= 100000")
                              if n>10_000 else original,"utf8")
            key=f"{n}-partial" if partial else str(n)
            before=measure(old,project,n,folder/("旧-"+key),partial)
            pair=dict(baseline=before,baseline_limit_only_relaxed=n>10_000)
            if not baseline_only:
                after=measure(ROOT,project,n,folder/("新-"+key),partial)
                assert before["files"]==after["files"] and before["rows"]==after["rows"],key
                pair.update(stream=after,saved_peak_mib=round(before["peak_working_set_mib"]-
                                                             after["peak_working_set_mib"],2))
                if n==100_000:
                    assert pair["saved_peak_mib"]>40,pair
            result[key]=pair
        return dict(model="V2 本体与 8×8×80 mm 障碍立柱",baseline_ref=BASE,measurements=result)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples",type=int,nargs="+",default=[10000,20000,100000])
    parser.add_argument("--baseline-only",action="store_true")
    parser.add_argument("--report",type=Path)
    parser.add_argument("--child",nargs=4,help=argparse.SUPPRESS)
    parser.add_argument("--partial",action="store_true",help=argparse.SUPPRESS)
    opts=parser.parse_args()
    if opts.child:
        source,project,n,folder=opts.child
        run_child(Path(source),Path(project),Path(folder),int(n),opts.partial)
    else:
        result=check(opts.samples,opts.baseline_only)
        out=json.dumps(result,ensure_ascii=False,indent=2)
        if opts.report:
            opts.report.write_text(out+"\n","utf8")
        print(out)
