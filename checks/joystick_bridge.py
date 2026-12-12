"""注入可重复的设备读数验证真实发布文件；--fixture-worker 专供 UI 回归。"""
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic,sleep

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.gamepad_exchange import SnapshotReader
from studio.joystick_bridge import Bridge,DeviceLost,Reading,mapped,serve
from studio.project import atomic_write


class FixtureDevices:
    def __init__(self,path):
        self.path=Path(path)
        self.poll()

    def poll(self):
        try:
            self.rows=json.loads(self.path.read_text(encoding="utf-8-sig"))["devices"]
        except (OSError,ValueError,KeyError,TypeError):
            self.rows=[]

    def scan(self):
        return [dict(id=d["id"],token=d["token"],name=d["name"],guid=d["guid"],
                     standard=d.get("standard_axes") is not None,gamepad_name=d.get("gamepad_name",""),
                     axes=len(d.get("raw_axes",[])),buttons=len(d.get("raw_buttons",[]))) for d in self.rows]

    def read(self,selected):
        for d in self.rows:
            if d["id"]==selected["id"] and d["token"]==selected["token"]:
                return Reading(d.get("raw_axes",[]),d.get("raw_buttons",[]),
                               d.get("standard_axes"),d.get("standard_buttons"))
        raise DeviceLost("测试设备已拔出")


def inputs(path,devices):
    atomic_write(path,json.dumps(dict(devices=devices)).encode())


def raw_device():
    return dict(id=0,token="plug1",name="普通摇杆（注入）",guid="test-guid",raw_axes=[.7,-.85],
                raw_buttons=[False,False],standard_axes=None,standard_buttons=None)


def assertions(folder):
    path=folder/"state.json"
    snapshot=folder/"external.json"
    device=raw_device()
    device["raw_buttons"][1]=True
    inputs(path,[device])
    backend=FixtureDevices(path)
    events=[]
    bridge=Bridge(backend,events.append)
    bridge.command(dict(op="list"))
    bridge.command(dict(op="monitor",id=0,token="plug1"))
    bridge.tick()
    assert events[-1]["type"]=="sample" and events[-1]["axes"] is None
    assert not events[-1]["enable"] and not snapshot.exists()
    mapping=dict(enable_button=1,axes={"LX":{"index":1,"invert":True},"RY":{"index":0}})
    def start(mode,config=None):
        bridge.command(dict(op="start",path=str(snapshot),mode=mode,mapping=config))
    for mode,cfg in (("standard",None),("raw",{}),("raw",dict(mapping,enable_button=4)),
                     ("raw",dict(mapping,axes={"LX":{"index":3}}))):
        try:
            start(mode,cfg)
        except ValueError:
            pass
        else:
            raise AssertionError("未映射的设备或不存在的输入不得开始发布")
    assert not snapshot.exists()
    start("raw",mapping)
    reader=SnapshotReader(snapshot)
    assert not reader.read().enable
    bridge.tick()
    assert not reader.read().enable
    device["raw_buttons"][1]=False
    inputs(path,[device]);bridge.tick()
    device["raw_buttons"][1]=True
    inputs(path,[device]);sleep(.025);bridge.tick()
    active=reader.read()
    assert active.enable and active.axes=={"LX":.85,"LY":0,"RX":0,"RY":.7,"RT-LT":0}
    # 映射中声明的物理轴在采样中消失。只允许发布一帧中立释放。
    device["raw_axes"]=[.7]
    inputs(path,[device]);bridge.tick()
    final=reader.read()
    assert not final.enable and not any(final.axes.values()) and final.seq==active.seq+1
    stamp=snapshot.read_bytes()
    bridge.tick()
    assert snapshot.read_bytes()==stamp and bridge.writer is None
    # 重新插入同一型号也不可自动恢复原发布会话。
    original=raw_device()
    original["token"]="plug2"
    inputs(path,[]);bridge.tick()
    inputs(path,[original]);backend.poll()
    bridge.command(dict(op="list"))
    try:
        bridge.command(dict(op="monitor",id=0,token="plug1"))
    except ValueError:
        pass
    else:
        raise AssertionError("旧连接 token 被错误重用")
    bridge.command(dict(op="monitor",id=0,token="plug2"))
    start("raw",mapping)
    reader.begin()
    assert reader.read().session!=active.session
    inputs(path,[]);bridge.tick()
    assert bridge.selected is None and not reader.read().enable
    sleep(.27)
    try:
        reader.read()
    except ValueError as exc:
        assert "过期" in str(exc)
    else:
        raise AssertionError("停止的采集不能续租")
    pad=Reading([],[],[.8,-.7,-.25,.4,-1,.6],[0,0,0,0,1]+[0]*10)
    axes,hold=mapped(pad,"standard",None)
    assert hold and axes=={"LX":.8,"LY":.7,"RX":-.25,"RY":-.4,"RT-LT":.8}
    pad.standard_axes[-2:]=[1,-1]
    assert mapped(pad,"standard",None)[0]["RT-LT"]==-1
    pad.standard_buttons=None
    try:
        mapped(pad,"standard",None)
    except ValueError:
        pass
    else:
        raise AssertionError("缺少标准按钮不可使能")
    return dict(mapping=axes, raw_enabled_sample=active.axes, unconfigured_never_published=True,
                held_start_blocked_until_release=True, channel_loss_published_one_neutral=True,
                hotplug_reselect_required=True, interrupted_reader_expired=True)


