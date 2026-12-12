"""Register one board-clock segment to one simulation segment, using observed encoder timestamps."""
from bisect import bisect_left, bisect_right
import csv
from dataclasses import asdict, dataclass
from math import degrees, isfinite, sqrt
from pathlib import Path

from .encoder_pose import AXES, MAX_AGE, raw_reading


@dataclass
class Observation:
    board_s: float
    sim_s: float
    raw: int | None
    encoder_deg: float | None
    sim_deg: float | None
    error_deg: float | None
    sim_left_s: float | None
    sim_right_s: float | None
    gap_before: str
    reason: str


@dataclass
class Comparison:
    rows: list
    scale: float
    anchors: tuple
    outside: int
    valid: int
    rms_deg: float
    peak_deg: float
    board_gaps: int


def joint_series(segment, joint):
    if segment.clock!="simulation" or segment.joints().get(joint)!="hinge":
        raise ValueError("请选择仿真段中有角度反馈的具名转轴。")
    times, values = [], []
    for sample in segment.samples:
        t=sample["time"]
        if not isfinite(t) or (times and t<=times[-1]):
            raise ValueError("仿真时间不递增，请分别选择复位两侧的记录段。")
        item=sample["joints"].get(joint,{})
        low,high=item.get("minimum"),item.get("maximum")
        if all(type(v) in (int,float) and isfinite(v) for v in (low,high)) and degrees(high-low)>=360.-1e-8:
            raise ValueError("所选仿真关节的记录限位达到一圈或更多，单圈输出轴标定无法确定圈数。")
        q=item.get("value")
        times.append(t)
        values.append(degrees(q) if item.get("kind")=="hinge" and type(q) in (float,int) and isfinite(q) else None)
    valid=[q for q in values if q is not None]
    if valid and max(valid)-min(valid)>=360.-1e-8:
        raise ValueError("所选仿真段存在跨整圈的反馈，不能用单圈读数判定绝对角。")
    return times,values


def interpolate(times, values, t, gap):
    i=bisect_left(times,t)
    for k in (i,i-1):
        if 0<=k<len(times) and abs(times[k]-t)<=1e-9:
            return values[k],times[k],times[k],"" if values[k] is not None else "仿真反馈无效"
    if i==0 or i==len(times):
        return None,None,None,"仿真段外"
    left,right=times[i-1],times[i]
    if right-left>gap+1e-9:
        return None,left,right,"仿真采样缺口"
    if values[i-1] is None or values[i] is None:
        return None,left,right,"仿真反馈缺失"
    value=values[i-1]+(values[i]-values[i-1])*(t-left)/(right-left)
    return value,left,right,""


def compare(section, segment, axis, joint, calibration, limits, anchors, max_sim_gap=MAX_AGE):
    if axis not in AXES or calibration is None:
        raise ValueError("所选板载轴缺少已核对的零点和方向标定。")
    if not (len(limits)==2 and all(map(isfinite,limits)) and 0<limits[1]-limits[0]<360):
        raise ValueError("单圈编码器需要宽度不足 360° 的已知机械限位，否则存在圈数歧义。")
    calibration.validate(limits)
    if not isfinite(max_sim_gap) or max_sim_gap<=0:
        raise ValueError("仿真最大插值间隔须为正数。")
    if len(anchors) not in (1,2) or any(len(a)!=2 or not all(map(isfinite,a)) for a in anchors):
        raise ValueError("请明确登记一对或两对有限的板时钟和仿真时钟锚点。")
    times,values=joint_series(segment,joint)
    if not section.times or not times:
        raise ValueError("所选段缺少采样。")
    board_times=section.times
    if any(b<=a for a,b in zip(board_times,board_times[1:])):
        raise ValueError("板时钟回跳，请选择单一连接内的单调段。")
    for board_t,sim_t in anchors:
        idx=bisect_left(board_times,board_t-1e-8)
        if idx==len(board_times) or abs(board_times[idx]-board_t)>1e-8:
            raise ValueError("板时钟锚点须落在所选段的实际 RX 样本上。")
        raw,reason=raw_reading(section.rows[idx],axis)
        if raw is None or calibration.decode(raw,limits) is None:
            raise ValueError("板时钟锚点的角度无效。"+reason)
        _,_,_,reason=interpolate(times,values,sim_t,max_sim_gap)
        if reason:
            raise ValueError("仿真锚点没有可用反馈。"+reason)
    board_zero,sim_zero=anchors[0]
    scale=1.
    if len(anchors)==2:
        board_end,sim_end=anchors[1]
        if board_end<=board_zero or sim_end<=sim_zero:
            raise ValueError("第二对锚点须在两个时钟上均晚于第一对。")
        scale=(sim_end-sim_zero)/(board_end-board_zero)
    rows=[]
    outside=gaps=0
    errors=[]
    last_t=None
    last_sim=None
    sim_breaks=[times[i] for i in range(1,len(times)) if times[i]-times[i-1]>max_sim_gap+1e-9
                or values[i] is None or values[i-1] is None]
    for t,row in zip(board_times,section.rows):
        sim_t=sim_zero+(t-board_zero)*scale
        if (sim_t<times[0]-1e-9 or sim_t>times[-1]+1e-9 or
                (len(anchors)==2 and not board_zero-1e-9<=t<=board_end+1e-9)):
            outside+=1
            continue
        broken=last_t is not None and t-last_t>MAX_AGE+1e-9
        sim_broken=last_sim is not None and bisect_right(sim_breaks,last_sim+1e-9)<bisect_right(sim_breaks,sim_t+1e-9)
        last_t=t
        last_sim=sim_t
        gaps+=int(broken)
        raw,raw_reason=raw_reading(row,axis)
        encoder=calibration.decode(raw,limits) if raw is not None else None
        if raw is not None and encoder is None:
            raw_reason="单圈读数在关节限位中没有唯一解"
        q,l,r,sim_reason=interpolate(times,values,sim_t,max_sim_gap)
        reason="；".join(p for p in (raw_reason,sim_reason) if p)
        err=encoder-q if encoder is not None and q is not None else None
        if err is not None:
            errors.append(err)
        boundary="、".join(s for s,yes in (("板端断流",broken),("仿真采样间断",sim_broken)) if yes)
        rows.append(Observation(t,sim_t,raw,encoder,q,err,l,r,boundary,reason))
    if not errors:
        raise ValueError("共同观测范围内没有任何一对有效角度。")
    return Comparison(rows,scale,tuple(anchors),outside,len(errors),sqrt(sum(x*x for x in errors)/len(errors)),
                      max(map(abs,errors)),gaps)


def export_csv(path, result, metadata):
    columns=list(Observation.__dataclass_fields__)
    with Path(path).open("w",encoding="utf-8-sig",newline="") as out:
        writer=csv.DictWriter(out,fieldnames=[*metadata,"scale","board_anchor1_s","sim_anchor1_s",
                              "board_anchor2_s","sim_anchor2_s",*columns])
        writer.writeheader()
        a=result.anchors[0]
        b=result.anchors[1] if len(result.anchors)==2 else (None,None)
        for obs in result.rows:
            writer.writerow(dict(metadata,scale=result.scale,board_anchor1_s=a[0],sim_anchor1_s=a[1],
                                 board_anchor2_s=b[0],sim_anchor2_s=b[1],**asdict(obs)))
