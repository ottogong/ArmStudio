"""从正式 V2 手柄示例推进 633 步，在离线浏览器核对反馈和指令的实际差值。"""
import argparse
import io
import json
from math import degrees
from pathlib import Path
from shutil import copyfile
import subprocess
import sys

from cspace_offline_browser import ROOT,Browser,browser_path,sha,workspace
from studio.cspace_trial_plot import trial_data
from studio.cspace_plot import page_bytes


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sample",type=Path)
    ap.add_argument("--report",type=Path)
    args=ap.parse_args()
    with workspace() as folder:
        trace=folder/"输入操作的逐步反馈.jsonl"
        cmd=[sys.executable,"-B","-X","utf8",str(ROOT/"tools/compute_console.py")]
        run=subprocess.run([*cmd,"tape","--trace",str(trace)],cwd=folder,capture_output=True,timeout=90)
        assert run.returncode==0,run.stderr
        lines=trace.read_text("utf-8-sig").splitlines()
        rows=[json.loads(l) for l in lines[1:-1]]
        assert len(rows)==634
        with trace.open(encoding="utf-8-sig") as f: data=trial_data(f)
        payload=data["routes"][0]["samples"]
        for r,p in zip(rows,payload,strict=True):
            assert p[1:3]==[degrees(r["joints"][n]["feedback"]) for n in ("J1","J2")]
            assert p[3:6]==[x*1000 for x in r["tip"]["pos"]] and p[6] is None
            assert p[7:9]==[degrees(r["joints"][n]["target"]) for n in ("J1","J2")]
            assert p[9:]==[r["time_s"],r["phase"],r["step"],r["input_index"]]
        peak=max(range(len(rows)),key=lambda i:abs(payload[i][1]-payload[i][7]))
        lag=payload[peak][7]-payload[peak][1]
        assert abs(lag)>.3 and payload[peak][10]=="active"
        with trace.open(encoding="utf-8-sig") as f: swapped=trial_data(f,("J2","J1"))
        row=swapped["routes"][0]["samples"][peak]
        assert row[1:3]==payload[peak][2:0:-1] and row[7:9]==payload[peak][8:6:-1]
        assert row[3:7]==payload[peak][3:7]
        output=folder/"完整.html"
        strict=[sys.executable,"-B","-S","-X","utf8",str(ROOT/"tools/compute_console.py"),"chart"]
        cmd2=subprocess.run([*strict,trace,"--output",output],capture_output=True,cwd=folder,timeout=30)
        assert cmd2.returncode==0 and output.read_bytes()==page_bytes(data),cmd2.stderr
        # Make each failure independent, preserving the original trace and all existing output.
        invalid=folder/"残段.jsonl"
        errors={}
        missing_target=json.loads(lines[2])
        missing_target["joints"]["J1"]["target"]=None
        partial_target=trial_data(io.StringIO("\n".join([lines[0],lines[1],json.dumps(missing_target),*lines[3:]])))
        assert partial_target["routes"][0]["samples"][1][7] is None
        for label,records,extra in (("无结束",lines[:-1],[]),("中间少一拍",lines[:6]+lines[7:],[]),
            ("结束后多一拍",lines+lines[1:2],[]),("滑轴不可视为角度",
            [lines[0].replace('"J2":"rad"','"J2":"m"'),*lines[1:]],[]),("轴重名",lines,["--axes","J2","J2"])):
            invalid.write_text("\n".join(records)+"\n",encoding="utf8")
            dest=folder/(label+".html")
            p=subprocess.run([*strict,invalid,*extra,"--output",dest],capture_output=True,cwd=folder,timeout=20)
            assert p.returncode==2 and not dest.exists() and b"Traceback" not in p.stderr,(label,p.stderr)
            errors[label]=p.stderr.decode("utf8").strip()
        initial=folder/"游标在跟随差峰值.html"
        initial.write_bytes(page_bytes(data,index=peak))
        with Browser(browser_path(),folder) as b:
            b.size(1140,835)
            b.open(initial)
            assert "手柄试走" in b.js("document.title") and b.js("el('angle').querySelectorAll('path').length")==3
            assert "碰撞字段" in b.js("el('explanation').textContent") and "受阻" not in b.js("el('legend').textContent")
            assert "无目标端面记录" in b.js("el('readout').textContent") and "未测到阻挡" not in b.js("el('readout').textContent")
            actual=b.js("Array.from(el('readout').rows,r=>Array.from(r.cells,c=>c.textContent))")
            assert abs(float(actual[0][1])-payload[peak][1])<.00051 and abs(float(actual[1][1])-payload[peak][7])<.00051
            assert actual[0][-1]=="使能中" and "第 "+str(peak)+" 步" in b.js("el('gap').textContent")
            b.js("slider.focus()")
            b.key("End",35)
            assert b.js("el('readout').rows[0].cells[6].textContent")=="已释放" and "1.266000 s" in b.js("el('gap').textContent")
            b.key("Home",36)
            assert "已就绪" in b.js("el('readout').textContent") and "0.000000 s" in b.js("el('gap').textContent")
            version=b.version
        if args.sample: copyfile(initial,args.sample)
        result=dict(browser=version,sample_sha256=sha(initial.read_bytes()),source="键盘输入带，经原装 V2 仿真复算",
            real_hardware=False,simulated_steps=len(rows)-1,complete_rows_checked=len(rows),peak_j1_target_minus_feedback_deg=lag,
            peak_step=peak,peak_time_s=rows[peak]["time_s"],first_and_last_time_s=[payload[0][9],payload[-1][9]],
            reversed_axis_order=True,missing_target_preserved=True,no_inferred_world_target_or_collision=True,
            invalid_rejected=errors,no_external_browser_resources=True)
    text=json.dumps(result,ensure_ascii=False,indent=2)+"\n"
    if args.report: args.report.write_text(text,encoding="utf8")
    print(text)


if __name__=="__main__":
    main()
