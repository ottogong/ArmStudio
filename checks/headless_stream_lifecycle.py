"""用真实标准管道、退出的父进程和共享工程，核对只计算进程的退出与现场归属。"""
import argparse
from codecs import BOM_UTF8
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
import ctypes as ct
from ctypes import wintypes as wt
import errno
from hashlib import file_digest
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


HERE=Path(__file__).resolve()
ROOT=HERE.parents[1]
sys.path.insert(0,str(ROOT))
PROJECT="同一台双轴 裸臂"


def command(project,*options):
    return [sys.executable,"-B","-X","utf8","-m","studio.headless_stream",str(project),*map(str,options)]


@contextmanager
def child(cmd, **options):
    p=subprocess.Popen(cmd,cwd=ROOT,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,**options)
    try:
        yield p
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(10)
        for s in (p.stdin,p.stdout,p.stderr):
            if s is not None:
                s.close()


def call(p,**req):
    p.stdin.write(json.dumps(req).encode()+b"\n")
    p.stdin.flush()
    reply=p.stdout.readline()
    assert reply.endswith(b"\n")
    return json.loads(reply)


def handles():
    if os.name=="nt":
        count=wt.DWORD()
        if not ct.windll.kernel32.GetProcessHandleCount(wt.HANDLE(-1),ct.byref(count)):
            raise ct.WinError()
        return count.value
    proc=Path("/proc/self/fd")
    return len(list(proc.iterdir())) if proc.is_dir() else None


def io_cases(project,folder):
    from studio.headless_stream import write_reply
    class InvalidFile:
        def __init__(self,f):
            self.fileno=f.fileno
        def write(self,data):
            raise OSError(errno.EINVAL,"模拟普通文件的无效写入")
    with (folder/"输出文件.bin").open("wb") as regular:
        try:
            write_reply(InvalidFile(regular),b"should fail")
        except OSError as exc:
            assert exc.errno==errno.EINVAL
        else:
            raise AssertionError("普通文件的写错误不能当成管道正常断开")
    checkpoint=folder/"不完整关闭.armstate"
    cmd=command(project,"--checkpoint-out",checkpoint)
    data=(BOM_UTF8+b'{"id":"first","op":"step","count":8}\r\n'+
          BOM_UTF8+b'{"id":"bad","op":"step","count":50}\n'+
          b'{"op":"observe"}\n{"op":"close"}')
    run=subprocess.run(cmd,cwd=ROOT,input=data,capture_output=True,timeout=30)
    assert run.returncode==0 and not run.stderr and not checkpoint.exists(),run.stderr
    rows=list(map(json.loads,run.stdout.splitlines()))
    assert rows[0]["result"]["step_index"]==8 and rows[0]["id"]=="first"
    assert rows[1]["error"]["code"]=="invalid_request" and rows[2]["result"]==rows[0]["result"]
    assert rows[3]["error"]["code"]=="invalid_request" and "LF" in rows[3]["error"]["message"]
    bad=subprocess.run(cmd,cwd=ROOT,input=b'{"op":"step","count":',capture_output=True,timeout=30)
    assert json.loads(bad.stdout)["error"]["code"]=="invalid_request" and not checkpoint.exists()
    warm=handles()
    exits=[]
    for i in range(6):
        with child(command(project)) as p:
            read=call(p,op="step",count=i)["result"]
            assert read["step_index"]==i
            if i%2:
                assert call(p,op="close")["result"]["closed"]
            p.stdin.close()
            assert not p.stdout.read()
            exits.append(p.wait(10))
            assert not p.stderr.read()
        del p
    after=handles()
    assert exits==[0]*len(exits) and (warm is None or after<=warm+1),(warm,after)
    for mode in ("small","mid_reply","schema"):
        argv=command(project) if mode!="schema" else [*command(project)[:-1],"--schema","reply"]
        with child(argv) as p:
            if mode!="schema":
                assert call(p,op="describe")["ok"]
            if mode=="mid_reply":
                p.stdin.write(json.dumps(dict(id="x"*60000,op="step",count=3)).encode()+b"\n")
                p.stdin.flush()
                prefix=p.stdout.read(128)
                assert len(prefix)==128 and b"\n" not in prefix
            p.stdout.close()
            if mode=="small":
                p.stdin.write(b'{"op":"observe"}\n')
                p.stdin.flush()
            p.stdin.close()
            assert p.wait(12)==0 and not p.stderr.read(),mode
    # Receiving only a prefix of the close acknowledgement does not roll back a
    # checkpoint already published. Reopen and compare the actual physics state.
    from studio.headless import open_project, snapshot
    saved=folder/"确认回复被截断.armstate"
    with child(command(project,"--checkpoint-out",saved)) as p:
        actual=call(p,op="step",count=17,target_rad={"J1":.75})["result"]
        p.stdin.write(json.dumps(dict(id="x"*60000,op="close")).encode()+b"\n")
        p.stdin.flush()
        prefix=p.stdout.read(128)
        p.stdout.close()
        p.stdin.close()
        assert b"\n" not in prefix and p.wait(15)==0 and not p.stderr.read()
    with open_project(project,checkpoint=saved) as restored:
        state=snapshot(restored)
    assert state["joints_rad"]==actual["q_rad"] and state["time_s"]==actual["time_s"]
    return dict(reopen_exit_codes=exits,parent_handles_before=warm,parent_handles_after=after,
                first_bom_crlf_accepted=True,interior_bom_rejected=True,unterminated_close_saved=False,
                regular_file_einval_propagated=True,
                checkpoint_after_lost_close_ack_s=state["time_s"],
                broken_stdout_clean_exits=["small reply","128 bytes of 60 kB reply","schema"])


