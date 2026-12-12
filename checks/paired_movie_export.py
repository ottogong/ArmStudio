"""Run with portable runtime/python.exe -B -X utf8 ... FULL_RECORD CSV_ONLY OUTPUT_DIR."""
import argparse
import csv
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import cv2 as cv


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT/"tools/render_paired_demo.py"
sys.path.insert(0,str(SCRIPT.parent))
from render_paired_demo import digest, mapping_label, verified_rows


def call(record, output, *args, succeeds=True):
    cmd = [sys.executable,"-B","-X","utf8",str(SCRIPT),"--record",str(record),"--output",str(output),*map(str,args)]
    proc = subprocess.run(cmd, capture_output=True, encoding="utf8", errors="replace", timeout=200)
    if not succeeds:
        assert proc.returncode != 0 and not output.exists(), proc.stdout
        return proc.stderr.strip()
    assert proc.returncode == 0, proc.stderr
    audit = json.loads(proc.stdout.splitlines()[-1])
    capture=cv.VideoCapture(str(output))
    try:
        found=0
        while True:
            ok, image=capture.read()
            if not ok:
                break
            assert image.shape[:2] == (810,1440)
            found+=1
        assert found==audit["decoded_frames"]
    finally:
        capture.release()
    return audit


def edge_data(folder, template):
    with (template/"paired.csv").open(encoding="utf-8-sig", newline="") as stream:
        original=next(csv.DictReader(stream))
    rows=[]
    for session,flags,times,seqs in (("全中立",[False]*3,[0,120,360],[887,900,1040]),
                                      ("起步已使能",[True,True,False],[0,.18,.36],[4321,4324,4325])):
        for i,(enabled,t,seq) in enumerate(zip(flags,times,seqs)):
            row=dict(original,session=session,frame=seq,source_ns=25_000_000_000+round(t*1e9),
                     LX=.5 if enabled else .0,LY=.0,enable=enabled)
            for side in ("2d","3d"):
                row.update({side+"_phase":"active" if enabled else "ready", side+"_sim_s":t,
                            side+"_observed_age_ms":1.})
                for joint in ("J1","J2"):
                    val=0. if session=="全中立" else (i+1)*9.5
                    row[side+f"_{joint}_target_deg"]=val
                    row[side+f"_{joint}_feedback_deg"]=val
            rows.append(row)
    with (folder/"paired.csv").open("w",encoding="utf-8-sig",newline="") as stream:
        writer=csv.DictWriter(stream,fieldnames=list(original))
        writer.writeheader()
        writer.writerows(rows)
    for side,unit in (("2d","rad"),("3d","deg")):
        with (template/f"{side}.jsonl").open(encoding="utf8") as stream:
            header=json.loads(stream.readline())
        header.update(unit=unit,mapping={"RX":{"joint":"J2","inverse":side=="2d","rate":1.,"limits":[-3,3]}})
        with (folder/f"{side}.jsonl").open("w",encoding="utf8") as stream:
            def write(data):
                stream.write(json.dumps(data,ensure_ascii=False)+"\n")
            write(header)
            for row in rows:
                src=dict(schema="armstudio.gamepad/v1",session=row["session"],seq=row["frame"],mono_ns=row["source_ns"],
                         axes={"LX":row["LX"],"LY":row["LY"]},enable=row["enable"])
                values={}
                for joint in ("J1","J2"):
                    q=row[side+f"_{joint}_feedback_deg"]
                    values[joint]=[math.radians(q) if unit=="rad" else q]*2
                write(dict(event="sample",source=src,mono_ns=src["mono_ns"]+1_000_000,sim_s=row[side+"_sim_s"],
                           phase=row[side+"_phase"],joints=values))
            write(dict(event="closed",dropped=0))


def race_checks(real):
    """Place someone else's file after preflight, then verify the actual CLI result and bytes."""
    from PySide6 import QtGui as G
    from render_paired_demo import export
    os.environ["QT_QPA_PLATFORM"]="offscreen"
    app=G.QGuiApplication.instance() or G.QGuiApplication([])
    install=Path(sys.executable).resolve().parents[1]
    owned=b"external writer: keep these bytes"
    with TemporaryDirectory(prefix="影片输出竞态-") as directory:
        tmp=Path(directory)
        for role in ("movie","report"):
            movie,report=tmp/(role+".mp4"),tmp/(role+".json")
            with subprocess.Popen([sys.executable,"-B","-X","utf8",str(SCRIPT),"--record",str(real),
                                   "--output",str(movie),"--report",str(report)],stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE,text=True,encoding="utf8") as proc:
                assert proc.stdout.readline().startswith("PROGRESS 0 ")
                blocked=movie if role=="movie" else report
                with blocked.open("xb") as target:
                    target.write(owned)
                output,err=proc.communicate(timeout=140)
            assert blocked.read_bytes()==owned
            if role=="movie":
                assert proc.returncode and not report.exists() and "目标 MP4 已被占用" in err,err
            else:
                delivery=json.loads(output.splitlines()[-1])["delivery"]
                assert not proc.returncode and movie.is_file() and "影片已保存到" in err,err
                assert delivery["status"]=="movie_saved_with_warnings" and delivery["movie"]==str(movie)
                assert "核验报告未写入" in delivery["warnings"][0]
        # The example mode has a third destination. Insert the colliding poster during rendering.
        example=tmp/"既有截帧.mp4"
        poster=example.with_suffix(".png")
        def insert_file(done,total):
            if done==0:
                with poster.open("xb") as target:
                    target.write(owned)
        evidence=tmp/"样片审计.json"
        result=export(install,install/"assets/comparison/dual-pad",example,demo=True,fps=60,
                      report=evidence,progress=insert_file)
        assert poster.read_bytes()==owned and example.is_file() and evidence.is_file()
        assert result["delivery"]==json.loads(evidence.read_bytes())["delivery"]
        assert "末帧图未写入" in result["delivery"]["warnings"][0]
    return {"movie_collision":"kept other file; nonzero exit; no report",
            "report_collision":"kept other file; success with movie path and warning",
            "poster_collision":"kept other file; movie and report saved with warning"}


