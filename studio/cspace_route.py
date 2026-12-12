"""把构型折线和同一动力学现场带到另一个无渲染进程。文件不含可执行脚本。"""
from hashlib import sha256
from itertools import islice
import json
from math import isfinite
from pathlib import Path

FORMAT="armstudio.cspace-route/v1"


def _json(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode("utf8")


def _settings(body):
    if not isinstance(body,dict):
        raise ValueError("复算文件缺少路线数据")
    names=body.get("names")
    knots=body.get("knots_rad")
    count=body.get("samples_per_segment")
    from .waypoints import MAX_POINTS
    def finite_angle(value):
        try:
            return type(value) in (int,float) and isfinite(value)
        except OverflowError:
            return False
    if (not isinstance(names,list) or len(names)!=2 or any(not isinstance(n,str) or not n for n in names)
            or names[0]==names[1]):
        raise ValueError("复算文件需要两个不同的关节名")
    if (not isinstance(knots,list) or not 2<=len(knots)<=MAX_POINTS+1 or
            any(not isinstance(q,list) or len(q)!=2 or
                any(not finite_angle(v) for v in q) for q in knots)):
        raise ValueError("复算折线需要至少两个有效的双轴弧度坐标")
    if type(count) is not int or not 2<=count<=100000:
        raise ValueError("复算路线的每段采样数须为 2 至 100,000")
    if not isinstance(body.get("checkpoint"),dict):
        raise ValueError("复算文件缺少冻结的动力学现场")
    return body


def encode(session,names,knots,samples_per_segment):
    from .checkpoint import capture
    body=_settings(dict(names=list(names),knots_rad=[list(q) for q in knots],
                        samples_per_segment=samples_per_segment,checkpoint=json.loads(capture(session))))
    return _json(dict(format=FORMAT,sha256=sha256(_json(body)).hexdigest(),route=body))+b"\n"


def read(path):
    doc=json.loads(Path(path).read_bytes())
    if not isinstance(doc,dict) or doc.get("format")!=FORMAT:
        raise ValueError("请选择由双轴构型图导出的 .armroute 无渲染复算文件")
    body=_settings(doc.get("route"))
    if sha256(_json(body)).hexdigest()!=doc.get("sha256"):
        raise ValueError("无渲染路线的 SHA-256 校验失败")
    return body


def samples(space,knots,per_segment):
    if len(knots)<2:
        raise ValueError("构型折线至少需要两个姿态")
    if type(per_segment) is not int or per_segment<2 or 1+(len(knots)-1)*(per_segment-1)>100_000:
        raise ValueError("每段至少取两个点，整条构型折线最多取 100,000 个姿态")
    edges=[space.line_samples(a,b,per_segment) for a,b in zip(knots,knots[1:])]
    def points():
        for i,(_,rows) in enumerate(edges):
            yield from islice(rows,1 if i else 0,None)
    return 1+sum(n-1 for n,_ in edges),points()


def command(python,app,project,route):
    """PowerShell 示例：用字面量参数，在任意工作目录运行。输出由调用方选择。"""
    from .powershell import literal
    def quote(p):
        return literal(Path(p).resolve())
    return "& "+quote(python)+" -B -X utf8 "+quote(app)+" "+quote(project)+" --cspace --route "+quote(route)
