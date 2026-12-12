"""从运行记录的归档模型、起点和可核对的源码建立独立工程。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .checkpoint import open_checkpoint, read_start
from .control import Session
from .motion_replay import verified_model_archive
from .project import Project, atomic_write
from .project_archive import StagedProject, _check_dest, _portable
from . import run_sources
from . import run_inputs


def _cancel(test):
    if test():
        raise InterruptedError("已取消从运行记录建立工程")


def _contents(log,cancelled):
    rows=[]
    inputs=[]
    ended=False
    with log.open("rb") as stream:
        start=json.loads(stream.readline())
        if start.get("event")!="start" or not isinstance(start.get("motion"),dict):
            raise ValueError("请选择含三维模型归档的运行记录")
        for line in stream:
            _cancel(cancelled)
            if not any(word in line for word in (b'"script_source"',b'"project_input"',b'"start"',b'"end"')):
                continue
            try:
                row=json.loads(line)
            except ValueError:
                if not line.endswith(b"\n"):
                    break
                raise
            event=row.get("event")
            if event=="script_source":
                rows.append(row)
            elif event=="project_input":
                if len(inputs)>=run_inputs.EVENT_LIMIT:
                    raise ValueError("运行输入清单条数超出范围")
                inputs.append(row)
            elif event=="start":
                raise ValueError("文件拼接了多次运行，请分别打开原始日志")
            elif event=="end":
                ended=True
    return start,rows,inputs,ended


def _extract_model(log,meta,stage,cancelled,progress):
    with verified_model_archive(log,meta,cancelled) as archive:
        members=[i for i in archive.infolist() if i.filename.startswith("source/") and not i.is_dir()]
        names=set()
        for i,item in enumerate(members):
            _cancel(cancelled)
            name=_portable(item.filename[len("source/"):])
            if name.casefold() in names:
                raise ValueError("归档模型存在 Windows 同名文件")
            names.add(name.casefold())
            path=stage/name
            path.parent.mkdir(parents=True,exist_ok=True)
            progress(name,int(550*i/max(1,len(members))))
            with archive.open(item) as source,path.open("xb") as out:
                while chunk:=source.read(1024*1024):
                    _cancel(cancelled)
                    out.write(chunk)
    if "project.json" not in names:
        raise ValueError("模型归档缺少工程定义")


def stage_run(log,dest,*,use_state=True,cancelled=lambda:False,progress=lambda *_:None):
    log,dest=Path(log).resolve(strict=True),Path(dest).resolve()
    _check_dest(dest)
    if not dest.parent.is_dir():
        raise ValueError("请选择一个已存在的父目录")
    header,rows,inputs,ended=_contents(log,cancelled)
    temp=TemporaryDirectory(dir=dest.parent)
    stage=Path(temp.name)/"project"
    stage.mkdir()
    session=None
    try:
        _extract_model(log,header["motion"],stage,cancelled,progress)
        model=json.loads((stage/"project.json").read_bytes())
        info=header.get("project_info",{})
        for key in ("coordinates","physics_source"):
            if isinstance(info.get(key),str):
                model[key]=info[key]
        model.setdefault("physics_source","源自该次仿真的模型归档；实物参数依据请参照原设计。")
        model["name"]=dest.name
        notes=[]
        if not ended:
            notes.append("记录尚无结束事件，收录截至当前可读部分的源码。")
        recovered={}
        for row in rows:
            _cancel(cancelled)
            name=_portable(row["path"])
            if row.get("source_state")=="unavailable":
                notes.append(f"{name} · {row.get('reason','源码不可核验')}")
                continue
            raw=run_sources.read(log,row)
            version=row["sha256"]
            if name in recovered:
                if recovered[name]!=version:
                    notes.append(f"{name} 有多次执行版本，新工程保留首次版本。")
                continue
            source=stage/name
            source.parent.mkdir(parents=True,exist_ok=True)
            with source.open("xb") as out:
                out.write(raw)
            recovered[name]=version
        entry=header.get("entry_script")
        if not entry:
            entry=next((name for name in recovered if Path(name).name==header.get("script")),None)
        model["scripts"]=[entry] if entry in recovered else []
        if not model["scripts"]:
            notes.append("记录未提供可恢复的入口脚本，可以在新工程编写 Python。")
        if header.get("input_schema")!=run_inputs.SCHEMA:
            notes.append("此旧记录没有显式输入清单，历史数据文件可能需要自行补回。")
        progress("校验并恢复显式读取的工程数据文件",620)
        data_files,input_notes=run_inputs.restore(log,inputs,stage,cancelled)
        notes.extend(input_notes)
        atomic_write(stage/"project.json",(json.dumps(model,ensure_ascii=False,indent=2)+"\n").encode())
        progress("核对新工程中的模型和网格",650)
        project=Project.open(stage)
        session=Session(project)
        initial=header.get("initial_state")
        if initial and use_state:
            progress("还原运行开始时的动力学状态",820)
            file=stage/"checkpoints"/"运行起点.armstate"
            atomic_write(file,read_start(log,initial))
            restored=open_checkpoint(session,file)
            session.close()
            session=restored
            project=restored.project
        elif use_state:
            notes.append("这份记录没有完整起点快照，新工程从模型定义的初态开始。")
        _cancel(cancelled)
        progress("已校验工程",1000)
        details=dict(files=list(recovered),inputs=data_files,entry=model["scripts"],initial=bool(initial and use_state),
                     time=session.clock,notes=list(dict.fromkeys(notes)))
        return StagedProject(project,dest,temp,details),session
    except BaseException:
        if session:
            session.close()
        temp.cleanup()
        raise
