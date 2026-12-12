"""独立核验 V2 只计算入口输出的实际构型圆弧。调用方只需 Python 标准库。"""
import argparse
from hashlib import file_digest
import json
from math import cos, dist, isclose, pi, radians, sin, sqrt
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


POSITION_MM=(83, -124, 175)
EULER_DEG=(19, -23, 31)
SAMPLES=43


def files(project):
    inventory={}
    for path in project.rglob("*"):
        if path.is_file():
            with path.open("rb") as source:
                inventory[path.relative_to(project).as_posix()]=file_digest(source,"sha256").hexdigest()
    return inventory


def rotate(vector):
    """MJCF 的内禀 xyz：对列向量先作用 Rz，再作用 Ry，最后 Rx。"""
    a,b,c=map(radians,EULER_DEG)
    x,y,z=vector
    x,y=cos(c)*x-sin(c)*y, sin(c)*x+cos(c)*y
    x,z=cos(b)*x+sin(b)*z, -sin(b)*x+cos(b)*z
    y,z=cos(a)*y-sin(a)*z, sin(a)*y+cos(a)*z
    return x,y,z


def analytic(length_mm,a,b):
    # Bare extrusion end face: elbow to tip 250 mm, face centre 120 mm above the base plane.
    u,v=length_mm*cos(a),length_mm*sin(a)
    x,y=250*cos(a+b),250*sin(a+b)
    xyz_mm=[p+d for p,d in zip(POSITION_MM,rotate((u+x,v+y,120)))]
    columns=[rotate((-v-y,u+x,0)),rotate((-y,x,0))]
    return ([d/1000 for d in xyz_mm],[[d*pi/180 for d in col] for col in columns])


def geometry(project,length_mm,invoke):
    start,end,elbow=-30,54,77
    report=json.loads(invoke("space",project,"--start-deg",start,elbow,"--end-deg",end,elbow,"--samples",SAMPLES))
    assert report["format"]=="armstudio.cspace/v1" and report["names"]==["J1","J2"]
    assert report["units"]==dict(joint="rad",position="m")
    line=report["line"]
    assert line["complete"] and len(line["samples"])==line["total"]==line["completed"]==SAMPLES
    errors=[]
    for i,row in enumerate(line["samples"]):
        a,b=map(radians,(start+(end-start)*i/(SAMPLES-1),elbow))
        assert dist(row["q"],(a,b))<1e-12, (i,row["q"])
        xyz,_=analytic(length_mm,a,b)
        errors.append(dist(row["xyz"],xyz))
    assert max(errors)<1e-9,(length_mm,max(errors))
    tangent_errors=[]
    local_xyz_errors=[]
    for joint1 in (start,(start+end)/2,end,None):
        # Omitting start checks that both file revisions retain the original J1/J2 reference angles.
        options=() if joint1 is None else ("--start-deg",joint1,elbow)
        local=json.loads(invoke("space",project,"--local",*options))
        assert local["format"]=="armstudio.cspace-differential/v1" and local["names"]==report["names"]
        a,b=map(radians,(30,95) if joint1 is None else (joint1,elbow))
        assert dist(local["q_rad"],(a,b))<1e-10 and local["rank"]==2
        xyz,columns=analytic(length_mm,a,b)
        local_xyz_errors.append(dist(local["xyz_m"],xyz))
        for name,column in zip(report["names"],columns):
            tangent_errors.append(dist(local["tangent_mm_per_deg"][name],column))
    assert max(local_xyz_errors)<1e-9 and max(tangent_errors)<1e-8, (local_xyz_errors,tangent_errors)
    arc=line["samples"]
    sampled_length=sum(dist(p["xyz"],q["xyz"]) for p,q in zip(arc,arc[1:]))
    radius_mm=sqrt(length_mm**2+250**2+2*length_mm*250*cos(radians(elbow)))
    exact_polyline_m=(SAMPLES-1)*2*radius_mm/1000*sin(radians(end-start)/(2*(SAMPLES-1)))
    chord=dist(arc[0]["xyz"],arc[-1]["xyz"])
    assert isclose(sampled_length,exact_polyline_m,abs_tol=1e-9,rel_tol=0) and sampled_length>chord
    return dict(upper_mm=length_mm,samples_checked=SAMPLES,j1_degrees=[start,end],j2_degrees=elbow,
                first_world_m=arc[0]["xyz"],last_world_m=arc[-1]["xyz"],radius_mm=radius_mm,
                sampled_arc_m=sampled_length,chord_m=chord,max_world_error_m=max(errors),
                max_local_position_error_m=max(local_xyz_errors),local_poses=4,tangent_columns_checked=8,
                max_tangent_error_mm_per_deg=max(tangent_errors))


