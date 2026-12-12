"""只用 Python 标准库跨目录读取同拍观察，对照原始 JSONL、角差统计和 CSV。"""
import argparse
import csv
from hashlib import sha256
import json
from math import isclose,sqrt
import os
from pathlib import Path
from subprocess import run
import sys
from tempfile import TemporaryDirectory
from threading import Event

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.encoder_report import SAMPLE,describe_history


def check(tmp):
    # -S excludes installed packages on a development interpreter. The deny hook also covers embedded ._pth.
    python=Path(sys.executable)
    if python.name.lower()=="pythonw.exe":
        python=python.with_name("python.exe")
    boot="""import sys
class Guard:
 def find_spec(self,name,path=None,target=None):
  if name.split('.')[0] in ('PySide6','serial','numpy','mujoco','cv2','glfw','OpenGL'):raise RuntimeError(name)
sys.meta_path.insert(0,Guard())
sys.path.insert(0,sys.argv.pop(1))
from studio.encoder_report import main
raise SystemExit(main())
"""
    def cli(*args,ok=True):
        r=run([python,"-I","-S","-B","-X","utf8","-c",boot,ROOT,*args],cwd=tmp,capture_output=True,
              env=dict(os.environ,DISPLAY="",QT_QPA_PLATFORM="absent"),timeout=10)
        assert (r.returncode==0)==ok,(r.returncode,r.args,r.stderr[-800:])
        if ok:
            return json.loads(r.stdout)
        assert not r.stdout and b"Traceback" not in r.stderr
    events=[json.loads(row) for row in SAMPLE.read_bytes().splitlines()]
    original=sha256(SAMPLE.read_bytes()).hexdigest()
    obs=[r for r in events if r["event"]=="encoder_observation"]
    timed=next(r for r in obs if r["status"]=="stale")
    first=describe_history(SAMPLE,at=(1,timed["elapsed_s"]))
    assert first==cli(SAMPLE,"--at","1",str(timed["elapsed_s"]))
    assert first["selected"]["status"]=="stale"
    sec=first["sections"][0]
    for name in ("J1","J2"):
        assert first["selected"]["axes"][name]["observed_deg"] is None
        vals=[r["delta_deg"][name] for r in obs if r["delta_deg"].get(name) is not None]
        stats=sec["axes"][name]
        assert stats["valid"]==len(vals) and stats["peak"]["absolute_delta_deg"]==max(map(abs,vals))
        assert isclose(stats["rms_deg"],sqrt(sum(v*v for v in vals)/len(vals)),abs_tol=1e-12)
    # Two complete connections reuse clock times; select the second explicitly. Port is untrusted text.
    copied=json.loads(json.dumps(events))
    copied[0].update(port="=1+1",source="fixture")
    my=tmp/"重复的主机时刻.jsonl"
    my.write_text("".join(json.dumps(r)+"\n" for r in events+copied),"utf8")
    csvpath=tmp/"观察.csv"
    both=cli(my,"--at","2",str(obs[0]["elapsed_s"]+.0001),"--csv",csvpath)
    assert len(both["sections"])==2 and both["selected"]["row"]==1 and both["selected"]["section"]==2
    assert both["sections"][1]["port"]=="=1+1" and both["exported_observations"]==2*len(obs)
    with csvpath.open(encoding="utf-8-sig",newline="") as src:
        rows=list(csv.DictReader(src))
    assert len(rows)==4*len(obs)
    assert {r["port"] for r in rows if r["section"]=="2"}=={"'=1+1"}
    assert any(float(r["delta_deg"])<0 for r in rows if r["delta_deg"])
    a=csvpath.read_bytes()
    cli(my,"--csv",csvpath,ok=False)
    assert csvpath.read_bytes()==a
    for args in (("0","0"),("3","0"),("1","0"),("1","1e20"),("1","nan")):
        unused=tmp/"不应导出.csv"
        cli(my,"--at",*args,"--csv",unused,ok=False)
        assert not unused.exists()
    raw=tmp/"只有原始RX.jsonl"
    raw.write_text("".join(json.dumps(r)+"\n" for r in events if r["event"]!="encoder_observation"),"utf8")
    cli(raw,ok=False)
    stop=Event()
    stop.set()
    try:
        describe_history(my,cancelled=stop)
    except InterruptedError:
        pass
    else:
        raise AssertionError("应响应取消")
    assert sha256(SAMPLE.read_bytes()).hexdigest()==original
    return dict(sample_sha256=original,independent_valid_observations=sec["axes"]["J1"]["valid"],
                sample=sec,stale_observation=first["selected"],repeated_connection_count=2,
                exported_csv_rows=len(rows),input_unchanged=True,stdlib_only=True,raw_rx_refused=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="编码器离线终端 ") as d:
        result=check(Path(d))
    data=json.dumps(result,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(data+"\n","utf8")
    print(data)
