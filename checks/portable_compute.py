"""在实际只读中文安装目录用成品解释器检查独立计算包。"""
import argparse
from hashlib import file_digest
import json
from math import isclose
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

HERE=Path(__file__).resolve()
sys.path[:0]=[str(HERE.parent),str(HERE.parents[1]/"tools")]
from build_compute_portable import NAME, build, verify
from portable_cad import readonly_install
from linux_release_guest import bare_transmission
from compute_layout_contract import exercise as layout_contract


def tree(root):
    result={}
    for f in root.rglob("*"):
        if f.is_file():
            with f.open("rb") as s:
                result[f.relative_to(root).as_posix()]=file_digest(s,"sha256").hexdigest()
    return result


def check(archive,work):
    result=verify(archive)
    expected=archive.with_name(archive.name+".sha256").read_text("utf-8-sig").split()[0]
    assert result["sha256"]==expected.lower()
    install=work/"共享软件 只读"
    with ZipFile(archive) as z:
        z.extractall(install)
    root=install/NAME
    original=tree(root)
    cwd=work/"其他工作目录"
    cwd.mkdir()
    template=root/"examples/V2_J1_J2"
    py=root/"runtime/python.exe"
    old=work/"已有完整版个人资料"
    old.mkdir()
    (old/"旧脚本.py").write_text("# 保留原修改\n","utf8")
    old_tree=tree(old)
    poison=work/"外部搜索路径"
    poison.mkdir()
    (poison/"numpy.py").write_text("raise Exception('外部 Python 模块被导入')\n","utf8")
    profile=work/"计算个人设置"
    env=dict(os.environ,PYTHONHOME=str(poison),PYTHONPATH=str(poison),QT_PLUGIN_PATH=str(poison),
             ARMSTUDIO_COMPUTE_HOME=str(profile),ARMSTUDIO_SETTINGS_DIR=str(old),
             PATH=str(poison)+os.pathsep+os.environ["SystemRoot"]+"\\System32")
    def call(args, stdin="", ok=True):
        p=subprocess.run(list(map(str,args)),cwd=cwd,env=env,capture_output=True,encoding="utf8",
                         input=stdin,timeout=90,creationflags=subprocess.CREATE_NO_WINDOW)
        assert (p.returncode==0)==ok,(args,p.returncode,p.stdout[-600:],p.stderr[-1000:])
        return p
    def cli(*args,**opts):
        return call([root/"compute.cmd",*args],**opts)
    with readonly_install(root,template=template/"project.json"):
        report=json.loads(call([py,"-B","-X","utf8","-c",
            "import importlib.metadata as m, importlib.util as u, json, sys, mujoco, numpy;"
            "print(json.dumps(dict(packages={p.metadata['Name']:p.version for p in m.distributions()},"
            "path=sys.path,isolated=sys.flags.isolated,exe=sys.executable,"
            "missing={n:u.find_spec(n) is None for n in ('PySide6','cv2','glfw','OCP','serial','OpenGL')})))"]).stdout)
        assert report["isolated"] and Path(report["exe"])==py
        assert set(report["packages"])=={"numpy","mujoco-core"} and all(report["missing"].values())
        assert all(Path(p).resolve().is_relative_to(root) for p in report["path"])
        assert "compute.cmd" in cli().stdout
        assert cli("--tool","editor",ok=False).returncode==2
        assert "双轴返回" in cli("demo").stdout
        cli("copy","个人双轴")
        project=cwd/"个人双轴"
        cli("copy","个人双轴",ok=False)
        # The installed template stays readable, and computing from it creates a separate profile.
        borrowed=cli("run",template,"scripts/01_two_axes.py")
        assert "COMPUTE_PROJECT=" in borrowed.stderr and (profile/"example-projects/V2_J1_J2/project.json").is_file()
        daily=bare_transmission(template,project,lambda *args:cli(*args).stdout)
        def cli_code(*args,ok=0):
            result=cli(*args,ok=(ok==0))
            assert result.returncode==ok,(args,result.returncode,result.stderr)
            return result.stdout
        layout=layout_contract(template,cwd,cli_code)
        inp=project/"scripts/数值输入.py"
        inp.write_text('angle = float(input())\narm.set_target("J1", angle)\narm.wait(.2)\n'
                       'print("JOINT=", arm.joints()["J1"]["value"])\n',"utf8")
        recorded=cli("run","个人双轴","scripts/数值输入.py","--record",stdin="0.7\n")
        log=Path(next(s.removeprefix("RUN_RECORD=") for s in recorded.stdout.splitlines() if s.startswith("RUN_RECORD=")))
        assert log.parent==project/"runs"
        rows=[json.loads(s) for s in log.read_text("utf8").splitlines()]
        assert rows[0]["runtime"]["mujoco"]=="4.1.0" and rows[-1]["result"]=="脚本完成"
        cli("space","个人双轴","--start-deg","30","95","--end-deg","55","95","--samples","9","--output","几何.json")
        points=json.loads((cwd/"几何.json").read_bytes())["line"]["samples"]
        assert len(points)==9 and points[0]["xyz"]!=points[-1]["xyz"]
        chart=None
        if (root/"studio/cspace_plot.py").is_file():
            from compute_chart import smoke_charts
            assert (root/"studio/assets/cspace_plot.html").is_file() and "chart" in cli("--help").stdout
            chart=smoke_charts(cli,cwd,"个人双轴","几何.json")
        tape=None
        if (root/"studio/gamepad_trial.py").is_file():
            tape=json.loads(cli("tape","--project","个人双轴","--trace","手柄逐步.jsonl").stdout)
            frames=[json.loads(row) for row in (cwd/"手柄逐步.jsonl").read_bytes().splitlines()]
            assert frames[0]["event"]=="header" and frames[-1]["event"]=="end"
            assert tape["outcome"]=="end_of_tape" and tape["phase_steps"]["active"]>0
            assert sum(row["event"]=="sample" for row in frames)==tape["steps"]+1
            if (root/"studio/cspace_trial_plot.py").is_file():
                cli("chart","手柄逐步.jsonl","--output","手柄双图.html")
                html=(cwd/"手柄双图.html").read_text("utf8")
                assert '"mode":"gamepad-trial"' in html and '"samples":[' in html
                for n in ("双轴离线对照.html","手柄试走反馈双图.html"):
                    assert (root/"assets/tutorials"/n).is_file()
        enc=None
        if (root/"studio/encoder_report.py").is_file():
            enc=json.loads(cli("encoder","--at","1",".64","--csv","编码器.csv").stdout)
            assert enc["sections"][0]["source"]=="software_loopback" and enc["selected"]["status"]=="stale"
            assert enc["selected"]["axes"]["J2"]["delta_deg"] is None
        local=None
        if (root/"studio/cspace_differential.py").is_file():
            local=json.loads(cli("space","个人双轴","--local","--start-deg","30","95","--csv","切向.csv").stdout)
            assert local["format"]=="armstudio.cspace-differential/v1" and local["rank"]==2
            assert isclose(local["tangent_mm_per_deg"]["J1"][0],-6.1922189398,abs_tol=1e-8)
            assert len((cwd/"切向.csv").read_text("utf-8-sig").splitlines())==3
        summary=json.loads(cli("waypoints","个人双轴","motions/demo.waypoints.json","--output","试走.jsonl").stdout)
        assert summary["complete"] and summary["samples"]>600
        requests='{"op":"describe"}\n{"op":"step","count":100,"target_rad":{"J1":0.7}}\n{"op":"close"}\n'
        replies=[json.loads(s)["result"] for s in cli("stdio","个人双轴",stdin=requests).stdout.splitlines()]
        assert replies[0]["axes"]==["J1","J2"] and isclose(replies[1]["time_s"],.2) and replies[2]["closed"]
        schema=root/"studio/contracts/steps-v1-request.schema.json"
        if schema.is_file() and any(case["properties"]["op"].get("const")=="probe" for case in json.loads(schema.read_bytes())["oneOf"]):
            ack=[json.loads(s) for s in cli("stdio","个人双轴",stdin='{"op":"step","count":8}\n{"op":"probe","differential":true}\n{"op":"observe"}\n{"op":"close"}\n').stdout.splitlines()]
            assert ack[1]["result"]["differential"]["rank"]==2 and ack[0]["result"]==ack[2]["result"]
        assert isclose(float(next(s.split("=")[-1] for s in recorded.stdout.splitlines() if "JOINT=" in s)),
                       replies[1]["q_rad"]["J1"],abs_tol=1e-12)
        outside=json.loads(call([py,"-B","-X","utf8",root/"tools/headless_example.py",project,"--steps","20"]).stdout)
        assert outside["executed_steps"]==20 and isclose(outside["feedback"]["time_s"],.04)
        for name,code,phrase in (("相机",'arm.capture("overhead")',"无渲染"),
                                 ("图像",'arm.show_image("实验图",None)',"只计算便携版")):
            script=project/"scripts"/(name+".py")
            script.write_text(code+"\n","utf8")
            for extra in ((),("--record",)):
                p=cli("run",project,script.relative_to(project),*extra,ok=False)
                assert phrase in p.stdout+p.stderr,(name,p.stdout,p.stderr)
    assert tree(root)==original and tree(old)==old_tree
    libs=list(report["packages"].items())
    return dict(**result,packages=dict(libs),loaded_from_bundle_only=True,read_only_acl=True,
                install_hashes_unchanged=len(original),desktop_profile_untouched=True,template_separate=True,
                qt_gui_request_refused=True,space_samples=len(points),waypoint_samples=summary["samples"],local_mapping=local,
                encoder_sample_rows=enc["exported_observations"] if enc else None,
                gamepad_replay_steps=tape["steps"] if tape else None, offline_chart=chart,
                script_stdin_and_stdio_j1_rad=replies[1]["q_rad"]["J1"],external_python_time_s=outside["feedback"]["time_s"],
                camera_and_image_errors_checked=["run","run --record"],bare_transmission=daily,layout_geometry=layout)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip",type=Path)
    parser.add_argument("--report",type=Path)
    parser.add_argument("--rebuild-from",type=Path,help="从原正式完整版离线重建并逐字节核对 ZIP 的 SHA-256")
    args=parser.parse_args()
    with TemporaryDirectory(prefix="ArmStudio 计算验收 ") as td:
        result=check(args.zip.resolve(),Path(td))
        if args.rebuild_from:
            rebuilt=build(args.rebuild_from,Path(td)/"独立重建.zip",result["input"]["sha256"])
            assert rebuilt["sha256"]==result["sha256"], "重建的 ZIP 与送验文件字节不同"
            result["independent_rebuild_sha256"]=rebuilt["sha256"]
    text=json.dumps(result,ensure_ascii=False,indent=2)+"\n"
    if args.report:
        args.report.write_text(text,"utf8")
    print(text,end="")
