"""用真实管道驱动只计算进程，对照直接调用；含坏请求恢复、EOF、独立实例及中文路径。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch


ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
GUARD="""import importlib.abc,runpy,sys
class Guard(importlib.abc.MetaPathFinder):
 def find_spec(self,name,path=None,target=None):
  if name.split('.')[0] in ('PySide6','OpenGL','glfw','tkinter','cv2'):
   raise AssertionError('图形模块被载入：'+name)
sys.meta_path.insert(0,Guard())
sys.path.insert(0,sys.argv.pop(1))
runpy.run_module('studio.headless_stream',run_name='__main__')
"""


def hashes(folder):
    return {str(p.relative_to(folder)):sha256(p.read_bytes()).hexdigest() for p in folder.rglob('*') if p.is_file()}


def run(root,folder):
    from studio.headless import open_project,advance_steps,snapshot,freeze
    from studio.headless_stream import MAX_LINE,MAX_STEPS,StepServer
    os.environ["MUJOCO_GL"]="disable"
    data=folder/"外部工程 字符 & 符号"
    shutil.copytree(root/"examples/V2_J1_J2",data)
    before=hashes(data)
    with open_project(data) as arm:
        clock=perf_counter()
        frozen=freeze(arm)
        frozen_seconds=perf_counter()-clock
        with patch("studio.configuration_space.FrozenScene",side_effect=AssertionError("逐步控制不需要复制碰撞场景")):
            clock=perf_counter()
            service=StepServer(arm)
            describe_seconds=perf_counter()-clock
            assert service.names==frozen.names and tuple(service.limits.values())==frozen.limits
    cwd=folder/"与工程无关的目录"
    cwd.mkdir()
    exe=root/"runtime/python.exe"
    portable=exe.exists()
    if not portable:
        exe=Path(sys.executable)
        if exe.name.lower()=="pythonw.exe":
            exe=exe.with_name("python.exe")
    env=dict(os.environ,DISPLAY="",QT_QPA_PLATFORM="disabled",PYTHONUTF8="1",ARMSTUDIO_SETTINGS_DIR=str(folder/"配置"))
    env.pop("PYTHONPATH",None)
    def command(project,guard=True):
        return [str(exe),"-B","-X","utf8",*(["-c",GUARD,str(root)] if guard else ["-m","studio.headless_stream"]),str(project)]
    def rpc(p,obj):
        b=obj if isinstance(obj,bytes) else json.dumps(obj,ensure_ascii=False).encode("utf8")+b"\n"
        p.stdin.write(b)
        p.stdin.flush()
        reply=p.stdout.readline()
        assert reply,"进程没回包"
        return json.loads(reply)
    def one(seed):
        p=subprocess.Popen(command(data),cwd=cwd,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        try:
            describe=rpc(p,dict(id="双轴",op="describe"))
            assert describe["id"]=="双轴" and describe["result"]["axes"]==["J1","J2"]
            initial=rpc(p,dict(op="observe"))["result"]
            assert initial["step_index"]==0
            with open_project(data) as local:
                for i in range(80):
                    values=dict(J1=.51+((i+seed)%6)*.02,J2=1.45+((i+seed)%8)*.015)
                    steps=(7*i+seed)%35
                    row=rpc(p,dict(id=i,op="step",count=steps,target_rad=values))
                    for key,v in values.items():
                        local.set_target(key,v)
                    advance_steps(local,steps)
                    direct=snapshot(local)
                    report=row["result"]
                    assert row["id"]==i and row["ok"]
                    assert report["q_rad"]==direct["joints_rad"] and report["tip_world_m"]==direct["tip_world_m"]
                    assert report["time_s"]==direct["time_s"] and report["target_rad"]==values
                    assert report["contacts"]==local.contacts()
                final=rpc(p,dict(op="observe"))["result"]
                invalid=[
                    dict(op="step",target_rad={"J1":.5,"J2":99},count=3),
                    dict(op="step",target_rad={"J1":True},count=2),
                    dict(op="step",target_rad={"J1":10**500},count=2),
                    dict(op="step",target_rad={"J9":.4},count=2),
                    dict(op="step",count=MAX_STEPS+1),dict(op="step",count=True),
                    dict(op="step",count=-1),dict(op="reset",reset=True),[],dict(op=[]),
                    b'{"op":"reset","op":"step"}\n',b'{"op":"step","count":NaN}\n',
                    b'\xff\n',b'['*1200+b']'*1200+b'\n',b'x'*(MAX_LINE*3)+b'\n']
                for req in invalid:
                    err=rpc(p,req)
                    assert not err["ok"] and err["error"]["code"]=="invalid_request",err
                assert rpc(p,dict(op="observe"))["result"]==final
                assert rpc(p,dict(op="reset"))["result"]==initial
            if seed==1:
                assert rpc(p,dict(op="close"))["result"]=={"closed":True}
            p.stdin.close()
            assert p.wait(10)==0,p.stderr.read()
            assert not p.stdout.read()
            return dict(steps=final["step_index"],time_s=final["time_s"],rejected=len(invalid),batches=80)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(5)
            for stream in (p.stdin,p.stdout,p.stderr):
                stream.close()
    with ThreadPoolExecutor(2) as pool:
        sessions=list(pool.map(one,[1,4]))
    bench=root/"examples/bench"
    contact_run=subprocess.run(command(bench),cwd=cwd,env=env,input=b'{"op":"step","count":1}\n',
                               capture_output=True,timeout=35)
    assert contact_run.returncode==0,contact_run.stderr
    contact=json.loads(contact_run.stdout)["result"]
    with open_project(bench) as arm:
        advance_steps(arm,1)
        assert len(contact["contacts"])>0 and contact["contacts"]==arm.contacts()
    assert not list(cwd.iterdir()) and before==hashes(data)
    # Also run the installed module by name with no injected sys.path.
    ps=(Path(os.environ.get("SystemRoot","C:/Windows"))/"System32/WindowsPowerShell/v1.0/powershell.exe")
    native=False
    closed_loop=None
    if portable:
        input_bytes=b'{"op":"step","count":12}\n{"op":"close"}\n'
        basic=subprocess.run(command(data,False),cwd=cwd,env=env,input=input_bytes,capture_output=True,timeout=40)
        assert basic.returncode==0 and json.loads(basic.stdout.splitlines()[0])["result"]["step_index"]==12,basic.stderr
        if ps.is_file():
            shell_env=dict(env,ARMSTUDIO_TEST_PY=str(exe),ARMSTUDIO_TEST_PROJECT=str(data))
            run=subprocess.run([str(ps),"-NoProfile","-NonInteractive","-Command",
                """@('{"op":"step","count":12}','{"op":"close"}') | & $env:ARMSTUDIO_TEST_PY -B -m studio.headless_stream $env:ARMSTUDIO_TEST_PROJECT; exit $LASTEXITCODE"""],
                cwd=cwd,env=shell_env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=40)
            assert run.returncode==0 and list(map(json.loads,run.stdout.splitlines()))==list(map(json.loads,basic.stdout.splitlines())),run.stderr
            client=subprocess.run([str(ps),"-NoProfile","-NonInteractive","-File",str(ROOT/"tools/headless_client.ps1"),
                                   "-Python",str(exe),"-Project",str(data)],cwd=cwd,env=env,
                                  stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=40)
            assert client.returncode==0,(client.stdout,client.stderr)
            closed_loop=json.loads(client.stdout)
            assert closed_loop["within_tolerance"] and 0<closed_loop["steps"]<=1000
            native=True
    return dict(format="armstudio.steps/v1",sessions=sessions,runtime=str(exe),portable=portable,
                powershell_client=native,closed_loop=closed_loop,contact_count=len(contact["contacts"]),
                startup_full_freeze_ms=frozen_seconds*1000,startup_current_ms=describe_seconds*1000,
                startup_allocates_no_frozen_model=True,
                source_files_unchanged=len(before),two_independent_processes=True,
                external_cwd_clean=True,exact_reference=True,no_graphics_imports=True,close_and_eof=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=ROOT)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="双轴 本地流 ") as folder:
        result=run(args.root.resolve(),Path(folder))
    text=json.dumps(result,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(text+"\n","utf8")
    print(text)
