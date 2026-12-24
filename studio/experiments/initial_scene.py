"""读取实际保存的场景输入，不导入、不执行历史用户脚本。"""
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

from ..project import Project
from ..scene import make_object
from .storage import resource, verify


def _board(inputs, folder):
    """为通用网格和九块示例构建静态离线场景。也支持用户直接传入工程格式 scene。"""
    project = Project.create(Path(folder)/"preview")
    if "scene" in inputs:
        project.data["scene"] = inputs["scene"]
        project.validate()
        return project
    cells = inputs.get("blocks", [])
    if not isinstance(cells, list) or not ("walls" in inputs or "size" in inputs):
        raise ValueError("此纯算法案例没有三维数据。可在 generate 中提供 scene 或选择物理工程。")
    size = inputs.get("size",9)
    if type(size) is not int or not 1 <= size <= 96:
        raise ValueError("网格尺寸需要在 1–96 之间")
    scale = .54/size
    table = make_object("table", "table")
    table.update(pos=[0,0,-.01], size=[.56,.56,.02])
    scene = [table]
    colors = {1:[.9,.21,.14,1],4:[.18,.73,.4,1],7:[.12,.44,.9,1]}

    def cell(x,y,kind,rgba, dx=1):
        if not (0 <= x < size and 0 <= y < size):
            raise ValueError("网格坐标超出范围")
        height = scale * (.04 if kind=="target" else .72)
        obj = make_object(f"cell{len(scene)}",kind)
        obj.update(pos=[(x+(dx-size)/2)*scale,(y+(1-size)/2)*scale,height/2],
                   size=[(dx-.12)*scale,.88*scale,height], rgba=rgba)
        scene.append(obj)

    if "walls" in inputs:
        for x,color in colors.items():
            cell(x,0,"target",color)
        for block in cells:
            cell(block["x"],block["y"],"block",colors[block["bin"]])
        cells = inputs["walls"]
    else:
        cell(0,0,"target",colors[4])
        cell(size-1,size-1,"target",colors[1])
    walls = set(map(tuple,cells))
    for x,y in sorted(walls):
        if (x-1,y) in walls:
            continue
        width = 1
        while (x+width,y) in walls:
            width += 1
        cell(x,y,"obstacle",[.72,.77,.85,1],width)
    project.data["scene"] = scene
    project.validate()
    return project


def preview(root, row):
    from ..control import Session
    meta = verify(root)
    inputs = row.get("inputs") or {}
    with TemporaryDirectory(prefix="armstudio-scene-") as folder:
        if meta["project"]:
            project = Project.open(resource(root, meta["project"]))
        else:
            project = _board(inputs, folder)
        session = Session(project, render=True)
    try:
        if "reset" in inputs:
            session.reset(**inputs["reset"])
        if row.get("initial_qpos") is not None:
            q = row["initial_qpos"]
            if len(q) != session.engine.model.nq or not all(isfinite(v) for v in q):
                raise ValueError("初始姿态与实验模型不匹配")
            session.engine.reset(initial_qpos=q)
        xyz = inputs.get("target")
        if isinstance(xyz,list) and len(xyz)==3 and all(type(v) in (float,int) and isfinite(v) for v in xyz):
            session.draw_rect("target", [v*1000 for v in xyz[:2]], (22,22), "red",
                              z=xyz[2]*1000, fill=.7, zone=False)
        return session
    except BaseException:
        session.close()
        raise
