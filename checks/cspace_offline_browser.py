"""用真实的 V2 采样生成单文件图，在独立的 headless 浏览器里操作游标、投影和播放。"""
import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path
from contextlib import contextmanager,ExitStack
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep
from urllib.request import urlopen

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.cspace_plot import chart_data,html_bytes,write_chart


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fixtures(tmp):
    from studio.cspace_cli import make_report
    from studio.example_workspace import copy_template
    from studio.headless import freeze,open_project
    from studio.path_correspondence import compare_paths
    from studio.scene import make_object
    p=copy_template(ROOT/"examples/V2_J1_J2",tmp/"临时原装裸臂")
    obstacle=make_object("arc_post","obstacle")
    theta=math.radians(10)
    obstacle.update(pos=[.30*math.cos(theta),-.15+.30*math.sin(theta)+.244,.12],size=[.008,.008,.08])
    p.data["scene"].append(obstacle)
    p.save()
    a,b=map(lambda x: list(map(math.radians,x)),([-35,80],[55,80]))
    with open_project(p.root) as s:
        f=freeze(s)
        dual=compare_paths(f,a,b,81)
        partial=compare_paths(f,[math.radians(-51),math.radians(150)],
                              [math.radians(117),math.radians(150)],81)
        single=make_report(f,a,b,samples=81)
        assert s.engine._renderer is None
    assert len(partial["cartesian"]["samples"])<81 and partial["cartesian"]["failure"]
    assert any(r["blocked"] for r in dual["joint"]["samples"])
    return dual,partial,single


def generator(tmp,dual,partial,single):
    import copy
    original=html_bytes(dual,index=40)
    assert b"<!--ARMSTUDIO_DATA-->" not in original
    renamed=copy.deepcopy(single)
    renamed["names"]=["J1 <肩> & \u0394","J2"]
    payload=html_bytes(renamed).decode()
    assert "<肩>" not in payload and r"\u003c肩\u003e" in payload
    for name,bad in (("空",dict(single,line={"samples":[]})),
                     ("重复",dict(single,names=["J1","J1"])),
                     ("非有限",dict(single,line={"samples":[dict(single["line"]["samples"][0],q=[math.inf,1])]})),
                     ("类型",dict(single,line={"samples":[dict(single["line"]["samples"][0],blocked=1)]})),
                     ("失败字段",dict(dual,joint=dict(dual["joint"],failure="x")))):
        try:
            html_bytes(bad)
        except ValueError:
            continue
        raise AssertionError(name)
    cut=copy.deepcopy(single)
    cut["line"]["samples"]=cut["line"]["samples"][:1]
    cut["line"]["cancelled"]=True
    out=write_chart(cut,tmp/"仅一点.html")
    assert chart_data(cut)["routes"][0]["samples"][0][0]==0
    try:
        write_chart(dual,out)
    except FileExistsError:
        assert out.read_bytes()==html_bytes(cut)
    else:
        raise AssertionError("已有文件被替换")
    path=tmp/"关节直线与端面直线.html"
    path.write_bytes(original)
    part=write_chart(partial,tmp/"只保留有效前段.html")
    src=tmp/"真实单线.json"
    src.write_text(json.dumps(single),encoding="utf8")
    out2=tmp/"未装 GUI 的计算进程.html"
    code="import sys;sys.path.insert(0,sys.argv.pop(1));from studio.cspace_plot import main;main();assert not any(k.split('.')[0] in ('numpy','mujoco','PyQt6','PySide6','OpenGL') for k in sys.modules)"
    proc=subprocess.run([sys.executable,"-B","-S","-X","utf8","-c",code,str(ROOT),str(src),"--output",str(out2)],
                        cwd=tmp,capture_output=True,timeout=45)
    assert proc.returncode==0 and out2.read_bytes()==html_bytes(single),proc.stderr.decode("utf8","replace")
    return path,part,out