def worker_case(folder):
    src=folder/"worker-input.json"
    sample_path=folder/"worker-output.json"
    device=raw_device()
    inputs(src,[device])
    proc=subprocess.Popen([sys.executable,"-u",__file__,"--fixture-worker",str(src)],
            cwd=ROOT,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding="utf8")
    queue=Queue()
    def consume():
        for line in proc.stdout:
            queue.put(json.loads(line))
    thread=Thread(target=consume,daemon=True)
    thread.start()
    def read(match):
        limit=monotonic()+4.
        while monotonic()<limit:
            from queue import Empty
            try:
                row=queue.get(timeout=.2)
            except Empty:
                continue
            if match(row):
                return row
        raise AssertionError("未收到指定的设备桥消息")
    def send(**fields):
        proc.stdin.write(json.dumps(fields)+"\n")
        proc.stdin.flush()
    try:
        assert read(lambda r:r["type"]=="devices")["devices"][0]["token"]=="plug1"
        send(op="monitor",id=0,token="plug1")
        read(lambda r:r["type"]=="sample" and not r["publishing"])
        send(op="start",mode="raw",path=str(sample_path),
             mapping=dict(enable_button=0,axes={"LY":{"index":0,"invert":True}}))
        read(lambda r:r["type"]=="status" and r["state"]=="publishing")
        device["raw_buttons"][0]=True
        inputs(src,[device])
        seen=read(lambda r:r["type"]=="sample" and r["publishing"] and r["enable"])
        snap=SnapshotReader(sample_path).read()
        assert snap.enable and snap.axes["LY"]==-.7 and seen["seq"]>=2
        send(op="stop")
        read(lambda r:r["type"]=="status" and r["state"]=="monitor")
        reader=SnapshotReader(sample_path)
        final=reader.read()
        assert not final.enable and not any(final.axes.values())
        unchanged=sample_path.read_bytes()
        sleep(.13)
        assert unchanged==sample_path.read_bytes()
        # EOF 在实际子进程中也需释放使用中的会话。
        device["raw_buttons"][0]=False
        inputs(src,[device])
        send(op="start",mode="raw",path=str(sample_path),mapping=dict(enable_button=0,axes={"LX":{"index":0}}))
        read(lambda r:r["type"]=="status" and r["state"]=="publishing")
        proc.stdin.close()
        proc.wait(timeout=4)
        assert proc.returncode==0,proc.stderr.read()
        ended=SnapshotReader(sample_path).read()
        assert not ended.enable and not any(ended.axes.values())
        return dict(actual_worker_process=True,observed_published_seq=snap.seq,stop_seq=final.seq,
                    not_republished_after_stop=True,eof_neutral=True)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        thread.join(.3)


def native():
    cmd=[sys.executable,"-u","-m","studio.joystick_bridge"]
    listed=subprocess.run(cmd+["--list"],cwd=ROOT,check=True,capture_output=True,encoding="utf8",timeout=8)
    devices=json.loads(listed.stdout)["devices"]
    run=subprocess.run(cmd+["--worker"],cwd=ROOT,check=True,capture_output=True,encoding="utf8",
            input='{"op":"list"}\n{"op":"quit"}\n',timeout=8)
    types=[json.loads(line)["type"] for line in run.stdout.splitlines()]
    assert types.count("devices")>=2 and types.count("status")>=2
    import glfw
    return dict(glfw_binding=glfw.__version__,native_library=glfw.get_version_string().decode(),
                observed_devices=devices,worker_message_types=types)


if __name__=="__main__":
    if len(sys.argv)==3 and sys.argv[1]=="--fixture-worker":
        sys.stdin.reconfigure(encoding="utf8")
        sys.stdout.reconfigure(encoding="utf8")
        serve(FixtureDevices(sys.argv[2]),sys.stdin,sys.stdout)
    else:
        with TemporaryDirectory() as tmp:
            report=dict(native=native(),injected=assertions(Path(tmp)),worker=worker_case(Path(tmp)))
        out=json.dumps(report,indent=2,ensure_ascii=False)
        (ROOT/"evidence/joystick-bridge.json").write_text(out+"\n",encoding="utf8")
        print(out)
