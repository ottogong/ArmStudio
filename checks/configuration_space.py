"""无 Qt、无渲染器的构型空间验收，分别用解析几何与原生 MuJoCo 核对。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from math import cos, sin, sqrt
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
import xml.etree.ElementTree as ET

import mujoco as mj
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.configuration_space import ConfigurationSpace
from studio.collision_planning import FrozenScene
from studio.control import Session
from studio.project import Project
from studio.scene import make_object


def vectors(engine):
    d = engine.data
    return b"".join(np.asarray(v).tobytes() for v in
                    (d.time,d.qpos,d.qvel,d.ctrl,d.qacc_warmstart,d.mocap_pos,d.mocap_quat,d.eq_active))


def rotated(euler):
    a,b,c = euler
    return (np.array([[1,0,0],[0,cos(a),-sin(a)],[0,sin(a),cos(a)]])
            @ np.array([[cos(b),0,sin(b)],[0,1,0],[-sin(b),0,cos(b)]])
            @ np.array([[cos(c),-sin(c),0],[sin(c),cos(c),0],[0,0,1]]))


def arcs(temp, variant):
    p = Project.open(ROOT/"examples/V2_J1_J2")
    upper,fore = .3,.25
    if variant:
        p = p.save_as(temp/"已改臂长和基座")
        p.data["base"] = dict(pos=[.08,-.21,.09], euler=[.32,-.23,.41])
        upper,fore = .343,.198
        path = p.root/p.data["robot"]
        xml = ET.parse(path)
        xml.find(".//body[@name='forearm']").set("pos",f"{upper} 0 -.001")
        xml.find(".//site[@name='tip']").set("pos",f"{fore} 0 -.031")
        xml.write(path,encoding="utf-8")
        p.save()
    with Session(p) as s:
        s.set_target("J1",.76)
        s.wait(.07)
        before = vectors(s.engine)
        space = ConfigurationSpace.from_session(s)
        assert space.names==("J1","J2")
        np.testing.assert_array_equal(space.start,[s.joints()[n]["value"] for n in space.names])
        q1 = np.radians(np.linspace(-35,55,91))
        q2 = np.radians(80.)
        a,b = [q1[0],q2],[q1[-1],q2]
        line = space.line(a,b,len(q1))
        assert line["complete"] and line["completed"]==91 and not line["cancelled"]
        np.testing.assert_allclose([v["q"] for v in line["samples"]], np.c_[q1,np.full(len(q1),q2)],atol=2e-15)
        points = np.array([v["xyz"] for v in line["samples"]])
        R = rotated(p.data["base"]["euler"])
        offset = np.array(p.data["base"]["pos"])
        centre = offset + R @ [0,0,.12]
        expected = np.c_[upper*np.cos(q1)+fore*np.cos(q1+q2), upper*np.sin(q1)+fore*np.sin(q1+q2),
                         np.full(len(q1),.12)] @ R.T + offset
        difference = np.linalg.norm(points-expected,axis=1)
        assert difference.max()<1e-8, difference.max()
        radius = sqrt(upper**2+fore**2+2*upper*fore*cos(q2))
        np.testing.assert_allclose(np.linalg.norm(points-centre,axis=1),radius,rtol=0,atol=1e-8)
        sag = np.linalg.norm(points[45]-(points[0]+points[-1])*.5)
        assert abs(sag-radius*(1-cos(np.pi/4)))<1e-8
        frozen = FrozenScene(s,["J2","J1"])
        frozen.pose([q2,q1[-1]])
        scratch = frozen.data.qpos.copy()
        reverse = ConfigurationSpace.from_frozen(frozen)
        frozen.start_pose[:] += .1  # 模拟原试算器另行编辑，独立快照应继续有效。
        with ThreadPoolExecutor(max_workers=4) as pool:
            shared = list(pool.map(reverse.point, ({"J1":v,"J2":q2} for v in q1)))
        np.testing.assert_allclose([v["xyz"] for v in shared],points,rtol=0,atol=1e-12)
        np.testing.assert_array_equal(scratch,frozen.data.qpos)
        assert vectors(s.engine)==before
        s.reset()
        assert space.point(b)["xyz"]==line["samples"][-1]["xyz"]
        return dict(project=p.root.name, links_m=[upper,fore],base=p.data["base"], names=space.names,
                    samples=len(q1), q2_deg=80., q1_range_deg=[-35.,55.],radius_m=radius,
                    world_chord_sag_mm=float(sag*1000),analytic_max_error_m=float(difference.max()),
                    independent_frozen_and_concurrent_queries=True)


def obstacle_grid(temp):
    p = Project.open(ROOT/"examples/bench").save_as(temp/"碰撞采样台架")
    wall = make_object("fixture_wall","obstacle")
    wall.update(pos=[.175,0,.032],size=[.035,.023,.064])
    cube = make_object("free_cube","block")
    cube.update(pos=[0,.164,.032],size=[.025,.025,.064])
    p.data["scene"]=[wall,cube]
    path = p.root/p.data["robot"]
    xml = ET.parse(path)
    # 只保留探头的碰撞形状，使独立直接接触判据无须复用规划器的分组逻辑。
    for g in xml.findall(".//worldbody//geom"):
        if g.get("name")!="paddle":
            g.set("contype","0")
            g.set("conaffinity","0")
    xml.write(path,encoding="utf-8")
    p.save()
    with Session(p) as s:
        state = vectors(s.engine)
        space = ConfigurationSpace.from_session(s)
        assert space.names==("shoulder","elbow")
        full = space.grid(37,25)
        assert full["complete"] and full["checked"]==37*25
        data = mj.MjData(s.engine.model)
        cols=[s.engine.model.jnt_qposadr[s.engine.model.joint(n).id] for n in space.names]
        expected_hits = dict(fixture_wall=0,free_cube=0)
        for row, b in enumerate(full["j2_axis"]):
            for col, a in enumerate(full["j1_axis"]):
                data.qpos[:]=s.engine.data.qpos
                data.qpos[cols]=[a,b]
                mj.mj_forward(s.engine.model,data)
                hit = False
                for c in data.contact:
                    names = {s.engine.model.geom(i).name for i in (c.geom1,c.geom2)}
                    if c.dist<=0 and "paddle" in names:
                        hit = True
                        for obj in names & expected_hits.keys():
                            expected_hits[obj]+=1
                assert full["values"][row][col]==int(hit), (a,b,hit)
        assert all(expected_hits.values()) and set(np.unique(full["values"]))=={0,1}
        assert full["values"][12][18]==1
        assert any(h["pair"]==["fixture_wall","paddle"] for h in space.point([0,0])["contacts"])
        def count_until(stop):
            calls = iter(range(stop+1))
            return lambda: next(calls)==stop
        partial=space.grid(37,25,cancelled=count_until(141))
        flat=np.ravel(partial["values"])
        assert partial["checked"]==141 and partial["cancelled"] and not partial["complete"]
        np.testing.assert_array_equal(flat[:141],np.ravel(full["values"])[:141])
        assert np.all(flat[141:]==-1)
        event=Event()
        event.set()
        assert space.line([0,0],[.5,.3],cancelled=event)["completed"]==0
        for bad in ((np.nan,0), (1e4,0), (10**400,0), [False,0], {"elbow":0}, [0]):
            try:
                space.point(bad)
            except ValueError:
                continue
            raise AssertionError(f"非法构型未拦截 {bad}")
        assert vectors(s.engine)==state
        json.dumps(full,allow_nan=False)
        return dict(shape=[25,37], compared=full["checked"], occupied=int(np.sum(full["values"])),
                    raw_contact_points=expected_hits, cancelled_after=partial["checked"],live_unchanged=True)


def simulated_sweep():
    with Session.load(ROOT/"examples/V2_J1_J2") as s:
        s.set_target("J1",float(np.radians(-35)))
        s.set_target("J2",float(np.radians(80)))
        s.wait(4.)
        space = ConfigurationSpace.from_session(s)
        centre = np.array([0,-.15,.12])
        radius = sqrt(.3**2+.25**2+2*.3*.25*cos(np.radians(80)))
        s.schedule([(4., {"J1":float(np.radians(55))})])
        samples = []
        for index in range(226):
            if index:
                s.advance(10)
            joints = s.joints()
            q = [joints[n]["value"] for n in space.names]
            xyz = np.asarray(s.pose()["pos"])
            check = space.point(q)
            samples.append([*q, np.linalg.norm(xyz-centre)-radius, np.linalg.norm(xyz-check["xyz"])])
        rows = np.asarray(samples)
        span = np.degrees(rows[-1,0]-rows[0,0])
        residual = 1000*np.abs(rows[:,2]).max()
        assert span>85 and residual<2. and rows[:,3].max()<1e-10, (span,residual,rows[:,3].max())
        return dict(simulated_seconds=4.5,feedback_samples=len(rows),j1_sweep_deg=float(span),
                    held_j2_target_deg=80.,peak_j2_feedback_error_deg=float(abs(np.degrees(rows[:,1])-80).max()),
                    peak_radius_error_mm=float(residual),actual_feedback_fk_error_m=float(rows[:,3].max()))


def follower_grid(temp):
    p = Project.open(ROOT/"examples/bench").save_as(temp/"从轴限位")
    p.data["scene"] = []
    file = p.root/p.data["robot"]
    xml = ET.parse(file)
    for geom in xml.findall(".//worldbody//geom"):
        geom.set("contype","0")
        geom.set("conaffinity","0")
    follower = ET.SubElement(xml.find(".//worldbody/body"),"body",name="indicator",pos="0 0 .18")
    ET.SubElement(follower,"joint",name="pointer",type="hinge",range="-.15 .15",axis="0 0 1")
    ET.SubElement(follower,"geom",name="indicator_marker",type="sphere",size=".005",contype="0",conaffinity="0")
    equality = ET.SubElement(xml.getroot(),"equality")
    ET.SubElement(equality,"joint",joint1="pointer",joint2="shoulder",polycoef="0 2 0 0 0")
    xml.write(file,encoding="utf-8")
    p.save()
    with Session(p) as s:
        space = ConfigurationSpace.from_session(s)
        grid = space.grid(7,5)
        assert grid["values"]==[[2,2,2,0,2,2,2]]*5
        bad = space.point([.2,0])
        assert bad["blocked"] and bad["follower_limit"]=="pointer" and not bad["contacts"]
        return dict(shape=[5,7],blocked_by_limit=30,clear=5,follower="pointer")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="构型空间 无界面 ") as folder, patch.object(
            mj,"Renderer",side_effect=AssertionError("尝试创建渲染器")) as renderer:
        root=Path(folder)
        result=dict(arcs=[arcs(root,False),arcs(root,True)],simulated_sweep=simulated_sweep(),
                    obstacle=obstacle_grid(root),follower=follower_grid(root))
    assert not any(n.startswith(("PySide6","PyQt")) for n in sys.modules)
    renderer.assert_not_called()
    result.update(Qt_loaded=False, renderer_calls=renderer.call_count)
    output=json.dumps(result,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(output+"\n","utf8")
    print(output)
