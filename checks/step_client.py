"""纯标准库调用者驱动真实计算包，另用可控的管道对端注入断链和超时。"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
import importlib.util
import json
from math import isclose
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]


def api():
    # The external application gets only this single source file.
    spec=importlib.util.spec_from_file_location("external_arm_client",Path.cwd()/"step_client.py")
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def physics(package):
    import ctypes
    mod=api()
    Client=mod.StepClient
    assert sys.flags.isolated and sys.flags.no_site
    assert all(importlib.util.find_spec(n) is None for n in ("mujoco","numpy","PySide6"))
    p=Path("裸臂 工程")
    output=Path("采样后现场.armstate")
    with Client(p,runtime=package,checkpoint_out=output) as arm:
        initial=arm.observe()
        assert arm.describe()["axes"]==["J1","J2"] and initial["step_index"]==0
        try:
            arm.step(1,{"J1":200})
        except mod.StepRequestError as exc:
            assert exc.code=="invalid_request"
        else:
            raise AssertionError("越界命令应被拒绝")
        assert arm.observe()==initial
        q={"J2":1.48,"J1":.67}
        probe=arm.probe(q,differential=True)
        assert probe["q_rad"]==q and probe["differential"]["rank"]==2 and probe["time_s"]==initial["time_s"]
        def send(i):
            return i,arm.step(i+1,{"J1":.55+i*.006})
        with ThreadPoolExecutor(6) as pool:
            rows=list(pool.map(send,range(12)))
        total=0
        for i,row in sorted(rows,key=lambda pair:pair[1]["step_index"]):
            total+=i+1
            assert row["step_index"]==total and isclose(row["target_rad"]["J1"],.55+i*.006,abs_tol=1e-12)
        final=arm.observe()
        assert final["step_index"]==78 and not output.exists()
    assert arm.close()["checkpoint"]==str(output.absolute())
    runtime=package/"runtime/python.exe"
    with Client(p,runtime=runtime,from_checkpoint=output) as resumed:
        again=resumed.observe()
        assert again==dict(final,step_index=0)
        assert resumed.reset()["q_rad"]==initial["q_rad"]
    try:
        with Client(p,runtime=package,checkpoint_out="意外.armstate") as interrupted:
            interrupted.step(6)
            raise KeyboardInterrupt()
    except KeyboardInterrupt:
        pass
    assert not Path("意外.armstate").exists()
    with Client(p,runtime=package,checkpoint_out="主动放弃.armstate") as stopped:
        stopped.abort()
    assert not Path("主动放弃.armstate").exists()
    collision=Path("并发写入.armstate")
    try:
        with Client(p,runtime=package,checkpoint_out=collision) as shared:
            shared.step(1)
            collision.write_bytes(b"another caller")
    except FileExistsError:
        pass
    else:
        raise AssertionError("目标已经由另一个调用方创建")
    assert collision.read_bytes()==b"another caller"
    with Client(p,runtime=package,checkpoint_out="未确认.armstate") as slow:
        service=slow._link.process
        slow.timeout=.015
        try:
            slow.step(10000)
        except TimeoutError:
            pass
        else:
            raise AssertionError("大批真实步进未触发测试的 15 ms 应答超时")
        assert service.wait(3) is not None
    assert not Path("未确认.armstate").exists() and not list(Path.cwd().glob(".armstudio-step-*"))
    def handles():
        count=ctypes.c_ulong()
        assert ctypes.windll.kernel32.GetProcessHandleCount(ctypes.c_void_p(-1),ctypes.byref(count))
        return count.value
    before=handles()
    closed=[]
    for _ in range(6):
        with Client(p,runtime=package) as session:
            assert session.observe()["step_index"]==0
        closed.append(session)
    after=handles()
    assert after<=before+1,(before,after)
    return dict(format="armstudio.steps/v1",external_caller_site_disabled=True,
                caller_simulation_packages_absent=True,concurrent_commands=len(rows),total_steps=total,
                clock_s=final["time_s"],checkpoint_resumed_exactly=again==dict(final,step_index=0),
                probe_rank=probe["differential"]["rank"],late_target_untouched=True,real_step_timeout_s=.015,
                retained_closed_clients=len(closed),process_handles=[before,after])


def peer(mode):
    """Deliberately incomplete companion, used only to control the exact byte at which the link breaks."""
    log=Path(mode+".jsonl")
    args=sys.argv[3:]
    output=Path(args[args.index("--checkpoint-out")+1])
    for line in sys.stdin.buffer:
        q=json.loads(line)
        with log.open("ab") as f:
            f.write(line)
        reply=dict(id=q["id"],ok=True,result={"format":"armstudio.steps/v1"})
        if q["op"]=="step":
            if mode in ("timeout","abort"):
                sleep(8)
            if mode=="queue":
                sleep(.4)
            if mode=="truncated":
                sys.stdout.buffer.write(b'{"id":')
                sys.stdout.flush()
                return
            if mode=="wrong_id":
                reply["id"]+=1
        if q["op"]=="close":
            output.write_bytes(b"not published")
            if mode=="lost_ack":
                return
            reply["result"]=dict(closed=True,checkpoint=str(output))
        print(json.dumps(reply),flush=True)
        if q["op"]=="close":
            if mode=="nonzero":
                raise SystemExit(7)
            return


def faults():
    mod=api()
    results={}
    for mode in ("timeout","truncated","wrong_id","lost_ack","nonzero"):
        cmd=[sys.executable,"-I","-S","-B",str(Path(__file__).resolve()),"--peer",mode]
        output=Path(mode+".armstate")
        with patch.object(mod,"_command",return_value=(cmd,Path.cwd())):
            client=mod.StepClient(Path.cwd(),runtime="fixture",checkpoint_out=output)
        service=client._link.process
        client.timeout=.18
        try:
            if mode in ("lost_ack","nonzero"):
                client.close()
            else:
                client.step(7)
        except (TimeoutError,ConnectionError) as exc:
            results[mode]=type(exc).__name__
        else:
            raise AssertionError(mode)
        assert service.wait(3) is not None and not output.exists()
        cmds=[json.loads(row)["op"] for row in Path(mode+".jsonl").read_bytes().splitlines()]
        assert cmds==["describe","close" if mode in ("lost_ack","nonzero") else "step"],cmds
    cmd=[sys.executable,"-I","-S","-B",str(Path(__file__).resolve()),"--peer","queue"]
    with patch.object(mod,"_command",return_value=(cmd,Path.cwd())):
        queued=mod.StepClient(Path.cwd(),runtime="fixture",checkpoint_out="排队结束.armstate")
    with queued,ThreadPoolExecutor(1) as pool:
        first=pool.submit(queued.step,5)
        deadline=monotonic()+2
        while b'"op":"step"' not in Path("queue.jsonl").read_bytes() and monotonic()<deadline:
            sleep(.005)
        queued.timeout=.01
        try:
            queued.step(999)
        except TimeoutError as exc:
            assert "尚未发送" in str(exc)
        else:
            raise AssertionError("等待请求槽位时应超时")
        queued.timeout=2
        assert first.result(2) and queued.observe()
    received=[json.loads(v)["op"] for v in Path("queue.jsonl").read_bytes().splitlines()]
    assert received==["describe","step","observe","close"]
    results["queued_timeout_kept_session"]=received
    cmd=[sys.executable,"-I","-S","-B",str(Path(__file__).resolve()),"--peer","abort"]
    with patch.object(mod,"_command",return_value=(cmd,Path.cwd())):
        busy=mod.StepClient(Path.cwd(),runtime="fixture",checkpoint_out="正在请求.armstate")
    with busy, ThreadPoolExecutor(1) as pool:
        active=pool.submit(busy.step,8)
        deadline=monotonic()+2
        while b'"op":"step"' not in Path("abort.jsonl").read_bytes() and monotonic()<deadline:
            sleep(.005)
        busy.abort()
        try:
            active.result(2)
        except ConnectionError:
            pass
        else:
            raise AssertionError("另一个线程中止会话后不应确认在途动作")
    assert not Path("正在请求.armstate").exists()
    results["concurrent_abort_released_request"]=True
    assert not list(Path.cwd().glob(".armstudio-step-*"))
    return results


def orphan(package,mode):
    client=api().StepClient("裸臂 工程",runtime=package,checkpoint_out=mode+".armstate")
    assert client.step(3)["step_index"]==3
    print(client._link.process.pid,flush=True)
    def exit_now():
        assert sys.stdin.buffer.read(1)==b"!"
        os._exit(23)
    if mode=="idle":
        exit_now()
    assert sys.stdin.buffer.read(1)==b">"
    def before_publication(stage,dest):
        assert stage.is_file() and not dest.exists()
        print("STAGED",flush=True)
        exit_now()
    with patch.object(os,"rename",before_publication):
        client.close()


def check(package_zip,folder):
    from ctypes import WinDLL, wintypes
    from ctypes import get_last_error,WinError
    expected=Path(str(package_zip)+".sha256").read_text("utf-8-sig").split()[0]
    with package_zip.open("rb") as f:
        assert file_digest(f,"sha256").hexdigest()==expected.lower()
    with ZipFile(package_zip) as z:
        z.extractall(folder/"安装 中文")
    package=folder/"安装 中文/ArmStudioCompute"
    caller=folder/"仅标准库 调用方"
    caller.mkdir()
    shutil.copyfile(ROOT/"studio/step_client.py",caller/"step_client.py")
    shutil.copytree(package/"examples/V2_J1_J2",caller/"裸臂 工程")
    exe=getattr(sys,"_base_executable",sys.executable)
    base=[exe,"-I","-S","-B","-X","utf8",str(Path(__file__).resolve())]
    ran=subprocess.run([*base,"--external",package],cwd=caller,capture_output=True,timeout=70)
    assert ran.returncode==0,ran.stderr.decode("utf8","replace")
    result=json.loads(ran.stdout)
    kernel=WinDLL("kernel32",use_last_error=True)
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel.OpenProcess.restype=wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
    kernel.TerminateProcess.argtypes=[wintypes.HANDLE,wintypes.UINT]
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    result["abrupt_client_exit"]={}
    for mode in ("idle","before_publication"):
        with subprocess.Popen([*base,"--orphan",package,mode],cwd=caller,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as p:
            service=int(p.stdout.readline())
            handle=kernel.OpenProcess(0x100000|0x0001,False,service)
            if not handle:
                p.kill()
                raise WinError(get_last_error())
            try:
                if mode=="before_publication":
                    p.stdin.write(b">")
                    p.stdin.flush()
                    assert p.stdout.readline().strip()==b"STAGED"
                started=monotonic()
                p.stdin.write(b"!")
                p.stdin.flush()
                assert p.wait(3)==23 and kernel.WaitForSingleObject(handle,4000)==0
                pending=list(caller.glob(".armstudio-step-*/pending.armstate"))
                assert not (caller/(mode+".armstate")).exists() and len(pending)==int(mode=="before_publication")
                result["abrupt_client_exit"][mode]=dict(client_pid=p.pid,service_pid=service,
                        exit_wait_ms=round((monotonic()-started)*1000,1),private_stages=len(pending),published=False)
            finally:
                if kernel.WaitForSingleObject(handle,0)==258:
                    kernel.TerminateProcess(handle,87)
                kernel.CloseHandle(handle)
    return dict(compute_zip=package_zip.name,package_sha256=expected,**result)


if __name__=="__main__":
    if len(sys.argv)>2 and sys.argv[1]=="--peer":
        peer(sys.argv[2])
    elif len(sys.argv)>2 and sys.argv[1]=="--external":
        print(json.dumps(dict(physics=physics(Path(sys.argv[2])),faults=faults())))
    elif len(sys.argv)>2 and sys.argv[1]=="--orphan":
        orphan(Path(sys.argv[2]),sys.argv[3])
    else:
        import argparse
        p=argparse.ArgumentParser(description=__doc__)
        p.add_argument("zip",type=Path,help="已签摘要的 Windows 计算 ZIP，需支持 probe")
        p.add_argument("--report",type=Path)
        opts=p.parse_args()
        with TemporaryDirectory(prefix="ArmStudio 标准库客户端 ") as td:
            result=check(opts.zip.resolve(),Path(td))
        output=json.dumps(result,ensure_ascii=False,indent=2)+"\n"
        if opts.report:
            opts.report.write_text(output,"utf8")
        print(output,end="")
