"""从独立无显示进程检查构型 CLI、工程脚本、原生接触、解析坐标与 CSV。"""
import argparse
import csv
from contextlib import contextmanager
from hashlib import sha256
import json
from math import cos, dist, isclose, radians, sin
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from studio.example_workspace import copy_template
from studio.scene import make_object


# 安装在正常 main.main() 调用之前。Windows spawn 会在子进程执行同一引导文件。
BOOT = '''from importlib.machinery import PathFinder
import json, os, sys
from pathlib import Path
sys.path.insert(0, os.environ["ARMCHECK_APP"])
sink = Path(os.environ["ARMCHECK_EVENTS"])/(str(os.getpid())+".jsonl")
def log(*items):
    with sink.open("a", encoding="utf8") as stream:
        stream.write(json.dumps(items)+"\\n")
def deny(name):
    log("forbidden",name)
    raise RuntimeError("graphics forbidden in acceptance process: "+name)
class Guard:
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] in ("PySide6","shiboken6","OpenGL","glfw"):
            deny(name)
        if name!="mujoco":
            return None
        spec=PathFinder.find_spec(name,path)
        original=spec.loader
        class Loader:
            def create_module(self, s):
                return original.create_module(s)
            def exec_module(self, module):
                log("mujoco",os.environ.get("MUJOCO_GL"),os.environ.get("ARMSTUDIO_NO_RENDER"))
                original.exec_module(module)
                for field in ("Renderer","GLContext","MjrContext","mjr_render"):
                    setattr(module,field,lambda *args,_field=field,**kw:deny(_field))
                renderer = sys.modules.get("mujoco.rendering.classic.renderer")
                if renderer:
                    renderer.Renderer = module.Renderer
        spec.loader=Loader()
        return spec
sys.meta_path.insert(0,Guard())
log("start",__name__,sys.version.split()[0],sys.flags.isolated)
if __name__=="__main__":
    from main import main
    raise SystemExit(main())
'''

START, END = (0.,80.), (60.,80.)


def xyz(a,b,length=.25):
    # V2 设计的 300/250 mm 两段，肩轴位于世界 (0,-150) mm，裸端面中心高 120 mm。
    return (.3*cos(a)+length*cos(a+b), -.15+.3*sin(a)+length*sin(a+b), .12)


def fixture(p):
    x,y,_ = xyz(radians(30), radians(80), length=.2)
    post=make_object("check_post","obstacle")
    post.update(pos=[x,y,.11],size=[.016,.016,.12])
    p.data["scene"].append(post)


