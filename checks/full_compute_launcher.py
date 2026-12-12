"""从另一个工作目录操作完整 Windows 安装的无渲染入口，保留真实输入输出。"""
import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


def exercise(root):
    cmd=root/"compute.cmd"
    assert cmd.is_file(),cmd
    with TemporaryDirectory(prefix="完整工作台 无渲染 ") as name:
        tmp=Path(name)
        cwd=tmp/"另一个 & 工作目录"
        cwd.mkdir()
        poison=tmp/"故意无效的环境"
        poison.mkdir()
        (poison/"numpy.py").write_text("raise RuntimeError('unexpected search path')","utf8")
        env=dict(os.environ,PYTHONHOME=str(poison),PYTHONPATH=str(poison),QT_QPA_PLATFORM="invalid",
                 MUJOCO_GL="invalid",ARMSTUDIO_SETTINGS_DIR=str(tmp/"个人资料"),
                 ARMSTUDIO_COMPUTE_HOME=str(tmp/"计算资料"),QT_PLUGIN_PATH=str(poison))
        def call(*args,stdin="",code=0):
            p=subprocess.run([os.fspath(cmd),*args],cwd=cwd,env=env,input=stdin,
                             capture_output=True,encoding="utf8",timeout=90,
                             creationflags=subprocess.CREATE_NO_WINDOW)
            assert p.returncode==code,(args,p.returncode,p.stderr[-1800:])
            return p.stdout
        assert "stdio" in call("--help")
        project="新副本 & 双轴"
        call("copy",project)
        assert (cwd/project/"project.json").is_file()
        out="对照 & 空间.json"
        call("space",project,"--start-deg","30","95","--end-deg","55","95",
             "--samples","51","--output",out)
        path=cwd/out
        before=sha256(path.read_bytes()).hexdigest()
        call("space",project,"--samples","5","--output",out,code=2)
        assert sha256(path.read_bytes()).hexdigest()==before
        samples=json.loads(path.read_bytes())["line"]["samples"]
        assert len(samples)==51 and all(s["q"][1]==samples[0]["q"][1] for s in samples)
        arc=sum(math.dist(a["xyz"],b["xyz"]) for a,b in zip(samples,samples[1:]))*1000
        chord=math.dist(samples[0]["xyz"],samples[-1]["xyz"])*1000
        assert arc>chord>1,(arc,chord)
        ops=[{"id":1,"op":"describe"},{"id":2,"op":"step","count":25},{"id":3,"op":"close"}]
        packets=[json.loads(s) for s in call("stdio",project,
                 stdin="".join(json.dumps(op)+"\n" for op in ops)).splitlines()]
        assert [p["id"] for p in packets]==[1,2,3] and all(p["ok"] for p in packets),packets
        state=packets[1]["result"]
        assert state["step_index"]==25 and math.isclose(state["time_s"],.05),state
        return dict(launcher=str(cmd),software_only=True,chart_samples=len(samples),
                    world_arc_mm=arc,world_chord_mm=chord,j2_fixed=True,
                    stdio_steps=25,time_s=state["time_s"],existing_output_preserved=True,
                    cwd_relative_inputs_and_outputs=True,physical_controller=False)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portable",type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    data=exercise(args.portable.resolve())
    report=json.dumps(data,ensure_ascii=False,indent=2)+"\n"
    if args.report:args.report.write_text(report,"utf8")
    print(report)
