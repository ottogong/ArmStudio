"""从只读验收光盘建立一次性 Python 环境，在真正的 Linux 内核上执行项目的计算复验。"""
import base64
import gzip
from hashlib import file_digest
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory
import traceback
from zipfile import ZipFile


def inspect_backend(app=None):
    import mujoco as mj
    import numpy as np
    m = mj.MjModel.from_xml_string('<mujoco><worldbody><body><joint name="axis" range="-45 45"/>'
        '<geom type="sphere" size=".1"/></body></worldbody><actuator><position joint="axis" kp="5"/>'
        '</actuator></mujoco>')
    kind = m.jnt_type[0]
    hinge = mj.mjtJoint.mjJNT_HINGE
    result = dict(version=mj.mj_versionString(), numpy=np.__version__, enum_hinge=int(hinge),
                kind=int(kind), kind_dtype=str(m.jnt_type.dtype), value_eq_enum=bool(kind == hinge),
                pyint_eq_enum=bool(int(kind) == hinge), enum_eq_pyint=bool(hinge == int(kind)),
                value_in_tuple=kind in (hinge, mj.mjtJoint.mjJNT_SLIDE),
                range_rad=m.jnt_range.tolist(), limited=m.jnt_limited.tolist(),
                limited_bool=bool(m.jnt_limited[0]), limited_bytes=m.jnt_limited.tobytes().hex(),
                gear=m.actuator_gear.tolist())
    if app:
        v2 = mj.MjModel.from_xml_path(str(Path(app)/"examples/V2_J1_J2/robot/robot.xml"))
        result["template"] = {v2.joint(i).name:dict(kind=int(v2.jnt_type[i]), limited=bool(v2.jnt_limited[i]),
                               value_eq_enum=bool(v2.jnt_type[i] == hinge), range_rad=v2.jnt_range[i].tolist())
                              for i in range(v2.njnt)}
    return result


def incremental(app, exe, env):
    from math import cos, degrees, dist, radians, sin
    proj = app/"examples/V2_J1_J2"
    def run(*args, stdin=None):
        text = subprocess.check_output([exe, "-B", "-X", "utf8", *args], cwd=app,
                                       input=stdin, text=True, env=env, timeout=120)
        return [json.loads(line) for line in text.splitlines()]
    local, = run("main.py", proj, "--cspace", "--local", "--start-deg", "30", "95")
    a, b = map(radians, (30, 95))
    expected = {"J1":[(-.30*sin(a) - .25*sin(a+b)) * 1000*radians(1),
                        (.30*cos(a) + .25*cos(a+b)) * 1000*radians(1), 0.],
                "J2":[-.25*sin(a+b)*1000*radians(1), .25*cos(a+b)*1000*radians(1), 0.]}
    assert local["rank"] == 2 and local["names"] == ["J1","J2"] and local["plane_invertible"]
    error = max(dist(local["tangent_mm_per_deg"][n], v) for n,v in expected.items())
    assert error < 1e-8
    ops = [{"op":"observe"},{"op":"step","count":87,"target_rad":{"J1":.8,"J2":1.5}},
           {"op":"probe","differential":True},{"op":"observe"},{"op":"close"}]
    messages = "".join(json.dumps(dict(id=i,**op))+"\n" for i,op in enumerate(ops))
    replies = run("-m","studio.headless_stream",proj,stdin=messages)
    assert [(r["id"],r["ok"]) for r in replies] == [(i,True) for i in range(len(ops))]
    initial, moved, probe, unchanged, closed = [r["result"] for r in replies]
    assert initial["step_index"] == 0 and moved["step_index"] == 87 and moved == unchanged
    assert probe["time_s"] == moved["time_s"] and probe["q_rad"] == moved["q_rad"]
    assert probe["differential"]["rank"] == 2 and closed == {"closed":True}
    assert dist(probe["tip_world_m"], moved["tip_world_m"]) < 1e-10
    encoder, = run("tools/compute_console.py","encoder")
    section, = encoder["sections"]
    for n in ("J1", "J2"):
        axis = section["axes"][n]
        assert axis["valid"] > 0 and axis["peak"]["absolute_delta_deg"] >= axis["rms_deg"] > 0
    assert section["source"] == "software_loopback" and section["status_counts"]["stale"] > 0, section
    deps, = run("-c",'import json,mujoco,numpy,sys,sysconfig;print(json.dumps(dict('
                'python=sys.version,executable=sys.executable,platlib=sysconfig.get_path("platlib"),'
                'mujoco=mujoco.__file__,numpy=numpy.__file__)))')
    assert all(Path(deps[k]).is_relative_to(Path(deps["platlib"])) for k in ("mujoco","numpy"))
    return dict(local_deg=list(map(degrees,local["q_rad"])), tangent_mm_per_deg=local["tangent_mm_per_deg"],
                analytic_max_error_mm_per_deg=error, single_stream_operations=ops, after_step=moved,
                probe_at_step=probe, observe_after_probe_unchanged=True, close=closed,
                encoder=section, dependencies=deps)


