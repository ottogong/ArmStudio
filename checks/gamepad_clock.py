"""Cross-runtime gamepad v1 timestamp and freshness checks. No USB devices used."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import get_clock_info, monotonic_ns, perf_counter_ns, sleep

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.gamepad_exchange import MAX_AGE_NS, Publisher, SnapshotReader, snapshot_time_ns


WORKER = """
import sys, json, time
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from gamepad_exchange import Publisher, SnapshotReader, snapshot_time_ns
path=Path(sys.argv[2])
p,r=Publisher(path),SnapshotReader(path)
print(json.dumps([sys.version.split()[0],time.get_clock_info('monotonic').implementation,
                  (time.perf_counter_ns()-time.monotonic_ns())/1e6]),flush=True)
for cmd in sys.stdin:
    cmd=cmd.strip()
    try:
        if cmd=='write':
            f=p.publish(dict(LX=-.4),True)
        elif cmd=='delay':
            stamp=time.monotonic_ns()
            time.sleep(.08)
            f=p.publish({},False,sampled_ns=stamp)
        elif cmd=='old':
            f=p.publish(dict(LX=1),True,sampled_ns=time.monotonic_ns()-600_000_000)
        else:
            f=r.read()
        print(json.dumps([f.seq,f.enable,(snapshot_time_ns()-f.mono_ns)/1e6]),flush=True)
    except ValueError:
        print('null',flush=True)
"""


def run(folder,legacy):
    exe=legacy/".venv/Scripts/python.exe"
    path=folder/"输入.json"
    sender=Publisher(path)
    reader=SnapshotReader(path)
    ages=[]
    with subprocess.Popen([str(exe),"-I","-S","-u","-c",WORKER,str(legacy),str(path)],
                          text=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as worker:
        def ask(cmd):
            worker.stdin.write(cmd+"\n")
            worker.stdin.flush()
            return json.loads(worker.stdout.readline())
        try:
            partner = json.loads(worker.stdout.readline())
            for index in range(48):
                frame=sender.publish({"LX":index/50},True)
                seq,on,age=ask("read")
                assert seq==frame.seq and on and 0<=age<=250
                ages.append(age)
            sleep(.31)
            assert ask("read") is None
            for index in range(48):
                seq,on,age=ask("write")
                received=reader.read()
                assert seq==received.seq and on and received.axes["LX"]==-.4
                ages.append((snapshot_time_ns()-received.mono_ns)/1e6)
            sleep(.035)  # Acquire the queued sample in a distinct Windows tick.
            seq,on,delay=ask("delay")
            assert not on and 60<=delay<=250 and reader.read().seq==seq
            assert ask("old") is None
            sleep(MAX_AGE_NS/1e9+.04)
            try:
                reader.read()
            except ValueError as e:
                assert "过期" in str(e)
            else:
                raise AssertionError("expired input accepted")
        finally:
            worker.stdin.close()
            worker.wait(timeout=5)
            assert worker.returncode==0
    return dict(application=[sys.version.split()[0],get_clock_info("monotonic").implementation,
                             (perf_counter_ns()-monotonic_ns())/1e6],legacy=partner,
                frames=len(ages),fresh_age_range_ms=[min(ages),max(ages)],queued_age_ms=delay,
                expired_rejected_in_both=True,threshold_ms=MAX_AGE_NS//1_000_000,physical_controller=False)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--legacy",type=Path,default=ROOT.parent/"状态机/block_sandbox")
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as tmp:
        report=json.dumps(run(Path(tmp),args.legacy.resolve()),ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(report+"\n",encoding="utf8")
    print(report)
