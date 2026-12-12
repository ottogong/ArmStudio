"""在实际 Linux 客机里以普通用户从只读目录运行原样解压的分发 ZIP。"""
import base64
from hashlib import file_digest, sha256
import json
from math import degrees, isclose, radians
import os
from pathlib import Path
import platform
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import traceback
from zipfile import ZipFile


def digest(p):
    with p.open("rb") as f: return file_digest(f,"sha256").hexdigest()


def bare_transmission(template, copy, invoke):
    """两种发行包都从原装脚本列表选第二项，用各自的只计算入口产生日志。"""
    expected = "scripts/02_transmission.py"
    manifest = template/"project.json"
    identity = digest(manifest)
    project = json.loads(manifest.read_bytes())
    scripts = project["scripts"]
    assert identity == digest(copy/"project.json")
    assert len(scripts) >= 2 and scripts[1] == expected, scripts
    source = template/scripts[1]
    src_digest = digest(source)
    assert digest(copy/scripts[1]) == src_digest
    info = dict(script=scripts[1], script_sha256=src_digest, project_sha256=identity)
    # The historical 0/200/200 g example is identifiable without a version guess.
    old = "487347a283fb0151f09920632019da25f7a941e9e6719467e84e423ff1be9c9a"
    if sha256(source.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == old:
        return dict(**info, status="skipped_legacy", reason="已核实为旧版 0/200/200 g 脚本")
    assert project["transmission"]["enabled"] and project["transmission"]["payload_kg"] == 0
    existing = set((copy/"runs").glob("*.jsonl"))
    output = invoke("run", copy, scripts[1], "--record")
    record, = set((copy/"runs").glob("*.jsonl")) - existing
    assert f"RUN_RECORD={record}" in output
    rows = [json.loads(line) for line in record.read_bytes().splitlines()]
    assert rows[0]["entry_script"] == scripts[1] and rows[0]["script_clock"] == "command"
    assert rows[-1]["result"] == "脚本完成"

    configs = [r["transmission"] for r in rows if r["event"] == "reset"]
    assert len(configs) == 4
    base, slow, weak, restored = configs
    assert all(c["payload_kg"] == 0 and c["enabled"] for c in configs)
    assert base == restored and base["J1"]["torque_nm"] == 1.1
    assert isclose(base["J1"]["speed_rad_s"], radians(80))
    for actual, key, value in ((slow, "speed_rad_s", radians(18)), (weak, "torque_nm", .45)):
        assert actual == {**base, "J1": {**base["J1"], key: value}}
    arch = record.parent/rows[0]["motion"]["archive"]
    assert digest(arch) == rows[0]["motion"]["sha256"]
    with ZipFile(arch) as z:
        archived = json.loads(z.read("source/project.json"))
        assert archived["transmission"]["payload_kg"] == 0
        assert b"__studio_tip_load" not in z.read("generated/scene.xml")

    sampled = 0
    groups = []
    for row in rows:
        if row["event"] == "reset":
            groups.append([])
        elif row["event"] == "sample":
            sampled += 1
            if groups:
                groups[-1].append(row)
            joint = row["joints"]["J1"]
            config = configs[len(groups)-1] if groups else base
            assert joint["drive"]["actuator_limits"] == [-config["J1"]["torque_nm"], config["J1"]["torque_nm"]]
            assert abs(joint["drive"]["rate_velocity"]) <= config["J1"]["speed_rad_s"] + 1e-10
    assert groups[3] and all(s["t"] == 0 for s in groups[3])
    def trajectory(group):
        return [(r["t"], [r["joints"][a]["target"] for a in ("J1", "J2")]) for r in group]
    target_path = trajectory(groups[0])
    assert len(target_path) >= 32 and target_path == trajectory(groups[1]) == trajectory(groups[2])
    assert isclose(target_path[-1][0], 1.6)
    for t, (j1, j2) in target_path:
        assert isclose(degrees(j1), 55 if 0 < t <= 1 else 30) and isclose(degrees(j2), 95)
    angles = [degrees(next(r["joints"]["J1"]["value"] for r in g if isclose(r["t"], .20))) for g in groups[:3]]
    # Distinct output-axis feedback at a shared instant, with the physical effort saturating only where expected.
    limits = [g[-1]["joints"]["J1"]["drive"]["limit_seconds"] for g in groups[:3]]
    assert angles[0] > angles[1] + .3 and angles[1] > angles[2] + .3, angles
    assert 0 == limits[1] < limits[0] < limits[2], limits
    assert digest(manifest) == identity == digest(copy/"project.json")
    assert digest(source) == src_digest == digest(copy/scripts[1])
    return dict(**info, status="passed", zero_payload_samples=sampled,
                same_target_samples_per_trial=len(target_path), J1_at_200ms_deg=angles,
                J1_output_speed_deg_s=[degrees(c["J1"]["speed_rad_s"]) for c in configs[:3]],
                J1_torque_limit_nm=[c["J1"]["torque_nm"] for c in configs[:3]],
                J1_at_torque_limit_s=limits, restored=True, model_archive_sha256=digest(arch))


def exercise(app,work,stamp):
    assert os.getuid()!=0 and not os.access(app,os.W_OK)
    interfaces=sorted(x.name for x in Path("/sys/class/net").iterdir())
    assert interfaces==["lo"] and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY")
    commands=[]
    def run(*args,data=None,ok=0):
        idx=len(commands)+1
        start=monotonic()
        print(f"ARMSTUDIO_CHECK_START {idx} {args[0]}",file=sys.stderr,flush=True)
        p=subprocess.run(["sh",app/"compute.sh",*map(str,args)],cwd=work,input=data,text=True,
                         capture_output=True,timeout=300)
        elapsed=round(monotonic()-start,3)
        commands.append(dict(index=idx,command=str(args[0]),seconds=elapsed,exit=p.returncode,expected=ok))
        print(f"ARMSTUDIO_CHECK_END {idx} {args[0]} exit={p.returncode} wall_s={elapsed}",file=sys.stderr,flush=True)
        if p.returncode!=ok:
            raise RuntimeError(f"{args[:4]} return {p.returncode} (expected {ok})\n{p.stdout[-1500:]}\n{p.stderr[-4000:]}")
        return p.stdout
    before=json.loads(run("verify"))
    assert before["ok"] and before["commit"]==stamp["commit"]
    assert "sh compute.sh" in run("--help")
    deps=json.loads(run("python","-c","import sys,os,json,numpy,mujoco,importlib.util as u;"
        "print(json.dumps([numpy.__file__,mujoco.__file__,[k for k in ('PySide6','cv2','OpenGL','glfw') if u.find_spec(k)],"
        "sys.prefix,os.getcwd(),os.environ['MUJOCO_GL']]))"))
    assert all(Path(p).is_relative_to(app/"vendor") for p in deps[:2])
    assert deps[2]==[] and deps[4]==str(work) and deps[5]=="disable",deps
    # Template copy and explicit personal project writing; no package-directory changes.
    copy=work/"个人 V2"
    run("copy",copy)
    project=json.loads((copy/"project.json").read_text("utf8"))
    save_as=work/"用另存得到的个人工程"
    run("python","-c","from pathlib import Path;from studio.project import Project;import sys;"
        "p=Project.open(Path(sys.argv[1]));c=p.save_as(Path(sys.argv[2]));c.save();"
        "f=c.root/c.data['scripts'][0];f.write_bytes(f.read_bytes())",app/"examples/V2_J1_J2",save_as)
    assert (save_as/"project.json").is_file()
    script=project["scripts"][0]
    raw=run("run",copy,script,"--record")
    assert any((copy/"runs").glob("*.jsonl")) and raw.strip()
    daily=bare_transmission(app/"examples/V2_J1_J2",copy,run)
    geometry=Path(__file__).with_name("compute_layout_contract.py")
    assert digest(geometry)==stamp["layout_check_sha256"]
    layout=runpy.run_path(str(geometry))["exercise"](app/"examples/V2_J1_J2",work,run)
    demo=run("demo")
    assert demo.strip()
    trace=work/"手柄逐步读数.jsonl"
    tape=json.loads(run("tape","--trace",trace))
    assert tape["steps"]==633 and tape["phase_steps"]["active"]==398
    out=work/"圆弧 与 直线.json"
    run("space",copy,"--start-deg",-35,80,"--end-deg",55,80,"--samples",81,"--compare-paths","--output",out)
    routes=json.loads(out.read_bytes())
    assert all(len(routes[k]["samples"])==81 for k in ("joint","cartesian"))
    html=work/"可以带走的双图.html"
    run("chart",out,"--output",html)
    assert "armstudio.offline-path-plot/v1" in html.read_text("utf8")
    h=digest(html)
    run("chart",out,"--output",html,ok=2)
    assert h==digest(html)
    checkpoint=work/"100步续接.armstate"
    ops=[{"id":"开始","op":"describe"},{"id":2,"op":"step","count":100,"target_rad":{"J1":.7,"J2":1.5}},
         {"id":3,"op":"probe","differential":True},{"id":4,"op":"observe"},{"id":5,"op":"close"}]
    wire=lambda packets:"".join(json.dumps(o,ensure_ascii=False)+"\n" for o in packets)
    replies=list(map(json.loads,run("stdio",copy,"--checkpoint-out",checkpoint,data=wire(ops)).splitlines()))
    assert all(r["ok"] and r["id"]==o["id"] for r,o in zip(replies,ops)) and len(replies)==5
    t=replies[1]["result"]
    assert t["step_index"]==100 and abs(t["time_s"]-.2)<1e-10 and replies[3]["result"]==t
    assert replies[2]["result"]["differential"]["rank"]==2 and checkpoint.is_file()
    obs,closed=map(json.loads,run("stdio",copy,"--from-checkpoint",checkpoint,
                                  data=wire([{"op":"observe"},{"op":"close"}])).splitlines())
    assert obs["result"]["q_rad"]==t["q_rad"] and obs["result"]["step_index"]==0
    trial_chart=None
    if (app/"studio/cspace_trial_plot.py").is_file():
        file=work/"手柄逐步反馈.html"
        run("chart",trace,"--output",file)
        assert '"mode":"gamepad-trial"' in file.read_text("utf8")
        trial_chart=dict(steps=tape["steps"],bytes=file.stat().st_size)
    sdk=None
    if (app/"studio/step_client.py").is_file():
        from shutil import copyfile
        lib=work/"外部程序"
        lib.mkdir()
        copyfile(app/"studio/step_client.py",lib/"step_client.py")
        code="""import sys,json,importlib.util as u
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from step_client import StepClient
assert not any(u.find_spec(s) for s in ('numpy','mujoco','PySide6'))
with StepClient(Path(sys.argv[3]),runtime=Path(sys.argv[2]),timeout=90) as client:
    info=client.describe()
    state=client.step(5)
    point=client.probe(differential=True)
    many=None
    if "probe_many" in info.get("operations",[]):
        qs=[{"J1":.4,"J2":1.4},{"J1":.6,"J2":1.5},{"J1":.4,"J2":1.4}]
        many=client.probe_many(qs)
        assert many["samples"]==[client.probe(q) for q in qs] and many["step_index"]==5
    assert state==client.observe() and state['step_index']==5
    assert info['render'] is False and point['differential']['rank']==2
    print(json.dumps(dict(step=state['step_index'],rank=point['differential']['rank'],client_has_no_physics=True,
                          batch_points=len(many['samples']) if many else None)))
"""
        clean=dict(os.environ)
        clean.pop("PYTHONPATH",None)
        p=subprocess.run([sys.executable,"-I","-S","-B","-X","utf8","-c",code,lib,app,copy],
                         cwd=work,env=clean,capture_output=True,text=True,timeout=200)
        assert p.returncode==0,p.stderr[-4000:]
        sdk=json.loads(p.stdout)
    enc=json.loads(run("encoder"))["sections"][0]
    assert enc["source"]=="software_loopback" and enc["axes"]["J1"]["valid"]==21
    after=json.loads(run("verify"))
    assert before==after
    return dict(commit=before["commit"],checked_files=before["checked_files"],kernel=platform.release(),
                distribution=platform.freedesktop_os_release()["PRETTY_NAME"],glibc=platform.libc_ver(),
                python=platform.python_version(),user_id=os.getuid(),installed_read_only=True,
                network_interfaces=interfaces,extra_gui_modules=deps[2],vendor_roots=[str(Path(p).relative_to(app)) for p in deps[:2]],
                workdir_preserved=True,copy_and_save_as_editable=True,script=script,recorded=True,tape_steps=tape["steps"],active_steps=tape["phase_steps"]["active"],
                compared_per_route=81,chart_bytes=html.stat().st_size,chart_sha256=h,existing_output_preserved=True,
                bare_transmission=daily,layout_geometry=layout,committed_checkpoint=True,feedback_after_reload=t["q_rad"],encoder_valid=enc["axes"]["J1"]["valid"],
                install_verified_after=True,external_standard_library_client=sdk,gamepad_feedback_chart=trial_chart,
                command_runs=commands,hardware=False)


def run(media):
    import pwd
    stamp=json.loads((media/"manifest.json").read_text())
    p=media/"release.zip"
    assert digest(p)==stamp["sha256"]
    with TemporaryDirectory(prefix="armstudio-release-") as d:
        root=Path(d)
        root.chmod(0o755)
        with ZipFile(p) as z:
            assert all(i.filename.startswith("ArmStudioComputeLinux/") and ".." not in Path(i.filename).parts
                       for i in z.infolist())
            z.extractall(root)
        app=root/"ArmStudioComputeLinux"
        for entry in sorted(app.rglob("*"),key=lambda p:len(p.parts),reverse=True):
            entry.chmod(0o555 if entry.is_dir() else 0o444)
        app.chmod(0o555)
        uid=pwd.getpwnam("nobody")
        w=root/"使用者"
        w.mkdir()
        os.chown(w,uid.pw_uid,uid.pw_gid)
        env=dict(os.environ,HOME=str(w),PATH="/usr/bin:/bin",LC_ALL="C.UTF-8",PYTHONUTF8="1",
                 ARMSTUDIO_COMPUTE_HOME=str(w/"个人副本"))
        for key in ("DISPLAY","WAYLAND_DISPLAY","PYTHONHOME","PYTHONPATH","ARMSTUDIO_SETTINGS_DIR"):
            env.pop(key,None)
        proc=subprocess.run([sys.executable,"-B","-I","-S","-X","utf8",__file__,"worker",app,w,media],
                            cwd=w,env=env,stdout=subprocess.PIPE,text=True,
                            user=uid.pw_uid,group=uid.pw_gid,extra_groups=[],timeout=2100)
        if proc.returncode:
            raise RuntimeError(f"普通用户验收进程退出 {proc.returncode}，详见串口中的上一个步骤\n"+proc.stdout[-1400:])
        return json.loads(proc.stdout)


if __name__=="__main__":
    if sys.argv[1:2]==["worker"]:
        app,w,media=map(Path,sys.argv[2:])
        print(json.dumps(exercise(app,w,json.loads((media/"manifest.json").read_bytes()))))
    else:
        try:
            r=run(Path(sys.argv[1]))
            result=dict(ok=True,commit=r["commit"],kernel=r["kernel"],result=r)
        except Exception:
            result=dict(ok=False,kernel=platform.release(),error=traceback.format_exc())
        print("ARMSTUDIO_GUEST_RESULT="+base64.b64encode(json.dumps(result).encode()).decode(),flush=True)
        sys.exit(0 if result["ok"] else 1)
