"""Independent Windows observer for this ArmStudio parent. Reads no input device."""
import ctypes as ct
from ctypes import wintypes as wt
from datetime import datetime
import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import sys
from threading import Thread
from time import monotonic, sleep


def observe(path, duration, timeout=400):
    if os.name!="nt" or not 4<=duration<=300 or not 100<=timeout<=1000:
        raise ValueError("窗口响应检查需要 Windows，时长须在 4 至 300 秒")
    parent=os.getppid()
    user=ct.WinDLL("user32",use_last_error=True)
    kernel=ct.WinDLL("kernel32",use_last_error=True)
    kernel.OpenProcess.argtypes=[wt.DWORD,wt.BOOL,wt.DWORD]
    kernel.OpenProcess.restype=wt.HANDLE
    kernel.WaitForSingleObject.argtypes=[wt.HANDLE,wt.DWORD]
    kernel.CloseHandle.argtypes=[wt.HANDLE]
    user.GetWindowThreadProcessId.argtypes=[wt.HWND,ct.POINTER(wt.DWORD)]
    user.IsIconic.argtypes=[wt.HWND]
    user.IsWindowVisible.argtypes=[wt.HWND]
    user.SendMessageTimeoutW.argtypes=[wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM,wt.UINT,wt.UINT,ct.POINTER(ct.c_size_t)]
    user.SendMessageTimeoutW.restype=ct.c_ssize_t
    proc=kernel.OpenProcess(0x100000,False,parent)
    if not proc:
        raise OSError("无法观察父进程")
    inbox=SimpleQueue()
    def reader():
        try:
            with os.fdopen(os.dup(0),"rb",buffering=0) as pipe:
                while True:
                    line=pipe.readline(4096)
                    if not line:
                        break
                    event=json.loads(line)
                    if isinstance(event,dict):
                        inbox.put(event)
        except (OSError,ValueError):
            pass
        inbox.put({"end":"input_closed"})
    thread=Thread(target=reader,name="ArmStudio diagnostic input",daemon=True)
    thread.start()
    start=monotonic()
    counts={key:{"probes":0,"timeouts":0,"max_ms":0.} for key in ("main","gamepad")}
    sample=0
    # Keep stop messages separate so closing the GUI during a probe doesn't
    # count its orderly shutdown as an unresponsive window.
    max_heartbeat=0.
    last=start
    latest=None
    reason=""
    try:
        with Path(path).open("x",encoding="utf8",buffering=1) as f:
            def write(event,**props):
                row=dict(event=event,elapsed_s=round(monotonic()-start,3),**props)
                f.write(json.dumps(row,ensure_ascii=False,allow_nan=False)+"\n")
            def drain():
                nonlocal latest,last
                while True:
                    try:
                        incoming=inbox.get_nowait()
                    except Empty:
                        return ""
                    if "end" in incoming:
                        return str(incoming["end"])[:40]
                    if "state" in incoming:
                        latest=incoming["state"]
                        last=min(monotonic(),float(latest["sent"]))
                    if incoming.get("session") in ("locked","unlocked"):
                        write("session",state=incoming["session"])
            write("start",format="armstudio.window-response/v1",started=datetime.now().astimezone().isoformat(),
                  duration_s=duration,probe_timeout_ms=timeout,window_scope="parent_only")
            while not reason:
                now=monotonic()
                reason=drain()
                if reason or now-start>=duration:
                    break
                if kernel.WaitForSingleObject(proc,0)==0:
                    reason="parent_exited"
                    break
                if latest:
                    sample+=1
                    delay=max(0.,now-last)
                    max_heartbeat=max(max_heartbeat,delay)
                    flags={k:latest.get(k) for k in ("source","control","sim","layout","step_s","seq","render_error","session_lock")}
                    probes={}
                    for name in ("main","gamepad"):
                        hwnd=int(latest.get(name,0))
                        pid=wt.DWORD()
                        if not hwnd or not user.GetWindowThreadProcessId(hwnd,ct.byref(pid)) or pid.value!=parent:
                            continue
                        value=ct.c_size_t()
                        before=monotonic()
                        ok=user.SendMessageTimeoutW(hwnd,0,0,0,0x0002|0x0001,timeout,ct.byref(value))
                        lag=round((monotonic()-before)*1000,2)
                        probes[name]=dict(responded=bool(ok),ms=lag,minimized=bool(user.IsIconic(hwnd)),
                                          visible=bool(user.IsWindowVisible(hwnd)))
                    reason=drain()
                    if reason in ("closing","project_changed"):
                        sample-=1
                        break
                    for name,value in probes.items():
                        c=counts[name]
                        c["probes"]+=1
                        c["timeouts"]+=not value["responded"]
                        c["max_ms"]=max(c["max_ms"],value["ms"])
                    write("sample",sample=sample,heartbeat_age_ms=round(delay*1000,1),**flags,windows=probes)
                sleep(.18)
            write("end",reason=reason or "duration",samples=sample,summary=counts,
                  max_heartbeat_age_ms=round(max_heartbeat*1000,1))
    finally:
        kernel.CloseHandle(proc)


if __name__=="__main__":
    observe(Path(sys.argv[1]),float(sys.argv[2]))
