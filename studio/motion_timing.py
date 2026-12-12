"""逐段计算三次 smoothstep 驱动目标的解析速度和加速度界限。"""
import json
from math import ceil, isfinite, sqrt, ulp
from xml.etree import ElementTree as ET


URDF_SPEEDS = "armstudio_urdf_joint_velocity"


def fixed_steps(seconds, dt):
    """Count physical ticks from a duration, without subtracting two large clocks."""
    if seconds == 0:
        return 0
    ticks = seconds / dt
    if not isfinite(ticks):
        raise ValueError("指定时长超出可表示的物理步数")
    if ticks.is_integer():
        return max(1, int(ticks))
    # An exact tick duration can divide to the next representable float above
    # its integer. Preserve the existing 1e-12 tick tolerance for short plans.
    return max(1, ceil(ticks - max(1e-12, ulp(ticks))))


def validate_limits(limits,names):
    if not isinstance(limits,dict):
        raise ValueError("轨迹限制须按主动关节名称提供")
    for name,cap in limits.items():
        if name not in names:
            raise ValueError(f"限速关节 {name} 不是本模型主动轴")
        if not isinstance(cap,dict) or not cap or set(cap)-{"speed","acceleration"}:
            raise ValueError(f"{name} 需要 speed 或 acceleration 限制")
        for value in cap.values():
            try:
                ok = type(value) in (int,float) and value>0 and isfinite(value)
            except OverflowError:
                ok = False
            if not ok:
                raise ValueError(f"{name} 的速度和加速度上限须为有限正数")


def timed_segments(times,poses,limits,dt):
    """输入已校验的绝对到达时刻与完整目标；每段保留原时长或按物理步向上取整。"""
    tick = 0
    result = []
    for i in range(1,len(times)):
        original = times[i]-times[i-1]
        required, binding = original, ""
        for name, cap in limits.items():
            delta = abs(poses[i][name]-poses[i-1][name])
            if "speed" in cap:
                vtime = 1.5*delta/cap["speed"]
                if vtime > required:
                    required,binding=vtime,name+" 速度"
            if "acceleration" in cap:
                atime = sqrt(6*delta/cap["acceleration"])
                if atime > required:
                    required,binding=atime,name+" 加速度"
        count = fixed_steps(required,dt)
        tick += count
        try:
            end=tick*dt
        except OverflowError:
            raise ValueError("运动限制产生的到达时间过大") from None
        if not isfinite(end) or (result and end<=result[-1]["end"]):
            raise ValueError("运动限制产生的到达时间无效")
        result.append(dict(duration=count*dt,end=end,original=original,binding=binding))
    return result


def urdf_speed_hints(session):
    # Only the converter's explicitly named metadata is a speed. Generic MJCF user data is opaque.
    xml = session.engine._recording_files
    key = json.loads(xml["source/project.json"])["robot"]
    text = ET.fromstring(xml["source/"+key]).find(f"./custom/text[@name='{URDF_SPEEDS}']")
    if text is None:
        return {}
    values = json.loads(text.get("data","{}"))
    if not isinstance(values,dict):
        raise ValueError("模型的具名关节速度元数据无效")
    limits = {name:{"speed":value} for name,value in values.items()}
    names = {n for n,j in session.joints().items() if j["target"] is not None}
    validate_limits(limits,names)
    return values
