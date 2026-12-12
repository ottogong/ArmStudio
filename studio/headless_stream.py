"""以 UTF-8 JSON Lines 连接一个本地双轴仿真进程。只在收到 step 时推进物理时间。"""
import argparse
from codecs import BOM_UTF8
import errno
import json
import math
import os
from pathlib import Path
import stat
import sys


FORMAT="armstudio.steps/v1"
MAX_LINE=64*1024
MAX_STEPS=10000
MAX_PROBES=256
OPERATIONS={"describe":(),"observe":(),"step":("count","target_rad"),"reset":(),"close":(),
            "probe":("q_rad","differential"),"probe_many":("poses_rad","differential")}


class RequestError(ValueError):
    pass


class _OutputClosed(Exception):
    """正在执行的标准管道请求已失去全部回复接收端。"""


def _linux_pipe_reader_gone(sink):
    if sys.platform != "linux" or sink is not getattr(sys.stdout, "buffer", None):
        return None
    import select
    try:
        fd = sink.fileno()
        if not stat.S_ISFIFO(os.fstat(fd).st_mode):
            return None
    except (AttributeError, OSError, ValueError):
        return None
    poller = select.poll()
    # On a Linux pipe's write end, POLLERR means that every read end has closed.
    # A full pipe with a slow reader and EOF on the opposite request pipe are both valid.
    poller.register(fd, 0)
    return lambda: any(mask & select.POLLERR for _, mask in poller.poll(0))


def unique(pairs):
    obj={}
    for name,value in pairs:
        if name in obj:
            raise RequestError(f"字段重复：{name}")
        obj[name]=value
    return obj


def reject_constant(value):
    raise RequestError(f"JSON 不支持 {value}")


def integer(value):
    # JSON numbers have no separate integer token type in many client languages.
    return type(value) is int or (type(value) is float and math.isfinite(value) and value.is_integer())


def read_requests(stream):
    first=True
    while True:
        line=stream.readline(MAX_LINE+1)
        if not line:
            return
        at_start,first=first,False
        if len(line)>MAX_LINE:
            while line and not line.endswith(b"\n"):
                line=stream.readline(MAX_LINE+1)
            yield None,"每条请求连同换行最多 65536 字节"
            continue
        if not line.endswith(b"\n"):
            yield None,"输入在行末 LF 前已关闭，最后一条请求未执行"
            return
        try:
            if at_start:
                line=line.removeprefix(BOM_UTF8)
            obj=json.loads(line.decode("utf-8"),object_pairs_hook=unique,parse_constant=reject_constant)
        except (ValueError,RecursionError) as exc:
            yield None,"JSON 无效 · "+str(exc)
            continue
        yield obj,None


def write_reply(sink, data):
    try:
        sink.write(data)
        sink.flush()
        return True
    except OSError as exc:
        # The Windows CRT can return EINVAL when writing to a closed anonymous
        # pipe. Preserve the error for regular files and other invalid writes.
        disconnected=isinstance(exc,BrokenPipeError)
        if not disconnected and os.name=="nt" and exc.errno==errno.EINVAL:
            try:
                disconnected=stat.S_ISFIFO(os.fstat(sink.fileno()).st_mode)
            except (AttributeError,OSError,ValueError):
                pass
        if not disconnected:
            raise
        if sink is getattr(sys.stdout,"buffer",None):
            # A small reply may still be buffered after a failed flush. Avoid
            # retrying it on the dead pipe when CPython finalizes stdout.
            with open(os.devnull,"wb") as null:
                os.dup2(null.fileno(),sink.fileno())
        return False


