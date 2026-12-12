"""Compile actual MJCF and compare forces, filters, control bounds, import and open paths."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import mujoco as mj
import numpy as np
from PySide6 import QtWidgets as W

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio import robot
from studio.control import Session
from studio.project import Project
from studio.simulation import Engine,validate_robot_xml
from studio.ui import MainWindow
from studio.urdf import ImportOptions


def source(act, extra=""):
    return f"""<mujoco><compiler angle="radian"/>{extra}<worldbody><body name="link" pos="0 0 .4">
      <joint name="J" ref=".4" range="-1 1"/><inertial pos="0 0 0" mass="1" diaginertia=".02 .02 .02"/>
      <geom size=".025"/><site name="tip"/><body name="passive" pos="0 0 .1">
      <joint type="slide" name="slide" axis="1 0 0" range="-.1 .1"/><geom size=".01"/></body></body>
      </worldbody><actuator>{act}</actuator></mujoco>"""


def element(tag):
    return '<'+tag+' name="drive" joint="J"/>'


def rejected(call,word):
    try:
        call()
    except ValueError as exc:
        assert word in str(exc), str(exc)
        return str(exc)
    raise AssertionError(word)


def native_force(xml):
    m=mj.MjModel.from_xml_string(xml)
    d=mj.MjData(m)
    d.ctrl[0]=.4
    mj.mj_forward(m,d)
    return float(d.actuator_force[0])


def run(folder):
    p=Project.create(folder/"个人 伺服")
    renderer=MainWindow(p)
    renderer.physics_timer.stop()
    renderer.display_timer.stop()
    xml=folder/"外部模型.xml"
    tag_cases={"motor":"力","velocity kv=\"2\"":"速度","intvelocity kp=\"3\" actrange=\"-1 1\"":"积分",
               "position kp=\"0\"":"kp>0",
               "general gainprm=\"5\" biastype=\"affine\" biasprm=\"1 -5 -1\"":"力律",
               "general gainprm=\"5\" biastype=\"affine\" biasprm=\"0 -4 -1\"":"力律",
               "general gaintype=\"affine\" gainprm=\"5 1 0\" biastype=\"affine\" biasprm=\"0 -5 -1\"":"力律",
               "position kp=\"5\" gear=\"-1\"":"gear",
               "position kp=\"5\" ctrlrange=\"2 3\"":"交集"}
    old=p.data["robot"]
    original_xml=(p.root/old).read_bytes()
    rejected_cases={}
    for tag,keyword in tag_cases.items():
        content=source(element(tag))
        xml.write_text(content,encoding="utf8")
        error=rejected(lambda:renderer.import_robot(xml),keyword)
        rejected_cases[tag]=error
        assert "drive" in error and p.data["robot"]==old and (p.root/old).read_bytes()==original_xml
        # Raw Engine/compiled-archive route is protected, even when project structural import was bypassed.
        (p.root/old).write_text(content,encoding="utf8")
        assert "drive" in rejected(lambda:Engine(p),"drive")
        (p.root/old).write_bytes(original_xml)
    # Bad general with a legitimate auxiliary asset must not leak that asset into the current project.
    (folder/"分件.obj").write_text("v 0 0 0\nv .02 0 0\nv 0 .02 0\nv 0 0 .02\nf 1 2 3\nf 1 4 2\nf 1 3 4\nf 2 4 3\n")
    before=set(file.relative_to(p.root) for file in p.root.rglob("*"))
    xml.write_text(source(element('general gainprm="5"'),'<asset><mesh file="分件.obj"/></asset>'),encoding="utf8")
    rejected(lambda:robot.import_robot(p,xml),"drive")
    assert before=={file.relative_to(p.root) for file in p.root.rglob("*")}
    servo_tests={}
    for tag in ('position kp="5" kv=".6"','position kp="5" dampratio=".7" inheritrange=".8"',
                'position kp="5" kv=".6" timeconst=".025" delay=".012" nsample="15"',
                'general gainprm="5" biastype="affine" biasprm="0 -5 2"',
                'general gaintype="affine" gainprm="5 0 0" biastype="affine" biasprm="0 -5 -.6"',
                'general gainprm="5" biastype="affine" biasprm="0 -5 -.6" dyntype="filter" dynprm=".02"'
                ' ctrllimited="true" ctrlrange="-.6 .8" actlimited="true" actrange="-.2 .55"'):
        xml.write_text(source(element(tag)),encoding="utf8")
        assert renderer.import_robot(xml)
        engine=renderer.session.engine
        j=renderer.session.joints()
        assert j["slide"]["target"] is None and j["slide"]["drive"] is None
        rejected(lambda:engine.set_target("slide",0),"只读")
        start=float(engine.data.actuator_force[0])
        assert abs(start)<1e-12,start
        engine.set_target("J",.5)
        for _ in range(350):
            engine.step()
        feedback=engine.state()["joints"]["J"]["value"]
        assert abs(feedback-.5)<.025,(tag,feedback)
        engine.reset()
        np.testing.assert_allclose(engine.data.actuator_force[0],0,atol=1e-12)
        servo_tests[tag]=dict(limits=[j["J"]["minimum"],j["J"]["maximum"]],reset_force_Nm=start,feedback_rad=feedback)
    assert servo_tests[tag]["limits"]==[-.2,.55]
    rejected(lambda:engine.set_target("J",.56),"超出")
    archived=engine.fork(renderer.project)
    archived.close()
    assert engine.data.act[0]==.4
    # Direct absolute position target, zero velocity, unchanged qpos. These are distinct native force laws.
    raw={tag:native_force(source(element(tag))) for tag in ('motor','velocity kv="2"','position kp="5" kv=".6"')}
    assert list(raw.values())==[.4,.8,0.]
    # A persisted invalid model is rejected in the ordinary CLI before any script commands execute.
    bad=p.save_as(folder/"坏执行器")
    (bad.root/bad.data["robot"]).write_text(source(element('general gainprm="2"')),encoding="utf8")
    rejected(lambda:Project.open(bad.root),"drive")
    proc=subprocess.run([sys.executable,str(ROOT/"main.py"),str(bad.root),"--script","unused.py"],
                        env={**os.environ,"PYTHONUTF8":"1"},capture_output=True,encoding="utf8")
    assert proc.returncode and "drive" in (proc.stdout+proc.stderr)
    renderer.close()
    existing={}
    for path in sorted((ROOT/"examples").glob("*/project.json")):
        session=Session(Project.open(path))
        for _ in range(10):
            session.step()
        existing[path.parent.name]={n:j["target"] for n,j in session.joints().items()}
        session.close()
    urdf=Project.create(folder/"URDF")
    robot.import_robot(urdf,ROOT/"assets/import/rotary_gripper.urdf",ImportOptions(continuous={"wrist":(-3.,3.)}))
    s=Session(urdf)
    s.set_target("wrist",.14)
    s.wait(.4)
    u=s.joints()["wrist"]["value"]
    s.close()
    return dict(native_equal_target_efforts_Nm=raw,rejected=rejected_cases,accepted=servo_tests,examples=existing,
                preserved_rejected_mesh_source=True,cli_rejected=True,urdf_wrist_rad=u)


if __name__=="__main__":
    app=W.QApplication([])
    with TemporaryDirectory() as tmp:
        report=run(Path(tmp))
    (ROOT/"evidence/actuator-semantics.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print("PASS",len(report["rejected"]),len(report["accepted"]),len(report["examples"]))
