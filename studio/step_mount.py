"""在独立进程中用冻结的工程坐标挂载 STEP 网格，生成可旋转的候选外观。"""
from copy import deepcopy
import json
from pathlib import Path
import re
import sys

import cv2 as cv
import mujoco as mj
import numpy as np

from .cad_parts import AssemblyPose, BatchPreview, HISTORY, digest, write_asset
from .control import Session
from .project import Project, atomic_write, local_file


def write_json(path, data):
    atomic_write(path,json.dumps(data,ensure_ascii=False,allow_nan=False).encode("utf8"))


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def prepare_inputs(folder, pose, settings):
    """只在调用方拥有的临时目录建立快照，工程源目录可保持只读。"""
    root = folder/"project"
    manifest = deepcopy(pose.manifest)
    manifest["scripts"] = []
    for rel,raw in pose.files.items():
        write_asset(root,rel,raw)
    write_json(root/"project.json",manifest)
    write_json(folder/"mount.json",dict(settings,qpos=pose.qpos.tolist(),time=pose.stamp))


def _notify(kind,**fields):
    print("ARMSTUDIO_STEP "+json.dumps(dict(kind=kind,**fields),ensure_ascii=True),flush=True)


def serve(folder):
    settings = read_json(folder/"mount.json")
    result = read_json(folder/"meshes.json")
    if not result.get("ok") or result.get("sha256") != settings["sha256"] or result.get("units") != "mm":
        raise ValueError("三角网格来源、长度单位或 STEP 指纹与选择不一致")
    parts = settings["parts"]
    meshes = result["meshes"]
    if len(meshes)!=len(parts) or {m["id"] for m in meshes} != set(parts):
        raise ValueError("返回的 STEP 发生件与选定清单不一致")
    mounts,occurrences = {},[]
    for mesh in meshes:
        node = parts[mesh["id"]]
        path = local_file(folder/"meshes",mesh["file"])
        stem = re.sub(r"[^\w.-]+","_",node["name"]).strip("_")[:64] or "part"
        mounts[path] = dict(body=node["body"],name="STEP_"+stem,rgba=mesh.get("rgba"))
        occurrences.append(dict(node,id=mesh["id"],triangles=mesh["triangles"],bounds_mm=mesh["bounds_mm"]))
    stage = Project.open(folder/"project")
    preview = None
    try:
        with Session(stage) as source:
            engine = source.engine
            engine.data.qpos[:] = settings["qpos"]
            engine.data.time = settings["time"]
            mj.mj_forward(engine.model,engine.data)
            pose = AssemblyPose(source)
            preview = BatchPreview(pose,list(mounts),settings["source"],occurrences[0]["body"],"mm",
                                   settings["axis"],settings["offset"],mounts=mounts,workspace=folder)
        for row,name in zip(occurrences,preview.geoms):
            row["geom"] = name
            translation,rotation = pose.relative(settings["source"],row["body"],settings["axis"],settings["offset"])
            row["target_local_origin_m"] = translation.tolist()
            row["target_local_rotation"] = rotation.tolist()
        preview.provenance.update(source_step=settings["filename"],source_sha256=settings["sha256"],
                                  linear_mm=settings["linear_mm"],angular_rad=settings["angular_rad"],
                                  occurrences=occurrences)
        preview.install(stage)
        row = stage.data[HISTORY][-1]
        targets = sorted({part["body"] for part in occurrences})
        row["import"]["target_links"] = targets
        if len(targets)>1:
            row["import"].pop("target_link")
            row.pop("target_local_origin_m")
            row.pop("target_local_rotation")
        bundle = dict(revision=preview.revision,files={k:digest(v) for k,v in preview.new_files.items()},
                      record=row,bounds=preview.bounds(),assembly_bounds=preview.session.engine.framing())
        write_json(folder/"proposal.json",bundle)
        _notify("ready")
        e = preview.session.engine
        rgba = e.model.geom_rgba.copy()
        keep = {e.model.geom(n).id for n in preview.geoms}
        other = [i for i in range(e.model.ngeom) if i not in keep]
        for line in sys.stdin:
            shot = json.loads(line)
            e.model.geom_rgba[:] = rgba
            if shot["only"]:
                e.model.geom_rgba[other,3] = 0
            rgb = e.render(shot["width"],shot["height"],shot["az"],shot["el"],shot["distance"],shot["center"],
                           False,False,False)
            ok, image = cv.imencode(".png",cv.cvtColor(rgb,cv.COLOR_RGB2BGR))
            if not ok:
                raise RuntimeError("无法生成独立预览图像")
            atomic_write(folder/"view.png",image.tobytes())
            _notify("frame")
    finally:
        if preview is not None:
            preview.close()


def commit(host, pose, folder, proposal):
    """只在所有资产和源修订核对后发布单个工程清单；失败时收回本次新写文件。"""
    if host.session is not pose.session or host.project.root.resolve()!=pose.root:
        raise ValueError("活动模型已更换，请重新生成预览")
    if host.runner.active or host.session.teach.active or host.session.status=="running":
        raise ValueError("请先暂停仿真并结束脚本、示教，再应用并复位")
    root = host.project.root
    before = pose.manifest["robot"]
    if host.project.data["robot"]!=before or read_json(root/"project.json")["robot"]!=before:
        raise ValueError("工程机器人版本已改变，请重新生成预览")
    for rel, raw in pose.files.items():
        if local_file(root,rel).read_bytes()!=raw:
            raise ValueError(f"原模型资源已变更，请重新载入工程后预览：{rel}")
    files = {}
    for rel, expected in proposal["files"].items():
        data = local_file(folder/"project",rel).read_bytes()
        if digest(data)!=expected:
            raise ValueError("临时网格或模型修订发生改变，请重新预览")
        target = (root/rel).resolve()
        if not target.is_relative_to(root.resolve()):
            raise ValueError("候选文件不在当前工程内")
        if target.exists() and target.read_bytes()!=data:
            raise ValueError(f"文件已存在且内容不同：{rel}")
        files[rel] = data
    created = []
    def install(candidate):
        for rel,data in files.items():
            new = not (root/rel).exists()
            write_asset(root,rel,data)
            if new:
                created.append(rel)
        history = candidate.data.get(HISTORY,[])
        if history and history[-1]["after"] != before:
            history = []
        candidate.data[HISTORY] = [*history[-19:],proposal["record"]]
        candidate.data["robot"] = proposal["revision"]
    try:
        host._change(install,("link",proposal["record"]["import"]["occurrences"][0]["body"]))
    except Exception:
        if read_json(root/"project.json")["robot"]==before:
            for rel in reversed(created):
                path = root/rel
                if path.is_file() and path.read_bytes()==files[rel]:
                    path.unlink()
        raise


if __name__=="__main__":
    try:
        serve(Path(sys.argv[1]).resolve())
    except Exception as exc:
        _notify("error",message=str(exc))
        sys.exit(1)
