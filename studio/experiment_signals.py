"""用户程序按实际仿真时刻报告的测量与事件。"""
import csv
from io import StringIO
from math import isfinite
from numbers import Real

from .project import atomic_write


def label(text, *, empty=False):
    if not isinstance(text,str) or len(text)>160 or any(not c.isprintable() for c in text):
        raise ValueError("测量名称、单位和事件名须为不超过 160 字的单行文字")
    text=text.strip()
    if not text and not empty:
        raise ValueError("请填写测量或事件名称")
    return text


def measurement(name,value,unit):
    name,unit=label(name),label(unit,empty=True)
    if value is not None:
        if isinstance(value,bool) or not isinstance(value,Real):
            raise ValueError("测量值须为有限实数，缺测请传 None")
        try:
            value=float(value)
        except OverflowError as exc:
            raise ValueError("测量值超出浮点表示范围") from exc
        if not isfinite(value):
            raise ValueError("测量值须为有限实数，缺测请传 None")
    return name,value,unit


def add_sample(series,t,name,value,unit,ordinal):
    name,value,unit=measurement(name,value,unit)
    channel=series.setdefault(name,dict(unit=unit,samples=[]))
    if channel["unit"]!=unit:
        raise ValueError(f"{name} 的单位与该段先前的 {channel['unit']!r} 不同")
    channel["samples"].append((t,value,ordinal))


def export(path,segments):
    text=StringIO(newline="")
    writer=csv.writer(text)
    writer.writerow(("segment","sim_time_s","event","name","value","unit","available"))
    for i,segment in enumerate(segments,1):
        records=[]
        for name,channel in segment.measurements.items():
            records.extend((ordinal,t,"measurement",name,v,channel["unit"],v is not None)
                           for t,v,ordinal in channel["samples"])
        records.extend((ordinal,t,"marker",name,None,"","") for t,name,ordinal in segment.markers)
        for _,*row in sorted(records):
            writer.writerow((i,*row))
    atomic_write(path,text.getvalue().encode("utf-8-sig"))
