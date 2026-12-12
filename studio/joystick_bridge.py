"""将本机 GLFW 的标准手柄或显式映射的摇杆输入发布给 ArmStudio 沙盒。"""
import argparse
from dataclasses import dataclass
import json
from math import isfinite
from pathlib import Path
from queue import Empty, Queue
import sys
from threading import Thread
from time import monotonic, monotonic_ns, sleep
from uuid import uuid4

from .gamepad_exchange import AXES, Publisher, snapshot_time_ns
from .joystick_calibration import rule


class DeviceLost(ValueError):
    pass


@dataclass
class Reading:
    axes: list
    buttons: list
    standard_axes: list | None = None
    standard_buttons: list | None = None


def _text(value):
    return value.decode("utf8", errors="replace") if isinstance(value,bytes) else str(value or "")


class NativeDevices:
    """所有 GLFW 函数均由本子进程的主线程调用，无需创建窗口或进行渲染。"""
    def __init__(self):
        import glfw
        self.g=glfw
        self.ids={}
        if not glfw.init():
            raise RuntimeError("GLFW 初始化失败，无法枚举本机输入设备")
        self.callback=lambda jid,event:self.ids.pop(jid,None)
        glfw.set_joystick_callback(self.callback)

    def poll(self):
        self.g.poll_events()

    def identity(self,jid):
        g=self.g
        if not g.joystick_present(jid):
            self.ids.pop(jid,None)
            return None
        name=_text(g.get_joystick_name(jid))
        guid=_text(g.get_joystick_guid(jid))
        old=self.ids.get(jid)
        if old is None or old[:2]!=(guid,name):
            old=(guid,name,uuid4().hex)
            self.ids[jid]=old
        return old

    def scan(self):
        g=self.g
        devices=[]
        for jid in range(g.JOYSTICK_LAST+1):
            identity=self.identity(jid)
            if identity:
                guid,name,token=identity
                standard=bool(g.joystick_is_gamepad(jid))
                devices.append(dict(id=jid,name=name,guid=guid,token=token,standard=standard,
                      gamepad_name=_text(g.get_gamepad_name(jid)) if standard else "",
                      axes=g.get_joystick_axes(jid)[1],buttons=g.get_joystick_buttons(jid)[1]))
        return devices

    def read(self,info):
        jid=info["id"]
        identity=self.identity(jid)
        if identity is None or identity[2]!=info["token"]:
            raise DeviceLost("所选设备已断开或连接实例已变化，请重新选择设备")
        g=self.g
        pointer,count=g.get_joystick_axes(jid)
        axes=[float(pointer[i]) for i in range(count)]
        pointer,count=g.get_joystick_buttons(jid)
        buttons=[bool(pointer[i]) for i in range(count)]
        standard=g.get_gamepad_state(jid) if g.joystick_is_gamepad(jid) else None
        if self.identity(jid)!=identity:
            raise DeviceLost("采样过程中设备已断开")
        return Reading(axes,buttons,standard.axes if standard else None,standard.buttons if standard else None)

    def close(self):
        self.g.set_joystick_callback(None)
        self.g.terminate()


def _axis(values,i):
    if type(i) is not int or not 0<=i<len(values):
        raise ValueError("原始轴索引无效或所选轴已消失")
    v=values[i]
    if type(v) not in (int,float) or not isfinite(v) or not -1<=v<=1:
        raise ValueError("设备轴没有提供 [-1,1] 范围内的有限读数")
    return float(v)


def _button(values,i):
    if type(i) is not int or not 0<=i<len(values) or values[i] not in (0,1):
        raise ValueError("使能按钮索引无效或按钮不可读")
    return bool(values[i])


def check_calibrated_layout(config,device,sample):
    if not isinstance(config,dict) or not isinstance(config.get("axes"),dict):
        return
    if any(isinstance(item,dict) and "calibration" in item for item in config["axes"].values()):
        if (not device["guid"] or config.get("device_guid")!=device["guid"]
                or config.get("layout")!=[len(sample.axes),len(sample.buttons)]):
            raise ValueError("标定与当前设备 GUID 或原始轴/按钮数量不匹配")


def device_mapping(path,device):
    mapping=json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if isinstance(mapping,dict) and "axes" in mapping:
        return mapping
    if not isinstance(mapping,dict) or not device["guid"] or device["guid"] not in mapping:
        raise ValueError("映射库中没有当前设备的 GUID")
    return mapping[device["guid"]]