class Commands:
    def __init__(self, folder, interpreter):
        self.temp = folder
        self.python = str(interpreter)
        self.bootstrap = folder/"无显示引导.py"
        self.bootstrap.write_text(BOOT,encoding="utf8")
        self.receipts = {}
        self.version = None
        self.isolated = False

    def call(self, name, *args, ok=True, guarded=True):
        env = dict(os.environ, DISPLAY="", QT_QPA_PLATFORM="forbidden", PYTHONIOENCODING="utf-8",
                   ARMSTUDIO_SETTINGS_DIR=str(self.temp/"设置"))
        for key in ("MUJOCO_GL","ARMSTUDIO_NO_RENDER","PYTHONPATH"):
            env.pop(key,None)
        events = self.temp/"无显示验证"/name
        events.mkdir(parents=True)
        env.update(ARMCHECK_APP=str(APP),ARMCHECK_EVENTS=str(events))
        cmd = [self.python,"-B","-X","utf8",str(self.bootstrap if guarded else APP/"main.py"),*map(str,args)]
        p = subprocess.run(cmd, cwd=self.temp, env=env, text=True, encoding="utf8", capture_output=True,
                           timeout=60, creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        assert (p.returncode==0)==ok,(name,p.returncode,p.stderr[-1600:],p.stdout[-450:])
        streams = [f.read_text("utf8").splitlines() for f in events.glob("*.jsonl")]
        seen = [json.loads(line) for stream in streams for line in stream]
        assert not any(r[0]=="forbidden" for r in seen), (name,seen)
        if guarded and ok:
            assert ["mujoco","disable","1"] in seen,(name,seen)
            start=next(r for r in seen if r[0]=="start")
            self.version,self.isolated=start[2],bool(start[3])
        self.receipts[name] = dict(exit=p.returncode, guarded_processes=len(streams))
        return p


def audit_line(project, report):
    import mujoco as mj
    from studio.control import Session
    assert report["format"]=="armstudio.cspace/v1" and report["names"]==["J1","J2"]
    assert report["units"] == {"joint":"rad","position":"m"}
    line = report["line"]
    samples = line["samples"]
    assert line["complete"] and not line["cancelled"] and line["completed"]==len(samples)==81
    maximum = 0.
    contact_ids = []
    with Session(project) as s:
        model = s.engine.model
        raw = mj.MjData(model)
        j1,j2 = (int(model.joint(n).qposadr[0]) for n in ("J1","J2"))
        for i,row in enumerate(samples):
            q=(radians(60*i/80),radians(80))
            assert dist(q,row["q"])<2e-14 and not row["follower_limit"]
            maximum = max(maximum,dist(row["xyz"],xyz(*q)))
            raw.qpos[j1],raw.qpos[j2] = q
            mj.mj_fwdPosition(model,raw)
            assert dist(row["xyz"],raw.site_xpos[s.engine._tip])<1e-12
            # 夹具为只有一根立柱和桌面的裸臂。直接读独立 MjData 的实际几何接触。
            pairs = {tuple(sorted((model.geom(c.geom1).name,model.geom(c.geom2).name)))
                     for c in raw.contact if c.dist<=0}
            assert {tuple(sorted(h["pair"])) for h in row["contacts"]}==pairs
            assert row["blocked"] == bool(pairs)
            if pairs:
                contact_ids.append(i)
                assert ("check_post","forearm_rail") in pairs
        grid=report["grid"]
        assert (grid["complete"],grid["cancelled"],grid["checked"],grid["total"]) == (True,False,713,713)
        grid_blocked=0
        assert len(grid["j1_axis"])==31 and len(grid["j2_axis"])==23
        for y,b in enumerate(grid["j2_axis"]):
            for x,a in enumerate(grid["j1_axis"]):
                raw.qpos[j1],raw.qpos[j2]=a,b
                mj.mj_fwdPosition(model,raw)
                occupied=any(c.dist<=0 for c in raw.contact)
                assert grid["values"][y][x] == int(occupied)
                grid_blocked += occupied
    assert maximum<1e-10 and 0 not in contact_ids and 40 in contact_ids and 80 not in contact_ids
    return dict(samples=len(samples),max_analytic_xyz_error_m=maximum,contact_sample_indices=contact_ids,
                grid_checked=713,grid_blocked=grid_blocked)


def check_csv(path,samples):
    with path.open(encoding="utf-8-sig",newline="") as stream:
        table=csv.DictReader(stream)
        assert table.fieldnames==["index","J1_rad","J2_rad","x_m","y_m","z_m","blocked","contact_pair","follower_limit"]
        actual=list(table)
    assert len(actual)==len(samples)
    for i,(row,sample) in enumerate(zip(actual,samples)):
        assert int(row["index"])==i and int(row["blocked"])==int(sample["blocked"])
        assert [float(row[k]) for k in ("J1_rad","J2_rad","x_m","y_m","z_m")]==[*sample["q"],*sample["xyz"]]
        assert bool(row["contact_pair"])==sample["blocked"] and row["follower_limit"]==""
        if sample["blocked"]:
            assert "check_post" in row["contact_pair"] and "forearm_rail" in row["contact_pair"]


@contextmanager
def locked_target(path):
    """在真正 Windows 文件句柄上允许读取备份、禁止替换第二个文件。"""
    import ctypes as ct
    from ctypes import wintypes as wt
    kernel=ct.WinDLL("kernel32",use_last_error=True)
    kernel.CreateFileW.restype=wt.HANDLE
    kernel.CreateFileW.argtypes=[wt.LPCWSTR,wt.DWORD,wt.DWORD,ct.c_void_p,wt.DWORD,wt.DWORD,wt.HANDLE]
    kernel.CloseHandle.argtypes=[wt.HANDLE]
    handle=kernel.CreateFileW(str(path),0x80000000,1,None,3,0x80,None)
    if handle==ct.c_void_p(-1).value:
        raise ct.WinError(ct.get_last_error())
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


def failed_outputs(runner, selection, folder):
    bad=folder/"普通文件"
    bad.write_text("占位",encoding="utf8")
    first=folder/"第一件.json"
    runner.call("invalid-parent",*selection,"--output",first,"--csv",bad/"第二件.csv",ok=False)
    assert not first.exists()
    first.write_bytes(b"original-json")
    runner.call("invalid-parent-overwrite",*selection,"--overwrite","--output",first,"--csv",bad/"第二件.csv",ok=False)
    assert first.read_bytes()==b"original-json"
    if os.name=="nt":
        second=folder/"锁定第二件.csv"
        second.write_bytes(b"original-csv")
        with locked_target(second):
            runner.call("locked-second-publish",*selection,"--overwrite","--output",first,"--csv",second,ok=False)
        assert (first.read_bytes(),second.read_bytes())==(b"original-json",b"original-csv")
    assert not list(folder.glob(".armstudio-export-*"))


def session_modes(project,folder):
    import mujoco as mj
    from studio.checkpoint import save,open_checkpoint
    from studio.control import Session
    stages=[]
    with patch.dict(os.environ):
        os.environ.pop("ARMSTUDIO_NO_RENDER",None)
        with (Session.load(project.root,render=False) as off, Session.load(project.root) as on,
              patch.object(mj,"Renderer",side_effect=RuntimeError("reached allowable renderer factory")) as probe):
            camera=next(iter(on.cameras()))
            def disabled(stage,session):
                assert session.engine.render_enabled is False
                for action in (lambda:session.capture(camera),lambda:session.capture_set([camera]),
                               lambda:session.start_recording(camera),
                               lambda:session.engine.render(120,80,45.,-30.,.6,[0.,0.,0.])):
                    try:
                        action()
                    except RuntimeError as exc:
                        assert "无渲染" in str(exc),str(exc)
                    else:
                        raise AssertionError(stage)
                assert not probe.called
                stages.append(stage)
            disabled("original",off)
            with off.fork() as child:
                disabled("fork",child)
            off.transmission(dict(payload_kg=.5))
            disabled("model-recompiled",off)
            checkpoint=folder/"本地禁用.armstate"
            off.trajectory([(.02,{"J1":.48})])
            save(off,checkpoint)
            off.wait(.01)
            with open_checkpoint(off,checkpoint) as restored:
                disabled("checkpoint",restored)
                assert abs(restored.clock-.02)<1e-12 and restored.transmission()["payload_kg"]==.5
            assert on.engine.render_enabled
            try:
                on.capture(camera)
            except RuntimeError as exc:
                assert "allowable renderer" in str(exc)
            assert probe.call_count==1
    return dict(disabled=stages,disabled_graphics_allocations=0,other_session_reached_renderer_factory=True,
                real_context_created=False)


PROGRAM = '''import json
from hashlib import sha256
from math import radians
from pathlib import Path
arm.pause()
before = arm.state()
row = arm.configuration_segment([0,radians(80)],[radians(60),radians(80)],81)
after = arm.state()
assert all(before[k]==after[k] for k in ("time","joints","tip","command_timestamp"))
arm.trajectory([(.12,{"J1":.5,"J2":1.6})])
out = arm.state()
assert abs(out["time"]-.12)<1e-10
errors=[]
name=next(iter(arm.cameras()))
for method in (lambda:arm.capture(name),lambda:arm.capture_set([name]),lambda:arm.start_recording(name)):
    try:
        method()
    except (RuntimeError,ValueError) as exc:
        assert "无渲染" in str(exc), str(exc)
        errors.append(str(exc))
    else:
        raise AssertionError("相机被意外启用")
assert not (Path(arm.project_dir())/"runs"/"recordings").exists()
digest=sha256(json.dumps(row,sort_keys=True,allow_nan=False).encode()).hexdigest()
print("RESULT="+json.dumps(dict(line_sha256=digest,xyz=out["tip"]["pos"],time=out["time"],errors=errors)))
'''


def run(folder,python):
    project=copy_template(APP/"examples/V2_J1_J2",folder/"无显示的个人工程",prepare=fixture)
    entry=project.root/"project.json"
    runner=Commands(folder,python)
    selection=(entry,"--cspace","--start-deg",*START,"--end-deg",*END,"--samples",81)
    csv_out=folder/"实测路径.csv"
    report=json.loads(runner.call("guarded-cli",*selection,"--grid",31,23,"--csv",csv_out).stdout)
    checked=audit_line(project,report)
    check_csv(csv_out,report["line"]["samples"])
    normal=json.loads(runner.call("normal-cli",*selection,guarded=False).stdout)
    assert normal["line"]==report["line"] and normal["grid"] is None
    default=json.loads(runner.call("default",entry,"--cspace").stdout)
    assert len(default["line"]["samples"])==81 and default["grid"] is None
    assert dist(default["start"],tuple(map(radians,(30.,95.))))<1e-10
    assert default["start"][1]==default["end"][1] and isclose(abs(default["end"][0]-default["start"][0]),radians(30))
    out=folder/"输出.json"
    out.write_text("保留旧输出",encoding="utf8")
    runner.call("existing-json",*selection,"--output",out,ok=False)
    assert out.read_text("utf8")=="保留旧输出"
    fresh=folder/"不可局部生成.json"
    runner.call("existing-csv",*selection,"--output",fresh,"--csv",csv_out,ok=False)
    assert not fresh.exists()
    check_csv(csv_out,report["line"]["samples"])
    r=runner.call("explicit-overwrite",*selection,"--output",out,"--overwrite")
    assert r.stdout.strip()=="" and json.loads(out.read_text("utf8"))==normal
    old=entry.read_bytes()
    runner.call("protected-project",*selection,"--output",entry,"--overwrite",ok=False)
    assert entry.read_bytes()==old
    runner.call("limit-error",entry,"--cspace","--end-deg",999,80,ok=False)
    runner.call("no-hinge",APP/"examples/xy_obstacle/project.json","--cspace",ok=False)
    failed_outputs(runner,selection,folder)
    sessions=session_modes(project,folder)
    script=project.root/"scripts"/"无渲染轨迹.py"
    script.write_text(PROGRAM,encoding="utf8")
    executed=None
    expected=sha256(json.dumps(report["line"],sort_keys=True,allow_nan=False).encode()).hexdigest()
    for name,flags in (("physics-cli",[]),("physics-record",["--record"])):
        p=runner.call(name,entry,"--script","scripts/"+script.name,"--no-render",*flags)
        parsed=json.loads(next(line[7:] for line in p.stdout.splitlines() if line.startswith("RESULT=")))
        assert parsed["line_sha256"]==expected and len(parsed["errors"])==3
        if executed is None:
            executed=parsed
        else:
            assert parsed==executed
    assert runner.receipts["physics-record"]["guarded_processes"]>=2
    return dict(guard=dict(forbidden_imports=["PySide6","shiboken6","OpenGL","glfw"],
                           forbidden_new=["mujoco.Renderer","GLContext","MjrContext","mjr_render"],
                           attempted=0,display="",record_checked_in_child=True),
                interpreter=dict(version=runner.version,isolated=runner.isolated),sessions=sessions,
                line=checked,physics=dict(sim_s=executed["time"],xyz_m=executed["xyz"],
                    camera_rejections=executed["errors"],empty_recording_created=False),
                csv_rows=len(report["line"]["samples"]),processes=runner.receipts)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python",type=Path,default=Path(sys.executable),help="启动受测普通 CLI 的解释器")
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    os.environ["MUJOCO_GL"]="disable"
    with TemporaryDirectory(prefix="arm-cspace-no-render-") as temp:
        results=run(Path(temp),args.python.resolve())
    body=json.dumps(results,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(body+"\n",encoding="utf8")
    print(body)


if __name__=="__main__":
    main()
