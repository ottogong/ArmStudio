"""Independent Windows processes, real SDL focus and exact shared source-frame comparisons."""
import csv
import ctypes as ct
from ctypes import wintypes as wt
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep

APP=Path(__file__).resolve().parents[1]
OLD=APP.parent/"状态机/block_sandbox"
sys.path.insert(0,str(APP/"tools"))
from compare_gamepads import records


def until(f,seconds=20):
    end=monotonic()+seconds
    while monotonic()<end:
        result=f()
        if result:
            return result
        sleep(.02)
    raise TimeoutError("等待联调接收端超时")


def foreground(pid):
    u=ct.WinDLL("user32",use_last_error=True)
    u.GetForegroundWindow.restype=wt.HWND
    u.GetWindowThreadProcessId.argtypes=[wt.HWND,ct.POINTER(wt.DWORD)]
    callback=ct.WINFUNCTYPE(wt.BOOL,wt.HWND,wt.LPARAM)
    handles=[]

    @callback
    def window(hwnd,_):
        proc=wt.DWORD()
        u.GetWindowThreadProcessId(hwnd,ct.byref(proc))
        if proc.value==pid and u.IsWindowVisible(hwnd):
            title=ct.create_unicode_buffer(150)
            u.GetWindowTextW(hwnd,title,len(title))
            if title.value=="Block Pushing Sandbox V0":
                handles.append(hwnd)
        return True

    u.EnumWindows(window,0)
    if not handles:
        return False
    hwnd=handles[0]
    tid=ct.windll.kernel32.GetCurrentThreadId()
    visible_thread=u.GetWindowThreadProcessId(u.GetForegroundWindow(),None)
    attached=visible_thread and visible_thread!=tid and u.AttachThreadInput(tid,visible_thread,True)
    try:
        u.SetForegroundWindow(wt.HWND(hwnd))
    finally:
        if attached:
            u.AttachThreadInput(tid,visible_thread,False)
    return u.GetForegroundWindow()==hwnd


def run_case(directory,source_change):
    cmd=[sys.executable,str(APP/"tools/compare_gamepads.py"),"--out",str(directory),"--seconds","16"]
    external=directory/"source.json"
    writer=None
    if source_change:
        cmd += ["--input",str(external)]
    with subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT) as proc:
        try:
            def opened():
                found=list(directory.glob("pad-*/2d.jsonl"))
                if found and found[0].stat().st_size:
                    return found[0]
            path=until(opened)
            with path.open(encoding="utf8") as f:
                pid=json.loads(f.readline())["pid"]
            until(lambda:foreground(pid),seconds=3)
            if source_change:
                # Source 1 starts neutral; source 2 starts with enable held and the opposite axes.
                code=("import sys,time;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
                      "from gamepad_exchange import Publisher;w=Publisher(sys.argv[2]);\n"
                      "for axes,e,n in [({},False,36),({'LX':.7,'LY':-.6},True,26),(None,None,0),({'LX':-1,'LY':1},True,46)]:\n"
                      " if axes is None: w=Publisher(w.path);continue\n"
                      " for i in range(n): w.publish(axes,e);time.sleep(.025)\n")
                writer=subprocess.Popen([sys.executable,"-I","-S","-c",code,str(APP/"studio"),str(external)])
            out=proc.communicate(timeout=25)[0]
            assert proc.returncode==0,out.decode(errors="replace")
        finally:
            if proc.poll() is None:
                for run in directory.glob("pad-*"):
                    (run/"STOP").touch()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.terminate()
            if writer:
                writer.wait(timeout=5)
                assert writer.returncode==0
    folder=path.parent
    result=json.loads((folder/"summary.json").read_bytes())
    a,b=result["receivers"].values()
    assert a["header"]["pid"]!=b["header"]["pid"] and a["header"]["unit"]=="deg" and b["header"]["unit"]=="rad"
    assert result["common_active_frames"]>=4 and len(result["source_sessions"])==1 and result["conflicting_frames"]==0,result
    assert not a["dropped"] and not b["dropped"]
    assert a["max_target_value_error_deg"]==0 and b["max_target_value_error_deg"]>.2
    reason="会话已切换" if source_change else "过期"
    for side in (a,b):
        end=side["final_target_value_deg"]
        assert end[1]>3. and end[3]<-2.,end
        assert any(reason in r for r in side["terminal_status"]),side["terminal_status"]
    with (folder/"paired.csv").open(encoding="utf-8-sig",newline="") as f:
        pairs=list(csv.DictReader(f))
    selected=[]
    for field,sign in (("LX",1),("LY",-1)):
        for r in reversed(pairs):
            if float(r[field])*sign>.4 and r["2d_phase"]==r["3d_phase"]=="active":
                selected.append(r)
                break
    assert len(selected)==2
    # Compare original bytes of a shared source frame captured in each receiver's own log.
    _,left,_=records(path)
    _,right,_=records(folder/"3d.jsonl")
    frames={r["source"]["seq"]:r["source"] for r in left if r["source"]}
    for row in right:
        src=row["source"]
        if src and src["seq"] in frames:
            assert src==frames[src["seq"]]
    result.update(paired_examples=selected,native_SDL_foreground_confirmed=True,
                  publisher="independent stdlib process" if source_change else "independent recorded keyboard playback",
                  pocket3_started=False)
    return result


if __name__=="__main__":
    with TemporaryDirectory(prefix="双沙盒 实测 ") as tmp:
        report={name:run_case(Path(tmp)/name,changed) for name,changed in (("replay",False),("source_change",True))}
    for name in ("gamepad_exchange.py","gamepad_trace.py"):
        original=(APP/"studio"/name).read_bytes()
        assert original==(OLD/name).read_bytes()
        report[name+"_sha256"]=hashlib.sha256(original).hexdigest()
    (APP/"evidence/gamepad-pair.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print({k:r["common_active_frames"] for k,r in report.items() if isinstance(r,dict)})