def race(project,folder):
    from studio.headless import open_project, snapshot
    new=folder/"同名输出.armstate"
    with ExitStack() as stack:
        pair=[stack.enter_context(child(command(project,"--checkpoint-out",new))) for _ in range(2)]
        for p in pair:
            assert call(p,op="observe")["result"]["step_index"]==0
        states=[call(p,op="step",count=n,target_rad={"J1":q})["result"]
                for p,n,q in zip(pair,(32,79),(.68,1.04))]
        assert [call(p,op="observe")["result"] for p in pair]==states
        with ThreadPoolExecutor(2) as pool:
            replies=list(pool.map(lambda p:call(p,op="close"),pair))
        assert sorted(r["ok"] for r in replies)==[False,True],replies
        winner=next(i for i,r in enumerate(replies) if r["ok"])
        assert replies[1-winner]["error"]["code"]=="checkpoint_error"
        assert pair[winner].wait(10)==0 and pair[1-winner].wait(10)==1
        assert not any(p.stderr.read() for p in pair)
        with open_project(project,checkpoint=new) as restored:
            state=snapshot(restored)
        assert state["joints_rad"]==states[winner]["q_rad"] and state["time_s"]==states[winner]["time_s"]
    return dict(independent_steps=[32,79],winner_steps=states[winner]["step_index"],
                restored_time_s=state["time_s"],duplicate_destination_error="checkpoint_error")


def abandon(folder,mode):
    # This process intentionally exits without running a Python finally block,
    # closing the only client ends of both OS pipes. The harness is its parent.
    cmd=command(folder/PROJECT,"--checkpoint-out",folder/(mode+".armstate"))
    mark=folder/(mode+"-child.pid")
    bootstrap=("import os,sys,pathlib,runpy; pathlib.Path(sys.argv.pop(1)).write_text(str(os.getpid()));"
               "runpy.run_module('studio.headless_stream',run_name='__main__')")
    cmd[4:6]=["-c",bootstrap,str(mark)]
    with (folder/(mode+".stderr")).open("wb") as log:
        p=subprocess.Popen(cmd,cwd=ROOT,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=log)
        assert call(p,op="describe")["ok"]
        if mode=="pending_reply":
            p.stdin.write(json.dumps(dict(op="observe",id="z"*60000)).encode()+b"\n")
            p.stdin.flush()
            assert len(p.stdout.read(128))==128
        elif mode=="partial_request":
            p.stdin.write(b'{"op":"close"}')
            p.stdin.flush()
        print("READY",flush=True)
        assert sys.stdin.buffer.read(1)==b"!"
        os._exit(23)


def actual_parent_death(folder):
    # Wait on a handle to the actual Python worker. A venv launcher may introduce
    # another process, and polling only its PID would miss a surviving worker.
    kernel=ct.WinDLL("kernel32",use_last_error=True)
    kernel.OpenProcess.argtypes=[wt.DWORD,wt.BOOL,wt.DWORD]
    kernel.OpenProcess.restype=wt.HANDLE
    kernel.WaitForSingleObject.argtypes=[wt.HANDLE,wt.DWORD]
    kernel.GetExitCodeProcess.argtypes=[wt.HANDLE,ct.POINTER(wt.DWORD)]
    kernel.TerminateProcess.argtypes=[wt.HANDLE,wt.UINT]
    kernel.CloseHandle.argtypes=[wt.HANDLE]
    result={}
    for mode in ("idle","partial_request","pending_reply"):
        with child([sys.executable,"-B","-X","utf8",HERE,"--abandon",folder,mode]) as parent:
            assert parent.stdout.readline().strip()==b"READY"
            pid=int((folder/(mode+"-child.pid")).read_text())
            handle=kernel.OpenProcess(0x100000|0x1000|0x0001,False,pid)
            if not handle:
                raise ct.WinError(ct.get_last_error())
            try:
                parent.stdin.write(b"!")
                parent.stdin.flush()
                assert parent.wait(10)==23
                if kernel.WaitForSingleObject(handle,10000)!=0:
                    kernel.TerminateProcess(handle,99)
                    raise AssertionError("父进程退出后仍有服务进程 · "+mode)
                code=wt.DWORD()
                assert kernel.GetExitCodeProcess(handle,ct.byref(code)) and code.value==0
                assert not (folder/(mode+".stderr")).read_bytes()
                assert not (folder/(mode+".armstate")).exists()
                result[mode]=code.value
            finally:
                kernel.CloseHandle(handle)
    return result


def check(folder):
    project=folder/PROJECT
    shutil.copytree(ROOT/"examples/V2_J1_J2",project,ignore=shutil.ignore_patterns("runs","__pycache__"))
    def hashes():
        result={}
        for p in project.rglob("*"):
            if p.is_file():
                with p.open("rb") as f:
                    result[p.relative_to(project)]=file_digest(f,"sha256").hexdigest()
        return result
    original=hashes()
    result=io_cases(project,folder)
    result["parallel"]=race(project,folder)
    result["actual_parent_os_exit"]=actual_parent_death(folder) if os.name=="nt" else "Windows 专项"
    assert hashes()==original
    result["unchanged_project_files"]=len(original)
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--abandon",nargs=2,help=argparse.SUPPRESS)
    parser.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    if args.abandon:
        abandon(Path(args.abandon[0]),args.abandon[1])
    elif args.worker:
        print(json.dumps(check(args.worker),ensure_ascii=False))
    else:
        with TemporaryDirectory(prefix="计算流生命周期 ") as tmp:
            data=subprocess.check_output([sys.executable,"-B","-X","utf8",HERE,"--worker",tmp],cwd=ROOT,
                                         encoding="utf8",timeout=120)
        text=json.dumps(json.loads(data),ensure_ascii=False,indent=2)+"\n"
        if args.report:
            args.report.write_text(text,"utf8")
        print(text,end="")
