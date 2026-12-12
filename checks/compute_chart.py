"""在已发布计算包的隔离解释器中生成离线双图，逐个核对两条路线的原始采样。"""
import argparse
from hashlib import file_digest
import json
from math import cos, degrees, radians, sin
import mmap
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile

HERE=Path(__file__).resolve()
ROOT=HERE.parents[1]
sys.path[:0]=[str(HERE.parent),str(ROOT/"tools")]
from build_compute_portable import NAME,verify
from portable_cad import readonly_install


def digest(path):
    with path.open("rb") as f:
        return file_digest(f,"sha256").hexdigest()


def verify_html(source,html):
    with source.open(encoding="utf-8-sig") as f:
        report=json.load(f)
    with html.open("rb") as f, mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ) as body:
        tag=b'<script type="application/json" id="payload">'
        start=body.find(tag)
        assert start>=0 and body.find(b"<!--ARMSTUDIO_DATA-->")==-1
        start+=len(tag)
        end=body.find(b"</script>",start)
        payload=json.loads(body[start:end])
    assert payload["format"]=="armstudio.offline-path-plot/v1" and payload["names"]==report["names"]
    if report["format"]=="armstudio.cspace/v1":
        keys=["line"]
    else:
        keys=["joint","cartesian"]
    assert len(payload["routes"])==len(keys)
    results={}
    for key,view in zip(keys,payload["routes"]):
        rows=report[key]["samples"]
        assert len(view["samples"])==len(rows)
        assert view["reason"]==((report[key].get("failure") or {}).get("message") or "")
        hits=0
        for i,(row,packed) in enumerate(zip(rows,view["samples"])):
            u=row.get("u",i/max(1,report[key].get("total",len(rows))-1))
            assert packed==[u,*map(degrees,row["q"]),*(v*1000 for v in row["xyz"]),row["blocked"]],(key,i)
            hits+=row["blocked"]
        results[key]=dict(samples=len(rows),blocked=hits)
    return dict(bytes=html.stat().st_size,routes=results)


def smoke_charts(cli,cwd,project,line_file):
    cli("chart",line_file,"--output","关节与端面.html")
    single=verify_html(cwd/line_file,cwd/"关节与端面.html")
    cli("space",project,"--compare-paths","--start-deg","-51","150","--end-deg","117","150",
        "--samples","181","--output","越限前段.json")
    cli("chart","越限前段.json","--output","有效前段.html")
    partial=verify_html(cwd/"越限前段.json",cwd/"有效前段.html")
    assert partial["routes"]["cartesian"]["samples"]==27
    return dict(line=single,partial=partial)


