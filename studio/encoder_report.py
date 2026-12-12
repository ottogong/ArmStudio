"""不打开串口，从已录的编码器和仿真同拍观察中汇总角差，按主机时刻定位。"""
import argparse
from collections import Counter
import json
from math import isfinite
from pathlib import Path

from .board_feedback import AXES
from .encoder_history import export_csv,read


SAMPLE=Path(__file__).resolve().parents[1]/"assets/telemetry/encoder-observations.jsonl"


def observation(section,i):
    row=section.rows[i]
    return dict(row=i+1,host_elapsed_s=row.host,host_timestamp=row.utc,board_ms=row.board,age_s=row.age,
                simulation_time_s=row.sim,status=row.status,
                axes={name:dict(simulation_deg=axis.sim,observed_deg=axis.observed,delta_deg=axis.delta,
                                reason=axis.reason or None) for name,axis in zip(AXES,row.axes)})


def describe_history(path,*,at=None,csv_path=None,cancelled=None):
    """返回分段统计。at 可传 (从 1 开始的段号, 主机秒)，只选真实最近行。"""
    stop=cancelled if callable(cancelled) else getattr(cancelled,"is_set",None)
    if cancelled is not None and not callable(stop):
        raise TypeError("cancelled 须为 Event 或无参数的取消函数")
    sections=read(path,cancelled=stop or (lambda:False))
    result={"format":"armstudio.encoder-observations-report/v1","sections":[]}
    for n,s in enumerate(sections,1):
        axes={}
        for i,(name,(count,rms,peak)) in enumerate(zip(AXES,s.stats)):
            p=s.rows[peak] if peak is not None else None
            axes[name]=dict(valid=count,rms_deg=rms,peak=None if p is None else
                            dict(row=peak+1,host_elapsed_s=p.host,signed_delta_deg=p.axes[i].delta,
                                 absolute_delta_deg=abs(p.axes[i].delta)))
        result["sections"].append(dict(section=n,source=s.source,port=s.port,model_sha256=s.model,
            board_segment=s.board_segment,begins=s.begins,ends=s.ends,rows=len(s.rows),
            host_elapsed_s=[s.times[0],s.times[-1]],status_counts=dict(Counter(row.status for row in s.rows)),axes=axes))
    if at is not None:
        if (not isinstance(at,(tuple,list)) or len(at)!=2 or type(at[0]) is not int or
                not 1<=at[0]<=len(sections) or type(at[1]) not in (int,float) or not isfinite(at[1])):
            raise ValueError("定位需要有效的段号（从 1 开始）和有限的主机秒数")
        n,t=at
        section=sections[n-1]
        if not section.times[0]<=t<=section.times[-1]:
            raise ValueError(f"主机时刻不在第 {n} 段的观察范围 [{section.times[0]:g}, {section.times[-1]:g}] s")
        result["selected"]=dict(section=n,requested_host_s=t,**observation(section,section.nearest(t)))
    if csv_path is not None:
        result["exported_observations"]=export_csv(csv_path,sections,cancelled=stop or (lambda:False))
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file",type=Path,nargs="?",default=SAMPLE,help="已关闭的编码器 JSONL，缺省使用软件回环样例")
    parser.add_argument("--at",nargs=2,metavar=("段号","主机秒"),help="只选段内最近的一条真实观察")
    parser.add_argument("--csv",type=Path,help="将所有分段和两轴的原观察导出到新的 .csv 文件")
    args=parser.parse_args(argv)
    try:
        at=(int(args.at[0]),float(args.at[1])) if args.at else None
        report=describe_history(args.file,at=at,csv_path=args.csv)
        print(json.dumps(report,ensure_ascii=False,allow_nan=False,separators=(",",":")))
    except (ValueError,OSError) as exc:
        parser.exit(2,f"编码器记录未能读取 · {exc}\n")
    return 0


if __name__=="__main__":
    raise SystemExit(main())