def browser_path():
    cand=[os.environ.get("ARMSTUDIO_TEST_BROWSER"),shutil.which("msedge"),shutil.which("chromium"),
          shutil.which("google-chrome"),r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"]
    return next((str(Path(p).resolve()) for p in cand if p and Path(p).is_file()),None)


class Browser:
    def __init__(self,exe,tmp):
        self.profile=tmp/"浏览器专用测试资料"
        self.profile.mkdir()
        self.proc=subprocess.Popen([exe,"--headless","--disable-gpu","--no-first-run","--no-default-browser-check",
                    "--disable-background-networking","--disable-extensions","--disable-component-update",
                    "--disable-sync","--hide-scrollbars","--host-resolver-rules=MAP * ~NOTFOUND",
                    "--remote-debugging-address=127.0.0.1","--remote-debugging-port=0",
                    "--user-data-dir="+str(self.profile),"about:blank"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        self.n=0
        self.events=[]
        self.ws=None
        self.stack=ExitStack()

    def __enter__(self):
        from websockets.sync.client import connect
        try:
            for _ in range(300):
                try:
                    port=(self.profile/"DevToolsActivePort").read_text().splitlines()[0]
                    with urlopen("http://127.0.0.1:"+port+"/json/list",timeout=1) as f:
                        pages=json.load(f)
                    ws=next(p["webSocketDebuggerUrl"] for p in pages if p["type"]=="page")
                    break
                except (OSError,IndexError,StopIteration):
                    sleep(.05)
            else:
                raise RuntimeError("测试浏览器没有建立本地调试会话")
            self.ws=self.stack.enter_context(connect(ws,proxy=None,open_timeout=6,max_size=16*1024*1024))
            self.call("Page.enable")
            self.call("Network.enable")
            self.call("Runtime.enable")
            self.version=self.call("Browser.getVersion")["product"]
            return self
        except BaseException:
            self.__exit__(None,None,None)
            raise

    def call(self,method,**params):
        self.n+=1
        self.ws.send(json.dumps(dict(id=self.n,method=method,params=params)))
        while True:
            msg=json.loads(self.ws.recv(timeout=15))
            if "id" in msg and msg["id"]==self.n:
                if "error" in msg: raise RuntimeError(msg["error"])
                return msg["result"]
            self.events.append(msg)

    def js(self,script):
        r=self.call("Runtime.evaluate",expression=script,returnByValue=True,awaitPromise=True)
        assert "exceptionDetails" not in r,r
        return r["result"].get("value")

    def size(self,w,h):
        self.call("Emulation.setDeviceMetricsOverride",width=w,height=h,deviceScaleFactor=1,mobile=False)

    def open(self,path):
        self.call("Page.navigate",url=path.as_uri())
        for _ in range(100):
            if self.js("document.readyState==='complete' && document.querySelector('#readout tr')!==null"):
                return
            sleep(.03)
        raise AssertionError("浏览器未呈现实际采样")

    def key(self,key,vk):
        for kind in ("keyDown","keyUp"):
            self.call("Input.dispatchKeyEvent",type=kind,key=key,code=key,windowsVirtualKeyCode=vk,nativeVirtualKeyCode=vk)

    def __exit__(self,*exc):
        if self.ws:
            try:
                self.ws.send(json.dumps(dict(id=1000000,method="Browser.close")))
            except (OSError,RuntimeError):
                pass
            finally:
                self.stack.close()
        try:
            self.proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(timeout=10)


def exercise(b,dual,partial,single,shot):
    b.size(1140,835)
    b.open(dual)
    gap=b.js("el('gap').textContent")
    assert "123.76 mm" in gap and "50.0%" in b.js("el('position').textContent"),gap
    assert b.js("el('projection').value")== "XY"
    assert b.js("el('world').querySelectorAll('path')[1].getAttribute('d').length")>10
    assert b.js("el('angle').querySelector('path').getTotalLength()")>100
    # The actual SVG transformation maps the physical arc radius onto equal-unit axes.
    scale=b.js("""(()=>{const ps=el('world').querySelectorAll('path'),a=ps[0],c=ps[2];
    const L=a.getTotalLength(),s=a.getPointAtLength(0),m=a.getPointAtLength(L/2),e=a.getPointAtLength(L);
    return {length_ratio:L/c.getTotalLength(),mid_sag_ratio:Math.hypot(m.x-(s.x+e.x)/2,m.y-(s.y+e.y)/2)/Math.hypot(e.x-s.x,e.y-s.y)}})()""")
    assert abs(scale["length_ratio"]-math.pi/2/math.sqrt(2))<.003
    assert abs(scale["mid_sag_ratio"]-(math.sqrt(2)-1)/2)<.002
    if shot:
        shot.parent.mkdir(parents=True,exist_ok=True)
        shot.write_bytes(base64.b64decode(b.call("Page.captureScreenshot",format="png")["data"]))
    b.js("slider.focus()")
    b.key("ArrowRight",39)
    assert b.js("slider.value")=="41" and "51.2%" in b.js("slider.getAttribute('aria-valuetext')"),b.js("el('position').textContent")
    for val,axisend in (("XZ","Z (mm)"),("YZ","Z (mm)"),("XY","Y (mm)")):
        b.js("project.value='"+val+"'; project.dispatchEvent(new Event('change'))")
        assert b.js("Array.from(el('world').querySelectorAll('text')).at(-1).textContent")==axisend
    b.key("End",35)
    assert b.js("slider.value")=="80"
    b.js("play.click()")
    until=monotonic()+4
    while monotonic()<until and b.js("Number(slider.value)")==0:
        sleep(.04)
    idx=b.js("Number(slider.value)")
    assert 0<idx<80 and b.js("play.textContent")=="暂停",idx
    b.js("play.click()")
    held=b.js("slider.value")
    sleep(.12)
    assert b.js("play.textContent")=="播放" and b.js("slider.value")==held
    b.size(390,780)
    layout=b.js("""(()=>{const c=[...document.querySelectorAll('.card')].map(x=>x.getBoundingClientRect());
    return {stacked:c[1].top>=c[0].bottom,width:document.documentElement.scrollWidth,viewport:innerWidth};})()""")
    assert layout["stacked"] and layout["width"]<=layout["viewport"],layout
    b.open(partial)
    b.js("slider.focus()")
    b.key("End",35)
    missing=b.js("el('readout').lastElementChild.textContent")
    assert "没有有效构型" in missing and not b.js("el('gap').textContent")
    assert b.js("el('world').lastElementChild.getAttribute('visibility')")=="hidden"
    reason=b.js("el('notes').textContent")
    assert reason.strip()
    b.open(single)
    assert b.js("play.disabled && slider.disabled && el('readout').children.length===1")
    assert not b.js("el('gap').textContent")
    events=b.events
    errors=[e for e in events if e.get("method")=="Runtime.exceptionThrown"]
    urls=[e["params"]["request"]["url"] for e in events if e.get("method")=="Network.requestWillBeSent"]
    assert not errors and all(u.startswith(("file:","data:","about:")) for u in urls),(errors,urls)
    return dict(browser=b.version,midpoint=gap,projected_geometry=scale,keyboard_and_playback=True,
                pause_stable=True,projection_options=["XY","XZ","YZ"],mobile=layout,partial_last=missing,
                partial_reason=reason,one_sample_controls_disabled=True,external_page_requests=0,
                file_requests=len([u for u in urls if u.startswith("file:")]))


@contextmanager
def workspace():
    # Some Edge cache workers finish flushing after the browser process exited.
    folder=TemporaryDirectory(prefix="ArmStudio-plot-")
    try:
        yield Path(folder.name)
    finally:
        for attempt in range(40):
            try:
                folder.cleanup()
                break
            except OSError as exc:
                if attempt==39 or getattr(exc,"winerror",None) not in (5,32,145):
                    raise
                sleep(.20)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--report",type=Path)
    ap.add_argument("--sample",type=Path,help="写出真实双路线教学样例")
    ap.add_argument("--screenshot",type=Path)
    args=ap.parse_args()
    exe=browser_path()
    if exe is None: raise RuntimeError("此项验收需要 Chromium 或 Edge")
    with workspace() as tmp:
        dual,partial,single=fixtures(tmp)
        paths=generator(tmp,dual,partial,single)
        with Browser(exe,tmp) as b:
            checked=exercise(b,*paths,args.screenshot)
        checked.update(points={k:len(dual[k]["samples"]) for k in ("joint","cartesian")},
                       raw_blocked={k:sum(v["blocked"] for v in dual[k]["samples"]) for k in ("joint","cartesian")},
                       standalone_sha256=sha(paths[0].read_bytes()),stdlib_only_cli=True,hardware=False)
        if args.sample:
            args.sample.parent.mkdir(parents=True,exist_ok=True)
            args.sample.write_bytes(paths[0].read_bytes())
    txt=json.dumps(checked,ensure_ascii=False,indent=2)+"\n"
    if args.report: args.report.write_text(txt,encoding="utf8")
    print(txt)


if __name__=="__main__":
    main()