def check(archive,work,samples,source_preview,preserve):
    base=verify(archive)
    expected=Path(str(archive)+".sha256").read_text("utf-8-sig").split()[0]
    assert base["sha256"]==expected.lower()
    with ZipFile(archive) as z:
        z.extractall(work/"安装 中文")
    install=work/"安装 中文"/NAME
    overlay={}
    if source_preview:
        # Keep every byte of the delivered interpreter and dependencies. Only
        # the not-yet-released app adapter, chart files and large export differ.
        for rel in ("tools/compute_console.py","studio/cspace_plot.py","studio/assets/cspace_plot.html",
                    "studio/cspace_cli.py","studio/path_correspondence.py"):
            dest=install/("main.py" if rel=="tools/compute_console.py" else rel)
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(ROOT/rel,dest)
            overlay[rel]=digest(dest)
    py=install/"runtime/python.exe"
    cmd=install/"compute.cmd"
    cwd=work/"仿真结果 外部 cwd"
    cwd.mkdir()
    profile=work/"个人配置"
    env=dict(os.environ,ARMSTUDIO_COMPUTE_HOME=str(profile),PYTHONPATH=str(cwd),PYTHONHOME=str(cwd),
             QT_PLUGIN_PATH=str(cwd))
    def call(args,expected=0):
        proc=subprocess.run([str(v) for v in args],cwd=cwd,env=env,capture_output=True,timeout=180)
        assert proc.returncode==expected,(args,proc.returncode,proc.stderr.decode("utf8","replace"))
        return proc.stdout.decode("utf8")
    with readonly_install(install,template=install/"examples/V2_J1_J2/project.json"):
        assert "chart" in call([cmd,"--help"]) and "--output" in call([cmd,"chart","--help"])
        project=cwd/"立柱 场景"
        call([cmd,"copy",project.name])
        manifest=project/"project.json"
        data=json.loads(manifest.read_bytes())
        data["scene"].append(dict(name="细立柱",kind="obstacle",pos=[.3*cos(radians(10)),-.15+.3*sin(radians(10))+.244,.12],
                                  size=[.008,.008,.08],euler=[0,0,0],mass=.07,friction=.55,rgba=[.4,.4,.4,1]))
        manifest.write_text(json.dumps(data,ensure_ascii=False),"utf8")
        source=cwd/"轨迹 对照.json"
        html=cwd/"轨迹 对照.html"
        call([cmd,"space",project.name,"--compare-paths","--start-deg","-35","80","--end-deg","55","80",
              "--samples",samples,"--output",source.name])
        started=perf_counter()
        output=call([cmd,"chart",source.name,"--output",html.name]).strip()
        wall=perf_counter()-started
        assert Path(output)==html
        measured=verify_html(source,html)
        assert measured["routes"]["joint"]["samples"]==samples and measured["routes"]["cartesian"]["samples"]==samples
        assert measured["routes"]["joint"]["blocked"] and not measured["routes"]["cartesian"]["blocked"]
        original=digest(html)
        call([cmd,"chart",source.name,"--output",html.name],2)
        assert digest(html)==original
        # Invoke the same adapter in the bundled interpreter, with an import guard
        # and Windows' per-process peak working set, independent of the cmd.exe wrapper.
        from cspace_export_stream import peak_mib
        import inspect
        probe='''import ctypes, json, os, runpy, sys
from ctypes import byref, c_size_t, sizeof, Structure, wintypes
from pathlib import Path
def guard(evt, args):
    if evt=="import" and args[0].split(".")[0] in {"mujoco","numpy","PySide6","cv2","glfw","OpenGL"}:
        raise AssertionError("绘图导入了第三方库 "+args[0])
sys.addaudithook(guard)
''' + inspect.getsource(peak_mib) + '''
sys.argv=sys.argv[1:]
try:
    runpy.run_path(sys.argv[0],run_name="__main__")
except SystemExit as e:
    assert e.code==0
print(json.dumps({"peak_mib":round(peak_mib(),2),"isolated":sys.flags.isolated,"exe":sys.executable}))
'''
        guarded=cwd/"独立入口.html"
        details=json.loads(call([py,"-B","-X","utf8","-c",probe,install/"main.py","chart",source.name,
                                 "--output",guarded.name]).splitlines()[-1])
        assert Path(details["exe"])==py and details["isolated"] and digest(guarded)==original
        call([cmd,"space",project.name,"--samples","9","--output","几何.json"])
        small=smoke_charts(lambda *args:call([cmd,*args]),cwd,project.name,"几何.json")
        if preserve:
            with preserve.open("xb") as dst, html.open("rb") as src:
                shutil.copyfileobj(src,dst)
        return dict(base_zip=archive.name,base_sha256=base["sha256"],temporary_source_overlay=overlay,
                    isolated_python=True,python_sha256=digest(py),real_readonly_acl=True,external_unicode_cwd=True,
                    third_party_imports_in_chart=0,actual_batch_and_guarded_output_identical=True,
                    existing_output_unchanged=True,json_bytes=source.stat().st_size,chart=measured,small=small,
                    html_sha256=original,command_wall_s=round(wall,3),conversion_peak_mib=details["peak_mib"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("zip",type=Path,help="只计算便携 ZIP，与同名 .sha256 放在一起")
    p.add_argument("--source-preview",action="store_true",help="临时副本加入源码的绘图与大路线导出，用于发版前验收")
    p.add_argument("--samples",type=int,default=100000)
    p.add_argument("--report",type=Path)
    p.add_argument("--keep-html",type=Path,help="可选的新文件，保留测试成图供浏览器复验")
    opts=p.parse_args()
    with TemporaryDirectory(prefix="ArmStudio 离线双图 ") as td:
        result=check(opts.zip.resolve(),Path(td),opts.samples,opts.source_preview,opts.keep_html)
    encoded=json.dumps(result,ensure_ascii=False,indent=2)+"\n"
    if opts.report:
        opts.report.write_text(encoded,"utf8")
    print(encoded,end="")
