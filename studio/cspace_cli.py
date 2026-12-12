"""Versioned, renderer-free C-space export; command-line input in degrees, data in SI."""
import csv
from contextlib import ExitStack,contextmanager
from io import StringIO, TextIOWrapper
import json
from math import radians
import os
from pathlib import Path
from shutil import copyfile,copyfileobj
import sys
from tempfile import TemporaryFile
from uuid import uuid4

from .control import Session


def demo_end(q,limits):
    a,b=q
    lo,hi=limits[0]
    distance=min(radians(30),max(hi-a,a-lo))
    return (a+distance if hi-a>=distance else a-distance,b)


def make_report(space,start=None,end=None,*,samples=81,grid=None):
    start=tuple(space.start if start is None else start)
    end=tuple(demo_end(start,space.limits) if end is None else end)
    line=space.line(start,end,samples)
    field=None if grid is None else space.grid(*grid)
    return dict(format="armstudio.cspace/v1",names=list(space.names),limits=space.limits,
                units=dict(joint="rad",position="m"),start=start,end=end,line=line,grid=field)


def _csv_header(names):
    return ["index",*[n+"_rad" for n in names],"x_m","y_m","z_m","blocked","contact_pair","follower_limit"]


def _csv_row(i,p):
    pair=" | ".join(" / ".join(c["pair"]) for c in p["contacts"])
    def safe(s):
        return "'"+s if s.lstrip().startswith(("=","+","-","@")) else s
    return [i,*p["q"],*p["xyz"],int(p["blocked"]),safe(pair),safe(p["follower_limit"] or "")]


def csv_bytes(data):
    out=StringIO(newline="")
    w=csv.writer(out,lineterminator="\n")
    w.writerow(_csv_header(data["names"]))
    w.writerows(_csv_row(i,p) for i,p in enumerate(data["line"]["samples"]))
    return out.getvalue().encode("utf-8-sig")


