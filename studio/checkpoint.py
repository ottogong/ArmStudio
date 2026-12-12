"""可迁移的 MuJoCo 动力学现场。读取成功后返回独立、暂停的 Session。"""
from base64 import b64decode, b64encode
from hashlib import sha256
import json
from math import floor, isfinite
from pathlib import Path

import mujoco as mj
import numpy as np

from .collision_planning import _fingerprint
from .project import atomic_write, local_file


FORMAT = "armstudio.checkpoint/v1"
INTEGRATION = mj.mjtState.mjSTATE_INTEGRATION
METER_FIELDS = ("previous_q", "work_positive", "work_negative", "limit_seconds",
                "peak_effort", "raw", "effort", "act_edge", "joint_edge")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _numbers(array):
    return b64encode(np.asarray(array, dtype="<f8").tobytes()).decode("ascii")


def _read_numbers(encoded, count):
    if not isinstance(encoded, str) or len(encoded) != 4*((8*count+2)//3):
        raise ValueError("快照内数值长度与模型不符")
    raw = b64decode(encoded, validate=True)
    numbers = np.frombuffer(raw, dtype="<f8")
    if numbers.shape != (count,) or not np.isfinite(numbers).all():
        raise ValueError("快照内存在无效的动力学数值")
    return numbers


def _finite(value):
    return type(value) in (float, int) and isfinite(value)


def _source_hash(engine):
    # Includes the resolved sensor sampling configuration and original asset bytes.
    digest = sha256()
    for name, content in sorted(engine._recording_files.items()):
        digest.update(_json(name))
        digest.update(sha256(content).digest())
    return digest.hexdigest()


def capture(session):
    engine = session.engine
    if session.status == "error" or engine._error:
        raise ValueError("请先排除仿真错误，再保存现场")
    m, d = engine.model, engine.data
    state = np.empty(mj.mj_stateSize(m, INTEGRATION))
    mj.mj_getState(m, d, state, INTEGRATION)
    meters = {name: {key: getattr(meter,key) for key in METER_FIELDS}
              for name,meter in engine._drive_meters.items()}
    payload = dict(mujoco=mj.__version__, model_sha256=_fingerprint(m).hex(), source_sha256=_source_hash(engine),
                   clock=session.clock, command_timestamp=session.command_timestamp, motion=session._motion,
                   integration=_numbers(state), contact_solution=_numbers(d.efc_force),
                   encoders=engine.sensors(), next_ticks=engine._encoders.next_tick, meters=meters,
                   trail=[p.tolist() for p in engine._trail], trail_time=engine._sample_time)
    return _json(dict(format=FORMAT, sha256=sha256(_json(payload)).hexdigest(), payload=payload))


def save(session, path):
    atomic_write(path, capture(session))


def starting_file(log, digest):
    if not isinstance(digest,str) or len(digest)!=64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("记录中的起点指纹无效")
    return Path(log).parent/"checkpoints"/(digest+".armstate")


def record_start(session, log):
    raw=capture(session)
    digest=sha256(raw).hexdigest()
    file=starting_file(log,digest)
    if not file.is_file() or file.stat().st_size!=len(raw) or file.read_bytes()!=raw:
        atomic_write(file,raw)
    return dict(sha256=digest,bytes=len(raw),time=session.clock)


def read_start(log, meta):
    file=starting_file(log,meta["sha256"])
    file=local_file(Path(log).parent,file.relative_to(Path(log).parent))
    if file.stat().st_size!=meta["bytes"]:
        raise ValueError("记录的起点附件长度不符")
    raw=file.read_bytes()
    if sha256(raw).hexdigest()!=meta["sha256"]:
        raise ValueError("记录的起点附件 SHA-256 不符")
    return raw


def _restore_motion(session, saved):
    if saved is None:
        session._motion = None
        return
    start, times, poses, driven = saved
    joints = session.engine._joints
    if not (_finite(start) and 0 <= start <= session.clock and isinstance(times,list) and len(times)>=2
            and all(map(_finite,times)) and times[0]==0 and all(a<b for a,b in zip(times,times[1:]))
            and session.clock < start+times[-1]+session.dt*1e-8 and len(poses)==len(times)
            and driven and isinstance(driven,list) and len(driven)==len(set(driven))
            and all(n in joints and joints[n].actuator is not None for n in driven)):
        raise ValueError("快照内轨迹时间或主动关节无效")
    for pose in poses:
        if set(pose)!=set(joints):
            raise ValueError("快照的轨迹关节与当前模型不符")
        for name,j in joints.items():
            value=pose[name]
            if j.actuator is None and value is None:
                continue
            if not _finite(value) or not j.minimum <= value <= j.maximum:
                raise ValueError(f"快照的轨迹目标超出 {name} 的范围")
    session._motion = (start,times,poses,driven)


def _restore_observers(engine, payload, clock):
    bank = engine._encoders
    values, ticks = payload["encoders"], payload["next_ticks"]
    if set(values)!=set(bank.readings) or len(ticks)!=len(bank.readers):
        raise ValueError("快照内的编码器与当前配置不符")
    for (config,_,unit),tick in zip(bank.readers,ticks):
        item=values[config["name"]]
        t=item["time"]
        if (not _finite(t) or not 0<=t<=clock or not _finite(item["value"]) or item["unit"]!=unit
                or any(item.get(key)!=value for key,value in config.items())
                or type(tick) is not int or tick!=1+floor(t*config["rate_hz"]+1e-10)):
            raise ValueError(f"快照内编码器采样无效：{config['name']}")
        if "bits" in config:
            raw=item["raw_count"]
            if type(raw) is not int or not 0<=raw<1<<config["bits"]:
                raise ValueError("绝对编码器码值无效")
    bank.readings,bank.next_tick = values,ticks
    if set(payload["meters"])!=set(engine._drive_meters):
        raise ValueError("快照内驱动器与当前配置不符")
    for name,meter in engine._drive_meters.items():
        values=payload["meters"][name]
        if (set(values)!=set(METER_FIELDS) or not all(_finite(values[k]) for k in METER_FIELDS[:-2])
                or any(values[k] not in (None,"lower","upper") for k in METER_FIELDS[-2:])):
            raise ValueError(f"快照内驱动计量无效：{name}")
        for key in METER_FIELDS:
            setattr(meter,key,values[key])
    trail=np.asarray(payload["trail"],dtype=float)
    sample_time=payload["trail_time"]
    if not (trail.ndim==2 and trail.shape[1]==3 and 1<=len(trail)<=engine._trail.maxlen
            and np.isfinite(trail).all() and _finite(sample_time) and 0<=sample_time<=clock):
        raise ValueError("快照内轨迹显示数据无效")
    engine._trail.clear()
    engine._trail.extend(trail)
    engine._sample_time=sample_time


def _load_into(session, p):
    engine=session.engine
    m,d=engine.model,engine.data
    if (p["mujoco"]!=mj.__version__ or p["model_sha256"]!=_fingerprint(m).hex()
            or p["source_sha256"]!=_source_hash(engine)):
        raise ValueError("现场快照与已加载的模型、场景、传感器或 MuJoCo 版本不一致")
    state=_read_numbers(p["integration"],mj.mj_stateSize(m,INTEGRATION))
    mj.mj_resetData(m,d)
    mj.mj_setState(m,d,state,INTEGRATION)
    if not _finite(p["clock"]) or p["clock"]!=float(d.time) or d.time<0:
        raise ValueError("快照内的物理时钟不一致")
    mj.mj_forward(m,d)
    engine._sync_pinions(d)
    # Forward reconstructs derived geometry. Restore the saved warmstart for the next real step.
    mj.mj_setState(m,d,state,INTEGRATION)
    d.efc_force[:]=_read_numbers(p["contact_solution"],len(d.efc_force))
    _restore_observers(engine,p,d.time)
    session.clock=p["clock"]
    session.command_timestamp=p["command_timestamp"]
    if session.command_timestamp is not None and not _finite(session.command_timestamp):
        raise ValueError("快照内的命令时戳无效")
    _restore_motion(session,p["motion"])
    session.status,session._error,engine._error="paused",None,None


def open_checkpoint(reference, path):
    """核对完整内容后创建暂停的副本。调用者决定是否切换过去，并负责关闭它。"""
    return restore_document(reference,json.loads(Path(path).read_bytes()),Path(path).name)


def restore_document(reference,doc,name):
    """从已解析的现场恢复独立副本，与 .armstate 文件使用相同校验。"""
    try:
        payload=doc["payload"]
        if doc["format"]!=FORMAT or doc["sha256"]!=sha256(_json(payload)).hexdigest():
            raise ValueError("现场快照格式或 SHA-256 校验失败")
        candidate=reference.fork()
        try:
            _load_into(candidate,payload)
            candidate.checkpoint_origin=dict(file=name,payload_sha256=doc["sha256"],time=candidate.clock)
            return candidate
        except BaseException:
            candidate.close()
            raise
    except (KeyError,TypeError,IndexError,OverflowError) as exc:
        raise ValueError("现场快照缺少有效字段或数值") from exc