def receipt(result,destination,length):
    assert result["format"]=="armstudio.v2-layout/v1" and result["upper_mm"]==length
    assert Path(result["project"]).resolve()==destination.resolve()
    assert dist(result["base_mm"],POSITION_MM)<1e-10 and dist(result["base_euler_deg"],EULER_DEG)<1e-10
    content=json.loads((destination/"project.json").read_bytes())
    assert dist(content["base"]["pos"],[x/1000 for x in POSITION_MM])<1e-12
    assert dist(content["base"]["euler"],list(map(radians,EULER_DEG)))<1e-12
    assert content["v2_layout"]["hole_from_rail_start_mm"]=={320:29,290:59}[length]


def exercise(template,work,invoke):
    """invoke(*args, ok=0) 返回 stdout；旧包、失败和完成在报告中分别标明。"""
    rows=[line.split() for line in invoke("--help").splitlines()]
    commands={row[0] for row in rows if row}
    assert {"space","copy"}<=commands,"不是可识别的 ArmStudio 只计算命令入口"
    if "layout" not in commands:
        return dict(status="skipped_legacy",reason="该版本公开命令列表没有 layout")
    original=files(template)
    with TemporaryDirectory(prefix="布局 几何 ",dir=work) as folder:
        folder=Path(folder)
        long_arm=folder/"320 mm 试排"
        short_arm=folder/"290 mm 试排"
        receipt(json.loads(invoke("layout",template,long_arm,"--upper-mm",320,"--base-mm",*POSITION_MM,
                                  "--base-deg",*EULER_DEG)),long_arm,320)
        before=files(long_arm)
        first=geometry(long_arm,320,invoke)
        receipt(json.loads(invoke("layout",long_arm,short_arm,"--upper-mm",290)),short_arm,290)
        second=geometry(short_arm,290,invoke)
        after=files(short_arm)
        invalid=folder/"无效孔位"
        invoke("layout",short_arm,invalid,"--upper-mm",305,ok=2)
        assert not invalid.exists()
        invoke("layout",long_arm,short_arm,"--upper-mm",310,ok=2)
        assert files(short_arm)==after and files(long_arm)==before and files(template)==original
        assert set(folder.iterdir())=={long_arm,short_arm}
    return dict(status="passed",base_mm=list(POSITION_MM),base_euler_deg=list(EULER_DEG),cases=[first,second],
                source_files_checked=len(original),long_files_checked=len(before),short_files_checked=len(after),
                invalid_305_rejected=True,existing_project_preserved=True)


def verify(root):
    root=root.resolve(strict=True)
    if (root/"compute.sh").is_file():
        launcher=["sh",str(root/"compute.sh")]
    elif (root/"compute.cmd").is_file():
        # Same pinned dispatcher as compute.cmd; pass Unicode paths directly in argv.
        launcher=[str(root/"runtime/python.exe"),"-B","-X","utf8",str(root/"main.py")]
    else:
        executable=root/"runtime/python.exe"
        launcher=[str(executable) if executable.is_file() else sys.executable,"-B","-X","utf8",
                  str(root/"tools/compute_console.py")]
    with TemporaryDirectory(prefix="计算包外部 cwd ") as tmp:
        work=Path(tmp)
        env=dict(os.environ,PYTHONDONTWRITEBYTECODE="1",MUJOCO_GL="disable",ARMSTUDIO_NO_RENDER="1",
                 ARMSTUDIO_SETTINGS_DIR=str(work/"临时用户"),ARMSTUDIO_COMPUTE_HOME=str(work/"临时用户"))
        def invoke(*args,ok=0):
            p=subprocess.run([*launcher,*map(str,args)],cwd=work,env=env,capture_output=True,
                             encoding="utf-8",timeout=60)
            assert p.returncode==ok,(args,p.returncode,p.stdout[-700:],p.stderr[-1800:])
            return p.stdout
        return exercise(root/"examples/V2_J1_J2",work,invoke)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument("--report",type=Path)
    parser.add_argument("--require-layout",action="store_true",help="待验的新成品缺少 layout 时返回失败")
    args=parser.parse_args()
    result=verify(args.root)
    data=json.dumps(result,ensure_ascii=False,indent=2)+"\n"
    if args.report:
        args.report.write_text(data,"utf8")
    print(data,end="")
    if args.require_layout and result["status"]!="passed":
        raise SystemExit(1)
