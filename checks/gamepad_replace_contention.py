"""用两个并发 Win32 读进程和一个写进程核对每次打开取得完整原子版本。"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic


def row(i):
    return json.dumps({"seq":i,"text":(str(i)+"|")*20}).encode()


def observe(ex, path, stop, raw_opens):
    errors = {}
    reads = 0
    last = -1
    print("ready", flush=True)
    while not stop.exists():
        try:
            if raw_opens:
                with ex.open_snapshot(path) as handle:
                    raw = handle.read()
            else:
                raw = ex.read_snapshot_bytes(path, ex.MAX_BYTES, live=True)
            seq = json.loads(raw)["seq"]
            assert seq >= last and raw == row(seq), (seq,last)
            last = seq
            reads += 1
        except OSError as exc:
            key = f"{type(exc).__name__}/{getattr(exc,'winerror',None)}"
            errors[key] = errors.get(key,0)+1
    print(json.dumps(dict(reads=reads,last=last,errors=errors)), flush=True)


def stress(ex, args):
    with TemporaryDirectory(prefix="ArmStudio 原子换名 ") as d:
        folder = Path(d)
        path, stop, pending = folder/"输入.json", folder/"完成", folder/"已完整写入.tmp"
        path.write_bytes(row(0))
        workers = []
        try:
            for _ in range(2):
                p = subprocess.Popen([sys.executable,"-I","-S","-B",__file__,args.module_dir,
                                      "--reader",path,stop,*(["--raw"] if args.raw else [])],
                                     stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                workers.append(p)
                assert p.stdout.readline().strip() == b"ready"
            start = monotonic()
            for seq in range(1,args.count+1):
                pending.write_bytes(row(seq))
                ex.replace_snapshot(pending,path)
            stop.touch()
            elapsed = monotonic()-start
            records = []
            for p in workers:
                out, err = p.communicate(timeout=10)
                assert p.returncode == 0, err
                records.append(json.loads(out))
            assert all(r["reads"] > 0 for r in records)
            if not args.raw:
                assert all(not r["errors"] for r in records), records
            return dict(writes=args.count, elapsed=round(elapsed,3), raw_opens=args.raw, readers=records)
        finally:
            stop.touch(exist_ok=True)
            for p in workers:
                if p.poll() is None:
                    p.kill()
                p.wait(5)
                p.stdout.close()
                p.stderr.close()


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module_dir", type=Path)
    parser.add_argument("--count", type=int, default=2000)
    parser.add_argument("--reader", nargs=2, type=Path)
    parser.add_argument("--raw", action="store_true", help="仅诊断每次底层打开；默认通过正式活动快照读取")
    parser.add_argument("--report", type=Path)
    args=parser.parse_args()
    args.module_dir = args.module_dir.resolve()
    sys.path.insert(0,str(args.module_dir))
    import gamepad_exchange
    if args.reader:
        observe(gamepad_exchange,*args.reader,args.raw)
    else:
        result = stress(gamepad_exchange,args)
        text = json.dumps(result,indent=2)+"\n"
        if args.report:
            args.report.write_text(text,encoding="utf8")
        print(text,end="")
