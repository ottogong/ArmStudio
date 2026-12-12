"""Independently compare compiled V1 display meshes, CAD fingertips and the preview's two-axis formula."""
from hashlib import sha256
import json
from math import cos,radians,sin
from pathlib import Path
import sys

import cv2
import mujoco as mj
import numpy as np

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from studio.control import Session


def turn(p,angle):
    """Formula from the original preview vertex shader, in CAD X/Y/Z millimetres."""
    x,y,z=p
    c,s=cos(angle),sin(angle)
    return np.array([c*x+s*z,y,-s*x+c*z])


def preview_point(p,stage,a,b):
    p=np.array(p,dtype=float)
    pivot=np.array([-100,0,0])
    if stage==2:p=turn(p-pivot,b)+pivot
    if stage>=1:p=turn(p,a)
    return np.array([p[0],-p[2],p[1]+62.5])


def visual_vertices(model,data,stage):
    by_body=["mount","first_link","tool_link"]
    wanted=model.body(by_body[stage]).id
    parts=[]
    for g in range(model.ngeom):
        if model.geom_bodyid[g]!=wanted or model.geom_type[g]!=mj.mjtGeom.mjGEOM_MESH:
            continue
        mesh=model.geom_dataid[g]
        i,n=model.mesh_vertadr[mesh],model.mesh_vertnum[mesh]
        xyz=model.mesh_vert[i:i+n]@data.geom_xmat[g].reshape(3,3).T+data.geom_xpos[g]
        parts.append(xyz*1000)
    return np.vstack(parts)


def check():
    cad=json.loads((APP/"evidence/v1-cad.json").read_text("utf8"))
    source=APP.parent/cad["source"]
    source_verified=None
    if source.exists():
        source_verified=sha256(source.read_bytes()).hexdigest()==cad["sha256"]
        assert source_verified
    assert cad["source_group_counts"]==[43,51,14,17,45]
    assert abs(cad["distal_gap_mm"]-30)<.01 and cad["bracket_height_mm"]==53.5
    frame=np.array(cad["frame_j2_local_to_cad_mm"])
    jaw=cad["jaw_local_bounds_mm"]
    l,r=jaw["微张夹爪 左爪"],jaw["微张夹爪 右爪"]
    tcp=frame@np.array([min(l[3],r[3]),(l[1]+r[4])/2,(l[2]+l[5]+r[2]+r[5])/4,1])
    truth=[]
    with Session.load(APP/"examples/V1_B125") as sess:
        m,d=sess.engine.model,sess.engine.data
        axes=[m.joint(n).id for n in ("J1","J2")]
        tip=m.site("tip").id
        assert list(sess.joints())==["J1","J2"] and m.nu==2
        for a_deg,b_deg in [(0,0),(18,-35),(-25,50)]:
            a,b=map(radians,(a_deg,b_deg))
            d.qpos[m.jnt_qposadr[axes]]=a,b
            mj.mj_forward(m,d)
            calc=preview_point(tcp[:3],2,a,b)
            actual=d.site_xpos[tip]*1000
            toolbox=d.site_xmat[tip].reshape(3,3)
            bb=d.geom_xpos[m.geom("left_finger").id]-d.geom_xpos[m.geom("right_finger").id]
            finger_axis=toolbox[:,1]
            gap=abs(float(bb@finger_axis))*1000-sum(m.geom_size[m.geom(n).id,1]*1000 for n in ("left_finger","right_finger"))
            errors=[]
            for w in cad["preview_witnesses"]:
                expected=preview_point(w["original_preview_mm"],w["stage"],a,b)
                cloud=visual_vertices(m,d,w["stage"])
                errors.append(float(np.min(np.linalg.norm(cloud-expected,axis=1))))
            j2=preview_point([-100,0,0],1,a,b)
            reference=preview_point([-199.99873,0,-.50427],2,a,b)
            axes_distance=np.linalg.norm(d.xanchor[axes[0]]-d.xanchor[axes[1]])*1000
            assert np.allclose(d.xaxis[axes],[[0,0,1],[0,0,1]])
            assert np.linalg.norm(d.xanchor[axes[1]]*1000-j2)<1e-5 and abs(axes_distance-100)<1e-6
            assert np.linalg.norm(d.site_xpos[m.site("preview_L_reference").id]*1000-reference)<1e-5
            assert np.linalg.norm(actual-calc)<1e-5 and max(errors)<.03 and abs(gap-30)<1e-5
            right=m.geom("right_finger").id
            bottom=d.geom_xpos[right,2]*1000-m.geom_size[right,2]*1000
            assert abs(bottom-cad["jaw_clearance_mm"])<1e-4
            truth.append(dict(joints_deg=[a_deg,b_deg],preview_formula_tcp_mm=calc.tolist(),mujoco_tcp_mm=actual.tolist(),
                              tcp_error_mm=float(np.linalg.norm(actual-calc)),axis_spacing_mm=axes_distance,
                              finger_gap_mm=gap,finger_bottom_above_table_mm=bottom,
                              preview_to_final_visual_vertex_mm=errors))
        sess.reset()
        sess.trajectory([(1.7,dict(J1=radians(18),J2=radians(-35)))])
        sess.wait(.4)
        end={n:float(np.degrees(j["value"])) for n,j in sess.joints().items()}
        assert abs(end["J1"]-18)<.2 and abs(end["J2"]+35)<.2
        rgb=sess.engine.render(900,520,225,-29,.64,[-.115,0,.059],axes=False,trail=False)
        ok,jpg=cv2.imencode(".png",rgb[:,:,::-1])
        assert ok
        (APP/"evidence/v1-pose.png").write_bytes(jpg.tobytes())
    return dict(source_sha256_verified_if_present=source_verified,poses=truth,physical_feedback_deg=end,
                static_jaw=True,two_drives_only=True)


if __name__=="__main__":
    report=check()
    data=json.dumps(report,ensure_ascii=False,indent=2)
    (APP/"evidence/v1-kinematics.json").write_text(data+"\n",encoding="utf8")
    print(data)
