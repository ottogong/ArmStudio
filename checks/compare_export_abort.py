"""真实进程组中断、拒绝写入、暂存写满及发布中断均须保留两份旧输出。"""
import argparse
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
PROJECT=ROOT/"examples/V2_J1_J2"


def command(j,c,n):
    args=[sys.executable,"-B","-X","utf8",str(ROOT/"main.py"),str(PROJECT),
          "--cspace","--compare-paths","--samples",str(n),"--csv",str(c),"--overwrite"]
    return args if j is None else [*args,"--output",str(j)]


def cancelled(j,c,tmp):
    env=dict(os.environ,TMP=str(tmp),TEMP=str(tmp),TMPDIR=str(tmp))
    proc=subprocess.Popen(command(j,c,100000),cwd=j.parent,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          creationflags=getattr(subprocess,"CREATE_NEW_PROCESS_GROUP",0))
    try:
        deadline=monotonic()+20
        staged_bytes=0
        while monotonic()<deadline:
            if os.name=="nt":
                staged_bytes=sum(p.stat().st_size for p in tmp.iterdir() if p.is_file())
                if staged_bytes>65536:
                    break
            elif list(j.parent.glob(".armstudio-export-*")):
                sleep(.25)
                break
            if proc.poll() is not None:
                raise AssertionError(proc.stderr.read())
            sleep(.01)
        else:
            raise TimeoutError("未见真实采样暂存")
        started=monotonic()
        os.kill(proc.pid,signal.CTRL_BREAK_EVENT if os.name=="nt" else signal.SIGINT)
        out,err=proc.communicate(timeout=10)
        assert proc.returncode==130 and not out and "取消" in err.decode("utf8"),(proc.returncode,err)
        return dict(exit=proc.returncode,elapsed_after_signal_s=round(monotonic()-started,3),
                    observed_temp_bytes=staged_bytes if os.name=="nt" else None)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def check(folder):
    from studio import cspace_cli
    tmp=folder/"系统暂存"
    tmp.mkdir()
    j,c=folder/"已有.json",folder/"已有.csv"
    originals={j:b'{"original":true}\n',c:"原CSV\n".encode("utf-8-sig")}
    for path,raw in originals.items():
        path.write_bytes(raw)
    def unchanged():
        assert all(p.read_bytes()==raw for p,raw in originals.items())
        assert not list(folder.glob(".armstudio-export-*")) and not list(tmp.iterdir())
    result={"signal":cancelled(j,c,tmp)}
    unchanged()
    opts=SimpleNamespace(output=j,csv=c,compare_paths=True,overwrite=True,from_checkpoint=None,
                         route=None,grid=None,samples=181,start_deg=None,end_deg=None)
    @contextmanager
    def full_disk():
        with TemporaryFile(dir=tmp) as spool:
            class Disk:
                def write(self,b):
                    if spool.tell()>1024:
                        raise OSError(errno.ENOSPC,"临时卷空间已用尽（注入）")
                    return spool.write(b)
            yield Disk()
    with patch.object(cspace_cli,"TemporaryFile",full_disk):
        try:
            cspace_cli.run(PROJECT,opts)
        except OSError as exc:
            assert exc.errno==errno.ENOSPC
        else:
            raise AssertionError("暂存写满应终止发布")
    unchanged()
    result["injected_temp_enospc_kept_both"]=True
    replace=os.replace
    def after_first(src,dest):
        replace(src,dest)
        if dest==j and j.read_bytes()!=originals[j]:
            raise KeyboardInterrupt()
    with patch.object(os,"replace",after_first):
        assert cspace_cli.run(PROJECT,opts)==130
    unchanged()
    result["interrupted_between_publications_kept_both"]=True
    # The CSV has already been published when the stdout consumer sees its first byte.
    # A failed stdout copy must still roll the named file back.
    with subprocess.Popen(command(None,c,3001),stdout=subprocess.PIPE,stderr=subprocess.PIPE,cwd=folder) as child:
        prefix=child.stdout.read(128)
        child.stdout.close()
        assert prefix.startswith(b'{"format":') and len(prefix)==128
        code=child.wait(timeout=20)
        assert code!=0,(code,child.stderr.read())
    unchanged()
    result["closed_stdout_kept_csv"]=True
    result["closed_stdout_exit"]=code
    if os.name=="nt":
        from portable_cad import readonly_install
        locked=folder/"无写权限"
        (locked/"runtime").mkdir(parents=True)
        locked_csv=locked/"已有.csv"
        locked_csv.write_bytes(originals[c])
        with readonly_install(locked,template=locked_csv):
            started=monotonic()
            p=subprocess.run(command(j,locked_csv,181),capture_output=True,timeout=10)
            result["windows_acl_denial_s"]=round(monotonic()-started,3)
            assert p.returncode==2 and not p.stdout and locked_csv.read_bytes()==originals[c],p.stderr
        unchanged()
        assert not list(locked.glob(".armstudio-export-*"))
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    parser.add_argument("--console",action="store_true",help=argparse.SUPPRESS)
    opts=parser.parse_args()
    if os.name=="nt" and not opts.console:
        si=subprocess.STARTUPINFO()
        si.dwFlags=subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow=subprocess.SW_HIDE
        args=[sys.executable,"-B","-X","utf8",str(Path(__file__).resolve()),"--console"]
        if opts.report:
            args+=["--report",str(opts.report.resolve())]
        run=subprocess.run(args,creationflags=subprocess.CREATE_NEW_CONSOLE,startupinfo=si,
                           capture_output=True,timeout=60)
        sys.stdout.buffer.write(run.stdout)
        sys.stderr.buffer.write(run.stderr)
        raise SystemExit(run.returncode)
    with TemporaryDirectory(prefix="ArmStudio 中断双路线 ") as temp:
        result=check(Path(temp))
    encoded=json.dumps(result,ensure_ascii=False,indent=2)+"\n"
    if opts.report:
        opts.report.write_text(encoded,"utf8")
    print(encoded,end="")
