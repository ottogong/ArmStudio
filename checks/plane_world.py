"""Rendered bench checkerboard, independent surveyed sites, physical-photo guard and frozen Qt trials."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep
from xml.etree import ElementTree as ET

import numpy as np
from PySide6 import QtWidgets as W

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from studio.control import Session
from studio.collision_planning import FrozenScene
from studio.scene import make_object
from studio.tool_position import plan_tool
from studio.plane_registration import chess_rows,load_reference,solve
from studio.plane_world import fit_world,load_world,robot_id
from studio.project import Project
from studio.ui import MainWindow


def make_fixture(dest):
    """Put a 15 mm visual calibration board on the desk; only the ordinary cube has collision."""
    dest.mkdir(parents=True,exist_ok=False)
    (dest/"robot").mkdir()
    (dest/"scripts").mkdir()
    bench=APP/"examples/bench"
    p=Project(dest,deepcopy(Project.open(bench).data))
    p.data["name"]="图像选点 · 棋盘与教学臂"
    p.data["scene"]=[o for o in p.data["scene"] if o["kind"]!="target"]
    next(o for o in p.data["scene"] if o["kind"]=="block")["pos"][1]=-.076
    p.data["scripts"]=["scripts/01_board_point.py"]
    (dest/p.data["scripts"][0]).write_text('''from pathlib import Path
from studio.plane_registration import load_reference
from studio.plane_world import load_world, robot_id

folder = Path(arm.project_dir()) / "vision"
image, plane = load_reference(next((folder / "planes").glob("*.json")))
world = load_world(next((folder / "world").glob("*.json")), plane, robot_id(arm))
pixel = plane.pixels([[45., 30.]])
point = world.xyz_mm(plane.xy_mm(pixel), world_z_offset_mm=24.4)
print("棋盘中央像素", pixel.round(2).tolist(), "规划 TCP 世界毫米", point.round(2).tolist())
''',encoding="utf8")
    tree=ET.parse(bench/"robot/robot.xml")
    tree.getroot().set("model","视觉标定棋盘台架")
    fixture=ET.SubElement(tree.find("worldbody"),"body",name="survey_board",pos=".043 .037 0",euler="0 0 .10")
    def tile(name,x,y,z,sx,sy,sz,color):
        ET.SubElement(fixture,"geom",name=name,type="box",pos=f"{x:.5f} {y:.5f} {z:.5f}",
                      size=f"{sx:.5f} {sy:.5f} {sz:.5f}",rgba=color,contype="0",conaffinity="0",group="2")
    tile("margin",.06,.045,.0002,.066,.051,.0002,".96 .96 .96 1")
    for y in range(6):
        for x in range(8):
            color=".98 .98 .98 1" if (x+y)%2 else ".01 .01 .01 1"
            tile(f"cell_{x}_{y}",(x+.5)*.015,(y+.5)*.015,.0005,.0075,.0075,.0001,color)
    for y in range(1,6):
        for x in range(1,8):
            ET.SubElement(fixture,"site",name=f"P{x}_{y}",pos=f"{x*.015:.5f} {y*.015:.5f} .0006",size=".00001",rgba="0 0 0 0")
    ET.indent(tree,space="  ")
    tree.write(dest/p.data["robot"],encoding="utf-8")
    p.save()
    with Session(p) as s:
        f=s.capture("overhead")
        img=f["bgr"]
        rr=chess_rows(img,7,5,15.)
        plane=solve(img,"simulation:overhead · vision_target reset","虚拟 15 mm 棋盘，首内角为原点，列行递增",rr,1.)
        plane.save(dest/"vision/planes",img,"sim-board")
        names=[f"P{x}_{y}" for y in range(1,6) for x in range(1,8)]
        world=np.array([s.engine.data.site_xpos[s.engine.model.site(n).id].copy() for n in names])
        rays=np.column_stack((world,np.ones(len(world))))@np.array(f["T_camera_world"]).T
        cam=rays[:,:3]@np.array(f["K"]).T
        uv=cam[:,:2]/cam[:,2,None]
        # The simulated camera only identifies which physical vertex was detected. The image
        # homography was fitted from the independently detected subpixel chess corners above.
        measured=[]
        errors=[]
        for role,u,v,bx,by in rr:
            d=np.linalg.norm(uv-[u,v],axis=1)
            j=int(d.argmin())
            errors.append(d[j])
            measured.append(["check",names[j],bx,by,*(world[j]*1000)])
        assert len({r[1] for r in measured})==35 and max(errors)<1.8,max(errors)
        for r in measured:
            if r[2] in (0,90) and r[3] in (0,60):
                r[0]="fit"
        alignment=fit_world(plane,robot_id(s),measured,.7,
            "仿真测量：MuJoCo 冻结初姿，P1_1 至 P7_5 为棋盘实点，世界 XYZ 取各具名 site 的 site_xpos。")
        alignment.save(dest/"vision/world")
        lookup={r[1]:r for r in alignment.rows}
        chain=[]
        for row,entry in zip(rr,measured):
            if row[0]=="check" and lookup[entry[1]][0]=="check":
                xy=plane.xy_mm([row[1:3]])
                actual=alignment.xyz_mm(xy)[0]
                chain.append(np.linalg.norm(actual-np.array(entry[4:])))
        assert len(chain)==15 and max(chain)<.1
        return dict(detected_corners=35,largest_site_match_px=float(max(errors)),image_fit=plane.metrics,
                    world_fit=alignment.metrics,chain_holdout=dict(count=len(chain),rms_mm=float(np.sqrt(np.mean(np.square(chain)))),
                    max_mm=float(max(chain))),origin_world_mm=alignment.origin.tolist(),axes_world=alignment.axes.T.tolist())


def reject(fn,word):
    try:
        fn()
    except ValueError as exc:
        assert word in str(exc),str(exc)
        return
    raise AssertionError(word)


def wait(fn):
    t=monotonic()
    while not fn():
        W.QApplication.processEvents()
        if monotonic()-t>15:
            raise TimeoutError("等待路径试算超时")
        sleep(.005)


def changed_scene(project,dest,xyz_mm):
    p=project.save_as(dest)
    block=make_object("fixture_obstacle","obstacle")
    block.update(pos=(np.asarray(xyz_mm)/1000).tolist(),size=[.035,.035,.04])
    p.data["scene"].append(block)
    p.save()
    path=next((p.root/"vision/world").glob("*.json"))
    _,plane=load_reference(next((p.root/"vision/planes").glob("*.json")))
    xml=p.root/p.data['robot']
    xml.write_bytes(xml.read_bytes().replace(b"\r\n",b"\n").replace(b"\n",b"\r\n"))
    with Session(p) as s:
        w=load_world(path,plane,robot_id(s))
        result=plan_tool(FrozenScene(s),np.asarray(xyz_mm)/1000,search=False)
        assert not result.ok and result.hits,result.message
        contacts=[list(hit["pair"]) for row in result.hits for hit in row["contacts"]]
        assert any("fixture_obstacle" in pair for pair in contacts),contacts
        # Independent tilted-plane check in the same board coordinates.
        basis=np.array([[.80,-.36],[.60,.48],[0.,.80]])
        origin=[-22.,16.,38.]
        tilted=[[r[0],r[1],*r[2:4],*(origin+basis@r[2:4])] for r in w.rows]
        tilt=fit_world(plane,robot_id(s),tilted,.001,"仿真数值倾斜平面对照")
        np.testing.assert_allclose(tilt.xyz_mm([[45.,30.]],7.)[0],origin+basis@[45.,30.]+[0,0,7],atol=1e-9)
    next(o for o in p.data["scene"] if o["kind"]=="table")["pos"][1]+=.012
    p.save()
    with Session(p) as s:
        reject(lambda:load_world(path,plane,robot_id(s)),"台面")
    return dict(blocked_code=result.code,contacts=contacts,changed_table_rejected=True,
                tilted_board_world_z_checked=True,relocated_CRLF_robot_accepted=True)


def workflow(project):
    app=W.QApplication.instance() or W.QApplication([])
    host=MainWindow(project)
    host.show()
    app.processEvents()
    host.physics_timer.stop()
    host.show_tool("vision")
    lab=host.workbenches["vision"]
    lab.show_plane()
    plane=lab.plane_window
    pp=next((project.root/"vision/planes").glob("*.json"))
    wp=next((project.root/"vision/world").glob("*.json"))
    assert plane.open_saved(pp,True)
    plane.world_btn.click()
    w=plane.world_window
    assert w and not w.trial_button.isEnabled() and w.load(wp)
    original=w.world
    r=deepcopy(original.rows)
    r[0][1]=r[1][1]
    reject(lambda:fit_world(w.plane,w.robot,r,1.,"validation"),"独立名称")
    r=deepcopy(original.rows)
    next(q for q in r if q[0]=="check")[6]+=5
    reject(lambda:fit_world(w.plane,w.robot,r,.7,"validation"),"超过")
    r=deepcopy(original.rows)
    for i,q in enumerate(r):q[0]="fit" if i<7 else "check"
    reject(lambda:fit_world(w.plane,w.robot,r[:8],.7,"validation"),"共线")
    changed=deepcopy(w.robot)
    changed["base"]["pos"][0]+=.01
    reject(lambda:load_world(wp,w.plane,changed),"基座")
    reject(lambda:original.xyz_mm([[300,40]]),"有效区域")
    # Use four separate interior checker corners through the actual input table. Three fit, one validates.
    lookup={tuple(r[2:4]):r for r in original.rows}
    w.table.setRowCount(0)
    h,width=w.image.shape[:2]
    w.provenance.setText("虚拟棋盘具名 site 的世界测量；本轮手动点图")
    for i,xy in enumerate(((15.,15.),(75.,15.),(45.,45.),(45.,30.))):
        u,v=w.plane.pixels([xy])[0]
        w.pick((u+.5)/width,(v+.5)/h)
        w.add("check" if i==3 else "fit")
        assert w.table.rowCount()==i+1
        r=lookup[xy]
        w.table.item(i,1).setText(r[1])
        for j,value in enumerate(r[4:],4):w.table.item(i,j).setText(str(value))
    w.tolerance.setValue(1.5)
    w.fit()
    assert w.world and w.world.metrics['fit']['count']==3 and w.world.metrics['check']['count']==1,w.note.text()
    manual=w.world.metrics
    w.save()
    assert not w.dirty and w.load(wp)
    x,y=w.plane.pixels([[45.,30.]])[0]
    h,width=w.image.shape[:2]
    w.pick((x+.5)/width,(y+.5)/h)
    assert w.trial_button.isEnabled()
    w.lift.setValue(24.4)
    expected=w.world.xyz_mm(w.plane.xy_mm([w.uv]),24.4)[0]
    q0={n:j["value"] for n,j in host.session.joints().items()}
    w.trial_button.click()
    planner=host.workbenches["planning"]
    wait(lambda:planner.worker is None)
    assert planner.result and planner.result.ok,planner.detail.text()
    residual=planner.result.ik.residual*1000
    np.testing.assert_allclose(expected,np.array(planner.result.ik.goal)*1000,atol=.00051)
    assert q0=={n:j["value"] for n,j in host.session.joints().items()} and host.session.clock==0.
    assert w.grab().save(str(APP/"evidence/plane-world-window.png"))
    report=dict(manual_three_plus_holdout=manual,frozen_sim_s=host.session.clock,selected_uv=w.uv,board_xy_mm=w.plane.xy_mm([w.uv]).tolist(),
                target_world_mm=expected.tolist(),ik_residual_mm=residual,path=planner.result.code,
                checked_states=planner.result.checks,unchanged_actual_pose=True)
    w.lift.setValue(120)
    w.trial_button.click()
    wait(lambda:planner.worker is None)
    assert planner.result and not planner.result.ok and not planner.execute.isEnabled()
    report["unreachable"]=planner.result.code
    w.reject()
    app.processEvents()
    physical=next((APP/"examples/vision_table/vision/planes").glob("pocket3*.json"))
    assert plane.open_saved(physical,True)
    plane.world_btn.click()
    w=plane.world_window
    px,py=w.plane.pixels([[75.,50.]])[0]
    ph,pw=w.image.shape[:2]
    w.pick((px+.5)/pw,(py+.5)/ph)
    assert not w.trial_button.isEnabled() and "尚无" in w.readout.text()
    assert not w.load(wp) and "已改变" in w.note.text() and not w.tcp.isVisible()
    report["physical_photo_without_robot_measurements"]="board XY only; sample world registration rejected"
    w.reject()
    plane.reject()
    host.close()
    return report


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--create-demo",type=Path,help="创建含冻结参考原图、实点配准及教学臂的全新示例目录")
    args=cli.parse_args()
    app=W.QApplication([])
    with TemporaryDirectory() as td:
        root=args.create_demo or Path(td)/"sample"
        report=make_fixture(root)
        report["workflow"]=workflow(Project.open(root).save_as(Path(td)/"workflow"))
        report["changed_scene"]=changed_scene(Project.open(root),Path(td)/"blocked",report["workflow"]["target_world_mm"])
        if not args.create_demo:
            report["committed_fixture"]=workflow(Project.open(APP/"examples/vision_target").save_as(Path(td)/"committed"))
    (APP/"evidence/plane-world.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(report,ensure_ascii=False))
