"""从原 STEP/已核对的 STEP 缓存提取部件名，逐三角形校验后生成便携搜索索引。"""
from collections import Counter,defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

import numpy as np

import build_r2 as r2
import build_v1 as v1


def entry(path,parts):
    raw = path.read_bytes()
    dtype = np.dtype([("normal","<f4",3),("tri","<f4",(3,3)),("attr","<u2")])
    stored = np.frombuffer(raw,dtype,offset=84)["tri"]
    declared = int.from_bytes(raw[80:84],"little")
    assert declared==len(stored)
    names = Counter()
    start = 0
    for name,tri in parts:
        end = start+len(tri)
        np.testing.assert_array_equal(stored[start:end],tri.astype(np.float32))
        names[name]+=1
        start=end
    assert start==declared,path
    return sha256(raw).hexdigest(),dict(names)


def build():
    app = v1.APP
    idx = {}
    sys.path.insert(0,str(Path(os.environ["TEMP"])/"armC_ocp_20261202"))
    step = app.parent/"二轴机械臂_整机_微张夹爪_B125_下挂座53.5mm.step"
    clouds,_ = v1.preview_stages(app.parent/"可动总装_至L座53.5/双轴可动预览.html")
    leaves=v1.extract(step,clouds)
    grouped=defaultdict(list)
    origins=np.array([[0,0,v1.H],[0,0,v1.H],[-100,0,v1.H]])
    for group,i,name,stage,rgb,tri,scores in leaves:
        local=(tri @ v1.CAD_TO_WORLD.T+[0,0,v1.H]-origins[stage])*.001
        grouped[f"s{stage}_{bytes(rgb).hex()}"].append((name,local))
    v1dir = app/"examples/V1_B125/robot/meshes"
    for name,parts in grouped.items():
        key,names=entry(v1dir/(name+".stl"),parts)
        idx[key]=names
    grouped.clear()
    r2step=r2.SOURCE/"cad/Arm500_assembly.step"
    digest=sha256(r2step.read_bytes()).hexdigest()
    with np.load(r2.SOURCE/"_work"/("display_"+digest[:12]+".npz")) as triangles:
        assert "B_A00_5mm_riser" in triangles
        for name in triangles:
            if name in ("fixture_cube","B_A00_5mm_riser","E90_wrist_ribbon_1000mm"):
                continue
            body=r2.assign(name)
            origin,angle=r2.frames[body]
            grouped[body+"_"+r2.material(name)].append((name,(triangles[name]-origin)@r2.rotation(angle)))
    for name,parts in grouped.items():
        key,names=entry(r2.MESH/(name+".stl"),parts)
        idx[key]=names
    riser=r2.MESH/"A00_5mm_riser.stl"
    assert riser.read_bytes()==(r2.SOURCE/"cad/print"/riser.name).read_bytes()
    idx[sha256(riser.read_bytes()).hexdigest()]={"B_A00_5mm_riser":1}
    path=app/"assets/assembly/parts.json"
    path.parent.mkdir(exist_ok=True,parents=True)
    path.write_text(json.dumps(idx,ensure_ascii=False,indent=2,sort_keys=True)+"\n",encoding="utf8")
    print("经三角面与文件指纹核对的外观网格",len(idx),"来源实体计数",sum(sum(x.values()) for x in idx.values()))


if __name__=="__main__":
    build()
