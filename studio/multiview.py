"""Cross-check corresponding metric depth for two calibrated views of one physics step."""
from dataclasses import dataclass
from io import BytesIO
import json
from math import cos, radians, sin
from pathlib import Path

import numpy as np

from .vision import deproject
from .project import atomic_write


@dataclass
class Correspondence:
    source_pixel: tuple
    status: str
    source_depth_m: float | None = None
    world: tuple | None = None
    target_pixel: tuple | None = None
    target_z_m: float | None = None
    measured_z_m: float | None = None
    residual_m: float | None = None
    point_distance_m: float | None = None


def inspect_pixel(group, first, second, uv, tolerance_m=.002):
    if first==second or first not in group["frames"] or second not in group["frames"]:
        raise ValueError("请选择同一采集组中的两台不同相机")
    a,b=group["frames"][first],group["frames"][second]
    if a["time"]!=group["time"] or b["time"]!=group["time"]:
        raise ValueError("两帧与采集组的仿真时刻不一致")
    if not np.isfinite(tolerance_m) or tolerance_m<0:
        raise ValueError("深度容差需要有限的非负米数")
    if any(f.get("depth") is None or f.get("depth_unit","m")!="m" for f in (a,b)):
        raise ValueError("两幅图均需米制光轴深度")
    u,v=uv
    if not all(isinstance(p,(int,np.integer)) for p in (u,v)):
        raise ValueError("源像素请使用整数列、行")
    h,w=a["depth"].shape
    if not (0<=u<w and 0<=v<h):
        raise ValueError("源像素在画面外")
    result=Correspondence((u,v),"source_missing")
    z=float(a["depth"][v,u])
    if not np.isfinite(z) or z<=0:
        return result
    result.source_depth_m=z
    world=deproject(a,[(u,v)],z)[0]
    result.world=tuple(map(float,world))
    T=np.asarray(b["T_camera_world"])
    xyz=T[:3,:3]@world+T[:3,3]
    result.target_z_m=float(xyz[2])
    if xyz[2]<=0:
        result.status="behind"
        return result
    projected=np.asarray(b["K"])@xyz
    px,py=projected[:2]/projected[2]
    result.target_pixel=(float(px),float(py))
    x,y=int(np.floor(px+.5)),int(np.floor(py+.5))
    h,w=b["depth"].shape
    if not (0<=x<w and 0<=y<h):
        result.status="outside"
        return result
    observed=float(b["depth"][y,x])
    if not np.isfinite(observed) or observed<=0:
        result.status="target_missing"
        return result
    result.measured_z_m=observed
    result.residual_m=observed-result.target_z_m
    observed_world=deproject(b,[(x,y)],observed)[0]
    result.point_distance_m=float(np.linalg.norm(observed_world-world))
    result.status=("consistent" if abs(result.residual_m)<=tolerance_m else
                   "occluded" if result.residual_m<0 else "depth_mismatch")
    return result


def make_demo(destination):
    """Build a user-owned project from the shipped bench initial conditions."""
    from .example_workspace import copy_template
    from .instruments import instrument_config

    app=Path(__file__).resolve().parents[1]
    def prepare(project):
        cameras,_=instrument_config(project)
        cameras.append(dict(name="link_cam",mount="forearm",pos=[-.025,-.03,.30],
                            quat=[cos(radians(4)),sin(radians(4)),0.,0.],
                            width=512,height=384,fovy_deg=66.))
        project.data.update(name="双相机台架 · 固定与前臂",cameras=cameras)
        project.data["scene"].append(dict(name="marker",kind="obstacle",pos=[-.024,-.076,.0015],
                    size=[.018,.018,.0006],euler=[0,0,0],mass=.01,friction=.5,rgba=[1,0,1,1]))
        rel="scripts/04_capture_set.py"
        (project.root/rel).write_bytes((app/"assets/multiview/capture_set.py").read_bytes())
        project.data["scripts"].append(rel)
    return copy_template(app/"examples/bench",destination,prepare=prepare)


def save_group(group, path):
    """Save measured pixels and calibration together without pickle or camera-name paths."""
    meta={k:v for k,v in group.items() if k not in ("frames","poses")}
    if "poses" in group:
        poses=group["poses"]
        meta["poses"]={n:poses.pose(n)["T"] for n in poses.names}
    meta.update(format="armstudio.rgbd-group/v1",frames=[])
    arrays={}
    for i,frame in enumerate(group["frames"].values()):
        entry={k:v for k,v in frame.items() if k not in ("bgr","depth")}
        entry["bgr_key"]=f"bgr_{i}"
        arrays[entry["bgr_key"]]=frame["bgr"]
        if frame.get("depth") is not None:
            entry["depth_key"]=f"depth_{i}"
            arrays[entry["depth_key"]]=frame["depth"]
        meta["frames"].append(entry)
    output=BytesIO()
    np.savez_compressed(output,metadata=np.array(json.dumps(meta,ensure_ascii=False,allow_nan=False)),**arrays)
    atomic_write(Path(path),output.getvalue())