class StepServer:
    def __init__(self,arm,*,reader_gone=None):
        from .configuration_space import default_axes
        self.arm=arm
        self._reader_gone=reader_gone
        self.names=default_axes(arm.engine)
        if len(self.names)!=2:
            raise ValueError("请选择末端运动链有两个主动转轴的工程")
        axes=arm.engine._joints
        self.limits={n:(axes[n].minimum,axes[n].maximum) for n in self.names}
        if not all(math.isfinite(x) and math.isfinite(y) and x<y for x,y in self.limits.values()):
            raise ValueError("双轴模拟流需要有限且非零的转轴限位")
        self.step_index=0
        self.start_time=float(arm.engine.data.time)
        self._geometry=None
        # For a plain two-hinge model, the probe explicitly sets every qpos and the
        # world geometry is static. A step may move other objects in any richer model.
        model=arm.engine.model
        self._static_world=model.nq==2 and model.neq==0 and model.nmocap==0 and model.nplugin==0

    def observe(self):
        state=self.arm.state()
        return dict(step_index=self.step_index,time_s=state["time"],
                    q_rad={n:state["joints"][n]["value"] for n in self.names},
                    target_rad={n:state["joints"][n]["target"] for n in self.names},
                    dq_rad_s={n:state["joints"][n]["velocity"] for n in self.names},
                    tip_world_m=state["tip"]["pos"],contacts=state["contacts"])

    def probe(self,obj):
        from .headless import freeze
        differential=obj.get("differential",False)
        if type(differential) is not bool:
            raise RequestError("differential 须为布尔值")
        engine=self.arm.engine
        if "q_rad" in obj:
            q=obj["q_rad"]
            if not isinstance(q,dict) or q.keys()!=self.limits.keys():
                raise RequestError("q_rad 须同时给出当前两根转轴 · "+"、".join(self.names))
        else:
            q={n:float(engine.data.qpos[engine._joints[n].q]) for n in self.names}
            for name,value in q.items():
                low,high=self.limits[name]
                if not low<=value<=high:
                    raise RequestError(f"当前反馈 {name}={value!r} rad 超出试算范围 [{low:g}, {high:g}] rad。"
                                       "用 observe 读取实际轴角和末端，或用 q_rad 指定范围内的候选角。")
        try:
            if self._geometry is None:
                self._geometry=freeze(self.arm,self.names)
            point=self._geometry.point(q)
            mapping=None
            if differential:
                full=self._geometry.local_mapping(q)
                mapping={k:full[k] for k in ("tangent_mm_per_deg","singular_values_mm_per_deg",
                        "rank_tolerance_mm_per_deg","rank","plane_normal_world","plane_invertible","condition","posture")}
        except ValueError as exc:
            raise RequestError(str(exc)) from exc
        contacts=[dict(kind=c["kind"],pair=c["pair"],distance_m=c["distance"],point_world_m=c["pos"])
                  for c in point["contacts"]]
        return dict(step_index=self.step_index,time_s=float(engine.data.time),q_rad=dict(zip(self.names,point["q"])),
                    joint_unit="rad",world_unit="m",tip_world_m=point["xyz"],blocked=point["blocked"],
                    contacts=contacts,follower_limit=point["follower_limit"] or None,differential=mapping)

    def dispatch(self,obj):
        op=obj.get("op")
        allowed=OPERATIONS
        if not isinstance(op,str) or op not in allowed:
            raise RequestError("未知操作，可用操作为 "+", ".join(allowed))
        extra=set(obj)-{"id","op",*allowed[op]}
        if extra:
            raise RequestError("无法识别的字段："+", ".join(sorted(extra)))
        if op=="describe":
            return dict(format=FORMAT,axes=self.names,limits_rad=self.limits,dt_s=self.arm.dt,
                        max_steps_per_request=MAX_STEPS,max_request_bytes=MAX_LINE,
                        world_unit="m",joint_unit="rad",time_unit="s",render=False,
                        opened_at_time_s=self.start_time,operations=list(allowed),max_probes_per_request=MAX_PROBES)
        if op=="close":
            return dict(closed=True)
        if op=="probe":
            return self.probe(obj)
        if op=="probe_many":
            poses=obj.get("poses_rad")
            if not isinstance(poses,list) or not 1<=len(poses)<=MAX_PROBES:
                raise RequestError(f"poses_rad 须含 1 至 {MAX_PROBES} 组候选关节角")
            differential=obj.get("differential",False)
            if type(differential) is not bool:
                raise RequestError("differential 须为布尔值")
            points=[]
            for i,q in enumerate(poses):
                try:
                    points.append(self.probe(dict(q_rad=q,differential=differential)))
                except RequestError as exc:
                    raise RequestError(f"poses_rad[{i}] · {exc}") from exc
            blocked=[i for i,p in enumerate(points) if p["blocked"]]
            return dict(step_index=self.step_index,time_s=float(self.arm.engine.data.time),samples=points,
                        blocked_count=len(blocked),first_blocked_index=blocked[0] if blocked else None)
        if op=="reset":
            self.arm.reset()
            self.step_index=0
            self._geometry=None
        if op=="step":
            count=obj.get("count")
            if not integer(count) or not 0<=count<=MAX_STEPS:
                raise RequestError(f"count 须为 0 至 {MAX_STEPS} 的整数")
            count=int(count)
            targets=obj.get("target_rad",{})
            if not isinstance(targets,dict) or any(n not in self.names for n in targets):
                raise RequestError("target_rad 必须是以当前转轴名为键的对象")
            checked={}
            from .transmission import canonical_target
            for n,value in targets.items():
                if type(value) not in (int,float):
                    raise RequestError(f"{n} 目标须用弧度数值表示")
                try:
                    value=canonical_target(self.arm.engine,n,float(value))
                except OverflowError:
                    raise RequestError(f"{n} 目标超出数值范围") from None
                lo,hi=self.limits[n]
                if not math.isfinite(value) or not lo<=value<=hi:
                    raise RequestError(f"{n} 目标超出限位 [{lo}, {hi}] rad")
                checked[n]=value
            # Validate the entire command before touching any joint.
            for n,value in checked.items():
                self.arm.set_target(n,value)
            if count and not self._static_world:
                self._geometry=None
            chunk = 32 if self._reader_gone is not None else max(1, count)
            for first in range(0, count, chunk):
                if self._reader_gone is not None and self._reader_gone():
                    raise _OutputClosed
                for _ in range(min(chunk, count-first)):
                    self.arm.step()
                    self.step_index+=1
        return self.observe()


