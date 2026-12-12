"""Summarize explicit measurement calls by reset segment, preserving duplicates and missing values."""
import ast
import csv
from io import StringIO
from statistics import fmean
import tokenize

from .project import atomic_write


def channel_hints(script):
    try:
        with tokenize.open(script) as source:
            tree=ast.parse(source.read(1024*1024+1))
    except (OSError,ValueError,SyntaxError,UnicodeError,RecursionError):
        return []
    found=set()
    for node in ast.walk(tree):
        if (isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and node.func.attr=="measure"
                and isinstance(node.func.value,ast.Name) and node.func.value.id=="arm"):
            name=node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg=="name"),None)
            if isinstance(name,ast.Constant) and isinstance(name.value,str):
                found.add(name.value)
    return sorted(found)


def summarize(sections,name,cancelled=lambda:False):
    result=[]
    for i,section in enumerate(sections):
        if cancelled():
            raise InterruptedError("已取消测量汇总")
        channel=section.measurements.get(name,{})
        samples=channel.get("samples",[])
        valid=[]
        for j,(_,value,_) in enumerate(samples):
            if j%512==0 and cancelled():
                raise InterruptedError("已取消测量汇总")
            if value is not None:
                valid.append(value)
        times=[t for t,_,_ in samples]
        # Scale before summation: fmean([1e308,1e308]) can overflow despite a finite sample mean.
        peak=max(map(abs,valid)) if valid else None
        mean=fmean(v/peak for v in valid)*peak if peak else peak
        result.append(dict(segment=i,unit=channel.get("unit"),total=len(samples),valid=len(valid),
                           missing=len(samples)-len(valid),duplicate_times=len(times)-len(set(times)),
                           first_time_s=times[0] if times else None,last_time_s=times[-1] if times else None,
                           last=samples[-1][1] if samples else None,peak_abs=peak,mean=mean))
    return result


def export(path,experiment):
    name=experiment["measurement_channel"]
    buf=StringIO(newline="")
    writer=csv.writer(buf)
    fields=("unit","total","valid","missing","duplicate_times","first_time_s","last_time_s","last","peak_abs","mean")
    writer.writerow(("trial","parameter","parameter_value","status","log","segment","channel",*fields))
    for trial in experiment["trials"]:
        common=[trial["index"],experiment["parameter"]["key"],trial["value"],trial["status"],trial.get("log")]
        for row in trial.get("measurement_segments") or [{}]:
            writer.writerow([*common,row["segment"]+1 if "segment" in row else None,name,*[row.get(k) for k in fields]])
    atomic_write(path,buf.getvalue().encode("utf-8-sig"))