def run(media):
    assert platform.system() == "Linux" and platform.machine() == "x86_64"
    assert sys.version_info[:2] == (3, 12)
    fields = json.loads((media/"manifest.json").read_bytes())
    for name,expected in fields["sha256"].items():
        with (media/name).open("rb") as f:
            assert file_digest(f,"sha256").hexdigest() == expected, name
    with TemporaryDirectory(prefix="armstudio-linux-") as folder:
        temp = Path(folder)
        app = temp/"app"
        with ZipFile(media/"source.zip") as z:
            z.extractall(app)
        # Ubuntu cloud images may omit ensurepip. These two locked wheels contain only
        # purelib/platlib-root members; both can be installed without pip or networking.
        envdir = temp/"python-env"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", envdir], check=True)
        exe = envdir/"bin/python"
        site = Path(subprocess.check_output([exe, "-c", "import sysconfig;print(sysconfig.get_path('platlib'))"],
                                            text=True).strip())
        assert site.is_relative_to(envdir)
        for name in ("numpy.whl", "core.whl"):
            with ZipFile(media/name) as z:
                assert not any(".data/" in p for p in z.namelist()), name
                z.extractall(site)
        report = temp/"test.json"
        env = dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", PYTHONUTF8="1")
        for key in ("DISPLAY","WAYLAND_DISPLAY","PYTHONPATH","PYTHONHOME"):
            env.pop(key, None)
        diagnostic = subprocess.check_output([exe, "-B", "-X", "utf8", __file__, "--abi", app], text=True, env=env)
        print("ARMSTUDIO_NATIVE_ABI="+diagnostic.strip(), flush=True)
        mode = fields.get("mode","baseline")
        checks = {}
        if mode in ("baseline", "both"):
            proc = subprocess.run([exe, "-B", "-X", "utf8", "checks/minimal_compute.py", "--report", report],
                                  cwd=app, env=env, capture_output=True, text=True, timeout=720)
            if proc.returncode:
                raise RuntimeError(proc.stdout[-3000:]+"\n"+proc.stderr[-5000:])
            checks["baseline"] = json.loads(report.read_bytes())
        if mode in ("incremental", "both"):
            checks["incremental"] = incremental(app, exe, env)
        if mode == "daily":
            artifacts = temp/"日常实验"
            proc = subprocess.run([exe,"-B","-X","utf8",media/"daily.py",app,artifacts],
                                  cwd=app, env=env, capture_output=True, text=True, timeout=1050)
            if proc.returncode:
                raise RuntimeError(proc.stdout[-1000:]+"\n"+proc.stderr[-5000:])
            checks["daily"] = json.loads(proc.stdout)
            # Transfer only the short, real guest-generated HTML through the emulated serial port.
            html = (artifacts/"双路线 31.html").read_bytes()
            assert len(html) < 256*1024
            print("ARMSTUDIO_GUEST_HTML="+base64.b64encode(gzip.compress(html,mtime=0)).decode("ascii"),flush=True)
        if mode in ("lifetime", "legacy-lifetime", "pipe-close"):
            import pwd
            account = pwd.getpwnam("nobody")
            artifacts = temp/"进程观察"
            artifacts.mkdir()
            os.chown(artifacts, account.pw_uid, account.pw_gid)
            temp.chmod(0o755)
            if mode == "pipe-close":
                before = temp/"before"
                with ZipFile(media/"before.zip") as previous:
                    previous.extractall(before)
                test = [media/"pipe.py", app, before, artifacts]
            else:
                test = [media/"lifetime.py", app, artifacts]
                if mode == "legacy-lifetime":
                    test.append("--legacy")
            run = subprocess.run([exe, "-B", "-X", "utf8", *test],
                                 cwd=app, env=dict(env,HOME=str(artifacts)), capture_output=True, text=True,
                                 user=account.pw_uid, group=account.pw_gid, extra_groups=(), timeout=800)
            if run.returncode:
                raise RuntimeError(run.stdout[-2000:]+"\n"+run.stderr[-5000:])
            checks["pipe_close" if mode == "pipe-close" else "lifetime"] = json.loads(run.stdout)
        if mode == "pad-io":
            legacy = temp/"二维协议"
            legacy.mkdir()
            (legacy/"gamepad_exchange.py").write_bytes((media/"legacy.py").read_bytes())
            # The invoking interpreter and both reader children disable site-packages.
            data = subprocess.check_output([exe,"-I","-S","-B","-X","utf8",media/"pad.py",
                                            "--modules",app/"studio",legacy], cwd=temp, env=env, text=True, timeout=150)
            checks["pad_io"] = json.loads(data)
        interfaces = sorted(p.name for p in Path("/sys/class/net").iterdir())
        assert interfaces == ["lo"], interfaces
        return dict(ok=True, commit=fields["commit"], kernel=platform.release(), machine=platform.machine(),
                    distribution=platform.freedesktop_os_release()["PRETTY_NAME"], libc=platform.libc_ver(),
                    net_interfaces=interfaces, display=env.get("DISPLAY"), wayland=env.get("WAYLAND_DISPLAY"),
                    mode=mode, result=checks)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--abi"]:
        print(json.dumps(inspect_backend(sys.argv[2] if len(sys.argv)>2 else None)))
        sys.exit(0)
    try:
        result = run(Path(sys.argv[1]))
    except Exception:
        result = dict(ok=False, error=traceback.format_exc(), kernel=platform.release())
    line = base64.b64encode(json.dumps(result, ensure_ascii=False, allow_nan=False).encode()).decode("ascii")
    print("ARMSTUDIO_GUEST_RESULT="+line, flush=True)
    sys.exit(0 if result["ok"] else 1)
