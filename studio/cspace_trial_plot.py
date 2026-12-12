"""读取已完整结束的手柄仿真逐步记录。只使用原记录里的反馈、关节目标和世界端点。"""
import json
from math import degrees,isfinite

from .cspace_plot import _number


def trial_data(stream,axes=None):
    rows=[]
    names=end=header=None
    last_input=-1
    for lineno,line in enumerate(stream,1):
        if not line.strip():
            continue
        try:
            obj=json.loads(line)
            if not isinstance(obj,dict):
                raise ValueError("需要一条 JSON 对象")
            kind=obj.get("event")
            if end is not None:
                raise ValueError("结束记录后仍有其他数据")
            if header is None:
                if kind!="header" or obj.get("format")!="armstudio.gamepad-trial/v1":
                    raise ValueError("需要 tape --trace 写出的 armstudio.gamepad-trial/v1 JSONL")
                if obj.get("tip_position_unit")!="m":
                    raise ValueError("端面单位须为米")
                units=obj["joint_units"]
                if not isinstance(units,dict):
                    raise ValueError("缺少 joint_units")
                names=list(axes) if axes is not None else (["J1","J2"] if {"J1","J2"}<=units.keys()
                            else [k for k,v in units.items() if v=="rad"])
                if len(names)!=2 or names[0]==names[1] or any(units.get(n)!="rad" for n in names):
                    raise ValueError("请用 --axes 选择两个不同的、以弧度记录的转轴")
                dt=_number(obj["dt_s"])
                if dt<=0 or type(obj["take_frames"]) is not int or obj["take_frames"]<1:
                    raise ValueError("记录的步长或原输入帧数无效")
                header=obj
            elif kind=="sample":
                step=obj["step"]
                if type(step) is not int or step!=len(rows):
                    raise ValueError("仿真步缺失或重复")
                t=_number(obj["time_s"])
                if rows and t<=rows[-1][9]:
                    raise ValueError("仿真时刻应递增")
                phase=obj["phase"]
                idx=obj["input_index"]
                if phase not in ("neutral","ready","active","off") or type(idx) is not int or not last_input<=idx<header["take_frames"]:
                    raise ValueError("输入阶段或原始帧索引无效")
                joints=obj["joints"]
                xyz=obj["tip"]["pos"]
                if not isinstance(xyz,list) or len(xyz)!=3:
                    raise ValueError("缺少当拍端面世界 XYZ")
                q=[degrees(_number(joints[n]["feedback"])) for n in names]
                target=[degrees(_number(joints[n]["target"])) if joints[n].get("target") is not None else None for n in names]
                vals=[*q,*[_number(x)*1000 for x in xyz]]
                if not all(isfinite(x) for x in vals+target if x is not None):
                    raise ValueError("转换后的坐标超出显示范围")
                rows.append([0,*vals,None,*target,t,phase,step,idx])
                last_input=idx
            elif kind=="end":
                if not rows or type(obj.get("steps")) is not int or obj["steps"]!=len(rows)-1:
                    raise ValueError("结束步数与已有采样不符")
                if obj.get("outcome") not in ("end_of_tape","jog_released"):
                    raise ValueError("缺少最终输入带状态")
                end=obj
            else:
                raise ValueError("未知的试走记录类型")
        except (ValueError,TypeError,KeyError,OverflowError,IndexError) as exc:
            raise ValueError(f"第 {lineno} 行 · {exc}") from exc
    if not rows or end is None:
        raise ValueError("逐步记录未完整结束，保留输入，不生成图")
    start,stop=rows[0][9],rows[-1][9]
    for p in rows:
        p[0]=(p[9]-start)/(stop-start) if stop>start else 0.
    data=dict(format="armstudio.offline-path-plot/v1",mode="gamepad-trial",names=names,
              trace=dict(outcome=end["outcome"],reason=str(end.get("reason","")),dt_s=dt,
                         source=header.get("take_source"),start_s=start,end_s=stop),
              routes=[dict(label="仿真反馈",samples=rows,reason="",cancelled=False)])
    return data