def mapped(sample,mode,config):
    if mode=="standard":
        a,b=sample.standard_axes,sample.standard_buttons
        if a is None or b is None:
            raise ValueError("GLFW 没有此设备的标准手柄映射，请观察原始轴与按钮后明确绑定")
        # GLFW 两个纵轴向下为正；交换协议沿用 XInput 的向上为正。
        lx,ly,rx,ry,lt,rt=(_axis(a,i) for i in range(6))
        return dict(zip(AXES,(lx,-ly,rx,-ry,(rt-lt)/2))),_button(b,4)
    if mode!="raw" or not isinstance(config,dict):
        raise ValueError("请选择标准手柄或提供原始摇杆映射")
    axes=config.get("axes")
    if not isinstance(axes,dict) or not axes or not axes.keys()<=set(AXES):
        raise ValueError("原始摇杆至少需显式绑定一个协议轴")
    enable=_button(sample.buttons,config.get("enable_button"))
    result=dict.fromkeys(AXES,0.)
    for key,item in axes.items():
        if not isinstance(item,dict) or type(item.get("invert",False)) is not bool:
            raise ValueError("轴映射须包含 index 和可选的布尔 invert")
        x=_axis(sample.axes,item.get("index"))
        if "calibration" in item:
            x=rule(item["calibration"]).value(x)
        result[key]=-x if item.get("invert",False) else x
    return result,enable


class Bridge:
    def __init__(self,backend,emit,publisher=Publisher):
        self.backend,self.emit,self.publisher=backend,emit,publisher
        self.devices=[]
        self.selected=self.writer=self.mode=self.mapping=None
        self.released=False
        self.next_list=self.next_preview=0.

    def status(self,message):
        d=self.selected or {}
        self.emit(dict(type="status",state="publishing" if self.writer else "monitor" if self.selected else "idle",
                       message=message,id=d.get("id"),token=d.get("token"),path=str(self.writer.path) if self.writer else None))

    def refresh(self,force=False):
        current=self.backend.scan()
        changed=current!=self.devices
        self.devices=current
        if changed or force:
            self.emit(dict(type="devices",devices=current))
        if self.selected and not any(d["id"]==self.selected["id"] and d["token"]==self.selected["token"] for d in current):
            self.stop("设备已断开，请重新选择",disconnect=True)

    def stop(self,message="已停止发布",disconnect=False):
        writer=self.writer
        self.writer=self.mapping=self.mode=None
        self.released=False
        if disconnect:
            self.selected=None
        try:
            if writer:
                # Windows 部分 Python 版本的 monotonic_ns 只在约 15.6 ms 边界变化。
                # 结束帧也必须有真实且晚于前帧的时标。
                writer.publish({},False)
        except (OSError,ValueError) as exc:
            self.emit(dict(type="error",op="release",message=f"无法写入中立快照：{exc}"))
        finally:
            self.status(message)

    def command(self,data):
        if not isinstance(data,dict):
            raise ValueError("命令应为 JSON 对象")
        op=data.get("op")
        if op=="list":
            self.refresh(True)
        elif op=="monitor":
            self.stop("切换监看设备",disconnect=True)
            jid=data.get("id")
            if jid is None:
                return
            self.refresh()
            self.selected=next((d for d in self.devices if type(jid) is int and d["id"]==jid
                                and d["token"]==data.get("token")),None)
            if not self.selected:
                raise ValueError("设备已变化，请刷新并按当前连接标识重新选择")
            self.next_preview=0.
            self.status("已选设备，正在只读监看")
        elif op=="start":
            if self.writer:
                self.stop("已结束前一发布会话")
            if self.selected is None:
                raise ValueError("请先选择当前设备")
            path=data.get("path")
            if not isinstance(path,str) or not path.strip():
                raise ValueError("请提供本机专用快照文件路径")
            sample=self.backend.read(self.selected)
            mode,config=data.get("mode"),data.get("mapping")
            if mode=="raw":
                check_calibrated_layout(config,self.selected,sample)
            _,enable=mapped(sample,mode,config)
            writer=self.publisher(Path(path))
            writer.publish({},False)
            self.writer,self.mode,self.mapping=writer,mode,config
            self.released=not enable
            self.next_preview=0.
            self.status("正在发布；开始时已按住的使能按钮须先松开" if enable else "正在发布所选设备")
        elif op=="stop":
            self.stop()
        else:
            raise ValueError(f"未知命令 {op}")

    def tick(self,now=None):
        now=monotonic() if now is None else now
        self.backend.poll()
        if now>=self.next_list:
            self.refresh()
            self.next_list=now+.35
        if not self.selected:
            return
        try:
            sample=self.backend.read(self.selected)
            stamp=monotonic_ns()
            raw_axes=[_axis(sample.axes,i) for i in range(len(sample.axes))]
            raw_buttons=[_button(sample.buttons,i) for i in range(len(sample.buttons))]
            axes,enable=None,False
            if self.writer and self.mode=="raw":
                check_calibrated_layout(self.mapping,self.selected,sample)
            if self.writer or sample.standard_axes is not None:
                axes,enable=mapped(sample,self.mode if self.writer else "standard",self.mapping)
            if self.writer:
                if not enable:
                    self.released=True
                enable=enable and self.released
                if stamp>self.writer.sampled_at and snapshot_time_ns()>self.writer.stamp:
                    self.writer.publish(axes,enable,sampled_ns=stamp)
            if now>=self.next_preview:
                self.emit(dict(type="sample",id=self.selected["id"],token=self.selected["token"],
                        sampled_ns=stamp,
                        raw_axes=raw_axes,raw_buttons=raw_buttons,axes=axes,enable=enable,
                        publishing=bool(self.writer),seq=self.writer.seq if self.writer else None))
                self.next_preview=now+.1
        except DeviceLost as exc:
            self.stop(str(exc),disconnect=True)
            self.refresh(True)
        except (OSError,ValueError) as exc:
            # 若配置的物理通道失效，释放旧会话，不沿用上一份非零输入。
            self.stop(str(exc),disconnect=True)
            self.emit(dict(type="error",op="sample",message=str(exc)))