def verify(real, old, output):
    output.mkdir(exist_ok=True,parents=True)
    with TemporaryDirectory(prefix="双沙盒影片边界-") as tmp:
        tmp=Path(tmp)
        # Retain only the representative, decoded movies in the requested evidence directory.
        a=call(real,output/"完整原日志.mp4","--report",output/"完整原日志.json")
        b=call(old/"paired.csv",output/"历史CSV.mp4","--report",output/"历史CSV.json")
        assert a["verification"]=="两端原始日志已核验" and a["raw_vs_csv_max_error_deg"]<1e-9
        assert b["verification"]=="仅 CSV；原始日志与设备映射未核验" and b["raw_vs_csv_max_error_deg"] is None
        assert a["session"]!=b["session"] and not any(b["receivers"].values())
        for check in (a,b):
            assert check["first"]["frame"]<check["last"]["frame"] and check["shown_frames"]<=check["common_frames"]
        raw=tmp/"固定边界"
        raw.mkdir()
        edge_data(raw,real)
        mult=call(raw,tmp/"不应生成.mp4",succeeds=False)
        assert "--session" in mult
        neutral=call(raw,tmp/"静止.mp4","--session","全中立","--speed",16,"--fps",5)
        assert neutral["first_enable_source_s"] is None and neutral["enabled"]==0 and neutral["decoded_frames"]==114
        assert neutral["source_gaps"]==2 and neutral["missing_sequence_numbers"]==151
        moving=call(raw,tmp/"起步.mp4","--session","起步已使能","--fps",30,"--speed",.5)
        assert moving["first"]["enable"] and moving["first_enable_source_s"]==0 and moving["source_gaps"]==1
        assert [mapping_label(moving["receivers"][s]) for s in ("2d","3d")]==["RX→J2反向","RX→J2正向"]
        # Partial raw records remain accountable. An existing bad log must never downgrade to CSV-only.
        (raw/"2d.jsonl").unlink()
        _,_,_,heads,error=verified_rows(raw,"起步已使能")
        assert heads["2d"] is None and heads["3d"]["unit"]=="deg" and error==0
        right=raw/"3d.jsonl"
        lines=right.read_text("utf8").splitlines()
        bad=json.loads(lines[4])
        bad["joints"]["J1"][1]+=20
        lines[4]=json.dumps(bad,ensure_ascii=False)
        right.write_text("\n".join(lines)+"\n",encoding="utf8")
        conflict=call(raw,tmp/"拒绝矛盾.mp4","--session","起步已使能",succeeds=False)
        assert "与 CSV 不符" in conflict, conflict
        cancel=tmp/"取消"
        cancel.touch()
        assert "取消" in call(real,tmp/"取消.mp4","--cancel-file",cancel,succeeds=False)
        path=output/"完整原日志.mp4"
        before=digest(path)
        proc=subprocess.run([sys.executable,"-B","-X","utf8",str(SCRIPT),"--record",str(real),"--output",str(path)],
                            capture_output=True,encoding="utf8",timeout=30)
        assert proc.returncode and "已存在" in proc.stderr and digest(path)==before
        return dict(complete=dict(frames=a["common_frames"],video_frames=a["decoded_frames"],session=a["session"]),
                    csv_only=dict(frames=b["common_frames"],video_frames=b["decoded_frames"],session=b["session"]),
                    explicit_session=True,long_neutral_decoded_frames=neutral["decoded_frames"],
                    already_enabled=True,swapped_raw_units=True,changed_binding="RX→J2",partial_log=True,
                    exact_existing_raw_mismatch_rejected=True,existing_mp4_preserved=True,cancel_before_publish=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("real","csv_only","output"):
        parser.add_argument(name,type=Path)
    parser.add_argument("--races-only",action="store_true")
    args=parser.parse_args()
    if args.races_only:
        data=race_checks(args.real.resolve())
        filename="输出竞态核验.json"
    else:
        data=verify(args.real.resolve(),args.csv_only.resolve(),args.output.resolve())
        filename="验收.json"
    (args.output/filename).write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(data,ensure_ascii=True))