def serve(arm,source,sink,*,checkpoint_out=None,reader_gone=None):
    server=StepServer(arm,reader_gone=reader_gone)
    for obj,error in read_requests(source):
        ident=None
        done=False
        exit_code=0
        try:
            if error:
                raise RequestError(error)
            if not isinstance(obj,dict):
                raise RequestError("请求必须是 JSON 对象")
            ident=obj.get("id")
            if ident is not None and type(ident) is not str and not integer(ident):
                ident=None
                raise RequestError("id 只接受整数、字符串或 null")
            result=server.dispatch(obj)
            done=obj["op"]=="close"
            reply=dict(id=ident,ok=True,result=result)
            if done and checkpoint_out is not None:
                from .headless import save_checkpoint
                try:
                    result["checkpoint"]=str(save_checkpoint(arm,checkpoint_out))
                except (OSError,ValueError) as exc:
                    reply=dict(id=ident,ok=False,error=dict(code="checkpoint_error",message=str(exc)))
                    exit_code=1
        except _OutputClosed:
            return 0
        except RequestError as exc:
            reply=dict(id=ident,ok=False,error=dict(code="invalid_request",message=str(exc)))
        except (RuntimeError,ValueError) as exc:
            reply=dict(id=ident,ok=False,error=dict(code="simulation_error",message=str(exc)))
            done=True
            exit_code=1
        packet=(json.dumps(reply,ensure_ascii=True,allow_nan=False,separators=(",",":"))+"\n").encode("ascii")
        if not write_reply(sink,packet):
            return exit_code
        if done:
            return exit_code
    return 0


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project",type=Path,nargs="?",help="包含两个主动转轴的工程目录或 project.json")
    parser.add_argument("--schema",choices=("request","reply"),help="导出 JSON Schema，无需工程或计算依赖")
    parser.add_argument("--from-checkpoint",type=Path,help="从桌面或其他计算进程保存的动力学现场开始")
    parser.add_argument("--checkpoint-out",type=Path,help="收到 close 时把完整现场保存到新文件，EOF 不保存")
    args=parser.parse_args(argv)
    if args.schema:
        if args.project or args.from_checkpoint or args.checkpoint_out:
            parser.error("--schema 单独使用，不打开工程")
        data=Path(__file__).with_name("contracts")/f"steps-v1-{args.schema}.schema.json"
        write_reply(sys.stdout.buffer,data.read_bytes())
        return 0
    if args.project is None:
        parser.error("请指定工程，或用 --schema 查看接口")
    os.environ["MUJOCO_GL"]="disable"
    os.environ["ARMSTUDIO_NO_RENDER"]="1"
    from .headless import open_project
    try:
        if args.checkpoint_out and args.checkpoint_out.exists():
            raise FileExistsError(f"目标已存在，请使用其他文件名 · {args.checkpoint_out}")
        with open_project(args.project,checkpoint=args.from_checkpoint) as arm:
            return serve(arm,sys.stdin.buffer,sys.stdout.buffer,checkpoint_out=args.checkpoint_out,
                         reader_gone=_linux_pipe_reader_gone(sys.stdout.buffer))
    except KeyboardInterrupt:
        return 130
    except (OSError,ValueError,RuntimeError) as exc:
        print(str(exc),file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