def serve(backend,stdin,stdout):
    def emit(row):
        print(json.dumps(row,ensure_ascii=False,allow_nan=False),file=stdout,flush=True)
    queue=Queue()
    def reader():
        try:
            for line in stdin:
                queue.put(line)
                try:
                    if json.loads(line).get("op")=="quit":
                        return
                except (ValueError,AttributeError,RecursionError):
                    pass
        except (OSError,UnicodeError):
            pass
        finally:
            queue.put(None)
    Thread(target=reader,daemon=True,name="bridge-stdin").start()
    bridge=Bridge(backend,emit)
    bridge.refresh(True)
    bridge.status("GLFW 设备桥已就绪")
    try:
        while True:
            try:
                line=queue.get(timeout=.018)
            except Empty:
                bridge.tick()
                continue
            if line is None:
                break
            op="command"
            try:
                data=json.loads(line)
                op=data.get("op","command") if isinstance(data,dict) else "command"
                if op=="quit":
                    break
                bridge.command(data)
            except (OSError,ValueError,TypeError,RecursionError) as exc:
                emit(dict(type="error",op=op,message=str(exc)))
            bridge.tick()
    finally:
        bridge.stop("已退出设备桥",disconnect=True)


def main():
    parser=argparse.ArgumentParser(description="独立读取本机 GLFW 摇杆并发布沙盒快照")
    group=parser.add_mutually_exclusive_group()
    group.add_argument("--worker",action="store_true",help="使用 UTF-8 JSONL 命令与设备助手通信")
    group.add_argument("--list",action="store_true",help="打印本机设备后退出")
    group.add_argument("--id",type=int,help="持续监看指定 GLFW 槽位")
    parser.add_argument("--output",type=Path,help="发布到专用快照文件")
    parser.add_argument("--mapping",type=Path,help="普通摇杆的显式映射 JSON；不指定时要求标准手柄")
    parser.add_argument("--seconds",type=float,help="指定监看或发布时长")
    args=parser.parse_args()
    if (args.seconds is not None and (not isfinite(args.seconds) or args.seconds<=0)
            or args.id is None and (args.output or args.mapping or args.seconds)):
        parser.error("时长须为有限正数，直接发布或监看须指定 --id")
    for stream in (sys.stdin,sys.stdout):
        if hasattr(stream,"reconfigure"):
            stream.reconfigure(encoding="utf8")
    backend=NativeDevices()
    try:
        if args.worker:
            serve(backend,sys.stdin,sys.stdout)
            return
        emit=lambda row: print(json.dumps(row,ensure_ascii=False,allow_nan=False),flush=True)
        bridge=Bridge(backend,emit)
        try:
            bridge.refresh(True)
            if args.id is None:
                return
            dev=next((d for d in bridge.devices if d["id"]==args.id),None)
            if not dev:
                parser.error("指定槽位当前没有设备")
            bridge.command(dict(op="monitor",id=args.id,token=dev["token"]))
            if args.output:
                config=device_mapping(args.mapping,dev) if args.mapping else None
                bridge.command(dict(op="start",path=str(args.output),mode="raw" if args.mapping else "standard",mapping=config))
            start=monotonic()
            while bridge.selected and (args.seconds is None or monotonic()-start<args.seconds):
                bridge.tick()
                sleep(.018)
        finally:
            if bridge.selected:
                bridge.stop("监看结束",disconnect=True)
    finally:
        backend.close()


if __name__=="__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError,ValueError,RuntimeError) as exc:
        print(json.dumps(dict(type="error",op="startup",message=str(exc)),ensure_ascii=False),flush=True)
        sys.exit(1)