@contextmanager
def _stage_outputs(paths,overwrite,after_publish=None):
    """Yield sibling staging paths. Close all writers before committing either file."""
    staged,backups,published={},{},{}
    leftovers=set()
    def temp(parent):
        # Windows may report denied file creation as a retryable name collision
        # in tempfile. A real collision is the only reason to choose another name.
        while True:
            p=parent/(".armstudio-export-"+uuid4().hex)
            try:
                fd=os.open(p,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
            except FileExistsError:
                continue
            leftovers.add(p)
            os.close(fd)
            return p
    try:
        for path in paths:
            path.parent.mkdir(parents=True,exist_ok=True)
            if path.exists() and (not overwrite or not path.is_file()):
                raise FileExistsError(f"目标已存在或不是文件 · {path}")
            staged[path]=temp(path.parent)
            if path.is_file():
                backup=backups[path]=temp(path.parent)
                copyfile(path,backup)
        yield staged
        for path,part in staged.items():
            ident=part.stat()
            published[path]=ident  # An interrupt after replacement must still find this file.
            if overwrite:
                os.replace(part,path)
            elif os.name=="nt":
                os.rename(part,path)  # Windows refuses an existing destination.
            else:
                os.link(part,path)
        if after_publish is not None:
            after_publish()
    except BaseException:
        for path,ident in reversed(list(published.items())):
            if path.exists() and os.path.samestat(path.stat(),ident):
                if path in backups:
                    os.replace(backups[path],path)
                else:
                    path.unlink()
        raise
    finally:
        for p in leftovers:
            p.unlink(missing_ok=True)


def write_outputs(files,overwrite):
    with _stage_outputs([path for path,_ in files],overwrite) as staged:
        for path,data in files:
            staged[path].write_bytes(data)


def _compact(obj):
    return json.dumps(obj,ensure_ascii=False,allow_nan=False,separators=(",",":"))


def _stream(space,start,end,samples,grid,snapshot_time,json_out,csv_out,knots=None):
    if knots is None:
        start=tuple(space.start if start is None else start)
        end=tuple(demo_end(start,space.limits) if end is None else end)
        count,points=space.line_samples(start,end,samples)
    else:
        from .cspace_route import samples as route_samples
        start,end=knots[0],knots[-1]
        count,points=route_samples(space,knots,samples)
    field=None if grid is None else space.grid(*grid)
    header=dict(format="armstudio.cspace/v1",names=list(space.names),limits=space.limits,
                units=dict(joint="rad",position="m"),start=start,end=end)
    if knots is not None:
        header.update(knots=knots,samples_per_segment=samples)
    # Preserve the exact v1 field order and compact encoding even on a long line.
    json_out.write((_compact(header)[:-1]+',"line":{"names":'+_compact(list(space.names))+',"samples":[').encode("utf8"))
    writer=None if csv_out is None else csv.writer(csv_out,lineterminator="\n")
    if writer:
        writer.writerow(_csv_header(space.names))
    completed=0
    for i,row in enumerate(points):
        json_out.write((("," if i else "")+_compact(row)).encode("utf8"))
        if writer:
            writer.writerow(_csv_row(i,row))
        completed+=1
    if completed!=count:
        raise RuntimeError("构型直线采样中断，未发布输出文件")
    status=dict(completed=count,total=count,complete=True,cancelled=False)
    json_out.write(('],'+_compact(status)[1:]+',"grid":'+_compact(field)+',"snapshot_time_s":'
                    +_compact(snapshot_time)+'}\n').encode("utf8"))


def _write_compare_route(name, status, spool, json_out, writer):
    json_out.write((',"'+name+'":{"samples":[').encode("ascii"))
    failure = status["failure"] or {}
    flags = [int(status[k]) for k in ("complete","ok","reached_xyz","reached_q")]
    flags.extend((failure.get("code",""),failure.get("u","")))
    spool.seek(0)
    for index, raw in enumerate(spool):
        if index:
            json_out.write(b",")
        json_out.write(raw[:-1])  # One compact UTF-8 JSON object plus LF per sample.
        if writer is not None:
            row = json.loads(raw)
            writer.writerow([name,row["u"],*_csv_row(index,row),*flags])
    json_out.write(('],'+_compact(status)[1:]).encode("utf8"))


def _compare(space, start, end, samples, snapshot_time, json_out, csv_out):
    from .path_correspondence import _walk_paths
    start = space.start if start is None else start
    end = demo_end(start, space.limits) if end is None else end
    # A CSV row includes the final route status, which can depend on the last IK
    # sample. Spool each row once so both formats can be written after that decision.
    def save(stream,row):
        stream.write((_compact(row)+"\n").encode("utf8"))
    with TemporaryFile() as joint, TemporaryFile() as cartesian:
        result = _walk_paths(space,start,end,samples,lambda row:save(joint,row),
                             lambda row:save(cartesian,row),maximum=100_000)
        joint_status = result.pop("joint")
        cartesian_status = result.pop("cartesian")
        json_out.write(_compact(result)[:-1].encode("utf8"))
        writer = None if csv_out is None else csv.writer(csv_out,lineterminator="\n")
        if writer is not None:
            writer.writerow(["route","u",*_csv_header(space.names),"complete","ok","reached_xyz",
                             "reached_q","failure_code","failure_u"])
        _write_compare_route("joint",joint_status,joint,json_out,writer)
        _write_compare_route("cartesian",cartesian_status,cartesian,json_out,writer)
        json_out.write((',"snapshot_time_s":'+_compact(snapshot_time)+'}\n').encode("utf8"))


def _send_stdout(spool):
    spool.seek(0)
    if hasattr(sys.stdout,"buffer"):
        copyfileobj(spool,sys.stdout.buffer)
    else:
        text=TextIOWrapper(spool,encoding="utf8")
        try:
            copyfileobj(text,sys.stdout)
        finally:
            text.detach()
    sys.stdout.flush()


def run(source,args):
    if not getattr(args,"compare_paths",False):
        return _run(source,args)
    # Windows console jobs can send Ctrl+Break to a single process group.
    # Convert it to ordinary Python cancellation so output staging unwinds.
    import signal
    from threading import current_thread,main_thread
    with ExitStack() as cleanup:
        if hasattr(signal,"SIGBREAK") and current_thread() is main_thread():
            previous=signal.signal(signal.SIGBREAK,signal.default_int_handler)
            cleanup.callback(signal.signal,signal.SIGBREAK,previous)
        try:
            return _run(source,args)
        except KeyboardInterrupt:
            print("已取消双路线导出",file=sys.stderr)
            return 130


def _run(source,args):
    from .configuration_space import ConfigurationSpace
    local=getattr(args,"local",False)
    if local and (getattr(args,"compare_paths",False) or any(getattr(args,k,None) is not None
                    for k in ("end_deg","samples","grid","route"))):
        raise ValueError("--local 查询单个构型，可用 --start-deg 或 --from-checkpoint 选择姿态。请单独计算路线或网格")
    outputs=[]
    protected = {source.resolve()}
    if getattr(args, "route", None):
        protected.add(args.route.resolve())
    if args.from_checkpoint:
        root = source if source.is_dir() else source.parent
        protected.add((root / args.from_checkpoint).resolve())
    for p,suffix in [(args.output,".json"),(args.csv,".csv")]:
        if p is None:
            continue
        p=p.resolve()
        if p.suffix.lower()!=suffix or p in outputs or p in protected or p.name.lower()=="project.json":
            raise ValueError(f"请选择独立的 {suffix} 输出文件")
        if not args.overwrite and p.exists():
            raise FileExistsError(f"文件已存在，未覆盖 · {p}")
        outputs.append(p)
    to_rad=lambda q:None if q is None else tuple(map(radians,q))
    with ExitStack() as resources:
        session=resources.enter_context(Session.load(source,render=False))
        if args.from_checkpoint:
            from .checkpoint import open_checkpoint
            session=resources.enter_context(open_checkpoint(session,session.project.root/args.from_checkpoint))
        route=None
        if getattr(args,"route",None):
            from .cspace_route import read
            from .checkpoint import restore_document
            route=read(args.route)
            session=resources.enter_context(restore_document(session,route["checkpoint"],args.route.name))
        space=ConfigurationSpace.from_session(session,route["names"] if route else None)
        # Stdout is copied only after the full JSON and any named CSV have succeeded.
        spool=None if args.output else resources.enter_context(TemporaryFile(mode="w+b"))
        send_stdout=None if spool is None else lambda:_send_stdout(spool)
        with _stage_outputs(outputs,args.overwrite,send_stdout) as staged,ExitStack() as sinks:
            target=sinks.enter_context(staged[args.output.resolve()].open("wb")) if args.output else spool
            table=(sinks.enter_context(staged[args.csv.resolve()].open("w",encoding="utf-8-sig",newline=""))
                   if args.csv else None)
            sample_count=args.samples if args.samples is not None else (route["samples_per_segment"] if route else 81)
            start, end = to_rad(args.start_deg), to_rad(args.end_deg)
            if local:
                result=space.local_mapping(start)
                result["snapshot_time_s"]=session.clock
                target.write((_compact(result)+"\n").encode("utf8"))
                if table is not None:
                    writer=csv.writer(table,lineterminator="\n")
                    writer.writerow(["joint","angle_rad","dx_mm_per_deg","dy_mm_per_deg","dz_mm_per_deg"])
                    for name,q in zip(result["names"],result["q_rad"]):
                        label="'"+name if name.lstrip().startswith(("=","+","-","@")) else name
                        writer.writerow([label,q,*result["tangent_mm_per_deg"][name]])
            elif getattr(args, "compare_paths", False):
                if route:
                    if len(route["knots_rad"]) != 2:
                        raise ValueError("双路线对照需要两个端点。多段折线请单独复算，或选择一段重新导出")
                    start, end = route["knots_rad"]
                _compare(space, start, end, sample_count, session.clock, target, table)
            else:
                _stream(space,start,end,sample_count,args.grid,session.clock,target,table,
                        route["knots_rad"] if route else None)
    return 0
