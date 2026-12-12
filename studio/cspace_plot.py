"""把构型采样或双路线对照 JSON 变成一张可离线拖动的双图，仅使用 Python 标准库。"""
import argparse
import json
from math import degrees,isfinite
from pathlib import Path


TEMPLATE=Path(__file__).resolve().parent/"assets/cspace_plot.html"


def _number(x):
    if type(x) not in (int,float):
        raise ValueError("姿态、坐标和进度须为有限数字")
    try:
        finite=isfinite(x)
    except OverflowError:
        finite=False
    if not finite:
        raise ValueError("姿态、坐标和进度须为有限数字")
    return x


def _pack(route, *, literal_progress=False):
    source=route.get("samples")
    if not isinstance(source,list):
        raise ValueError("缺少 samples 数组")
    total=route.get("total",len(source))
    if not literal_progress and (type(total) is not int or total<len(source)):
        raise ValueError("构型轨迹总点数无效")
    rows=[]
    for i,row in enumerate(source):
        if not isinstance(row,dict) or type(row.get("blocked")) is not bool:
            raise ValueError("采样需要关节、端面坐标和 blocked 布尔字段")
        q,xyz=row.get("q"),row.get("xyz")
        if not isinstance(q,(list,tuple)) or len(q)!=2 or not isinstance(xyz,(list,tuple)) or len(xyz)!=3:
            raise ValueError("每条采样需要两根关节和世界 XYZ")
        u=_number(row.get("u")) if literal_progress else i/max(1,total-1)
        if not 0<=u<=1 or rows and u<=rows[-1][0]:
            raise ValueError("路线进度须在 0 至 1 之间递增")
        values=[u,*[degrees(_number(x)) for x in q],*[_number(x)*1000. for x in xyz],row["blocked"]]
        if not all(isfinite(v) for v in values[:-1]):
            raise ValueError("转换后的角度或坐标超出数值范围")
        rows.append(values)
    failure=route.get("failure") or {}
    if not isinstance(failure,dict):
        raise ValueError("路线 failure 应为对象或 null")
    return dict(samples=rows,reason=str(failure.get("message") or ""),cancelled=bool(route.get("cancelled")))


def chart_data(report):
    if not isinstance(report,dict):
        raise ValueError("需要 ArmStudio 构型或路线 JSON")
    names=report.get("names")
    if not isinstance(names,(tuple,list)) or len(names)!=2 or any(not isinstance(n,str) or not n for n in names) or names[0]==names[1]:
        raise ValueError("需要两根不同的关节名称")
    fmt=report.get("format")
    if fmt=="armstudio.cspace/v1" and isinstance(report.get("line"),dict):
        paths=[dict(label="构型轨迹",**_pack(report["line"]))]
    elif fmt=="armstudio.path-correspondence/v1" and all(isinstance(report.get(k),dict) for k in ("joint","cartesian")):
        paths=[dict(label=label,**_pack(report[key],literal_progress=True))
               for key,label in (("joint","关节直线"),("cartesian","端面直线"))]
    else:
        raise ValueError("仅支持 armstudio.cspace/v1 和 armstudio.path-correspondence/v1")
    if not any(p["samples"] for p in paths):
        raise ValueError("没有可显示的实际采样")
    # SVG uses binary64 too. Validate that its padded coordinate frame is representable.
    for col in range(1,6):
        bounds=[(min(row[col] for row in p["samples"]),max(row[col] for row in p["samples"]))
                for p in paths if p["samples"]]
        lo,hi=min(pair[0] for pair in bounds),max(pair[1] for pair in bounds)
        if not isfinite((hi-lo)*2.5) or not isfinite(abs(lo)+abs(hi)):
            raise ValueError("采样的坐标范围超出离线图的显示精度")
    return dict(format="armstudio.offline-path-plot/v1",names=list(names),routes=paths)


def page_bytes(data,*,index=0):
    data=dict(data,index=max(0,min(int(index),max(len(route["samples"]) for route in data["routes"])-1)))
    # The embedded payload is inert JSON. Escape HTML delimiters even in user-supplied joint names.
    payload=json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":")).replace("&","\\u0026").replace("<","\\u003c").replace(">","\\u003e")
    return TEMPLATE.read_text("utf8").replace("<!--ARMSTUDIO_DATA-->",payload).encode("utf8")


def html_bytes(report,*,index=0):
    return page_bytes(chart_data(report),index=index)


def write_chart(report,path,*,index=0,overwrite=False):
    from .project import atomic_write
    path=Path(path).resolve()
    if path.suffix.lower()!=".html":
        raise ValueError("双图请存为独立的 .html 文件")
    atomic_write(path,html_bytes(report,index=index),overwrite=overwrite)
    return path


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("input",type=Path,help="导出的构型或双路线 JSON，或 tape --trace 产生的手柄试走 JSONL")
    p.add_argument("--axes",nargs=2,metavar=("轴1","轴2"),help="试走 JSONL 的两个转轴，默认选 J1、J2")
    p.add_argument("--output",type=Path,required=True,help="生成的新 .html 文件")
    a=p.parse_args(argv)
    try:
        with a.input.open(encoding="utf-8-sig") as file:
            if a.input.suffix.lower()==".jsonl":
                from .cspace_trial_plot import trial_data
                data=trial_data(file,a.axes)
            else:
                if a.axes:
                    raise ValueError("--axes 用于手柄试走 JSONL；构型 JSON 已包含两轴顺序")
                data=chart_data(json.load(file))
        if a.output.suffix.lower()!=".html":
            raise ValueError("双图请存为独立的 .html 文件")
        from .project import atomic_write
        path=a.output.resolve()
        atomic_write(path,page_bytes(data),overwrite=False)
        print(path)
    except (OSError,ValueError,OverflowError) as exc:
        p.exit(2,f"离线双图未生成 · {exc}\n")
    return 0


if __name__=="__main__":
    raise SystemExit(main())
