"""两个转轴的竖线/水平线、精确角度输入、单位切换和非法输入的原生窗口验收。"""
import argparse
import json
from math import degrees,dist,pi,radians,sin
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def exercise(root,picture):
    import numpy as np
    from PySide6 import QtWidgets as W
    from studio.project import Project
    from studio.ui import MainWindow
    from studio.cspace_angles import AngleDialog
    os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(root/"设置")
    app=W.QApplication.instance() or W.QApplication([])
    host=MainWindow(Project.open(ROOT/"examples/V2_J1_J2").save_as(root/"裸臂"))
    host.resize(1210,720)
    host.show()
    host.physics_timer.stop()
    s=host.session
    original=(s.clock,s.engine.data.qpos.copy(),s.engine.data.ctrl.copy())
    try:
        dock=host.show_tool("cspace")
        dock.demo.click()
        assert dock.label=="固定第二轴" and len({tuple(x["q"])[1] for x in dock.line})==1
        dock.second_action.trigger()
        assert dock.label=="固定第一轴" and len({tuple(x["q"])[0] for x in dock.line})==1
        angle=abs(dock.line[0]["q"][1]-dock.line[-1]["q"][1])
        chord=dist(dock.world[0],dock.world[-1])
        arc=sum(dist(a,b) for a,b in zip(dock.world,dock.world[1:]))
        assert abs(arc-.25*angle)<.00002 and abs(chord-.5*sin(angle/2))<1e-12
        dock.angles_action.trigger()
        app.processEvents()
        dlg=dock.findChild(AngleDialog)
        assert dlg and dlg.isVisible() and dlg.go.isEnabled()
        # XML stores radians with finite decimal precision. Accept the displayed degree limit exactly.
        dlg.fields[0][1].setText("118")
        dlg.fields[1][1].setText("160.0")
        assert tuple(dlg.values()[1])==tuple(pair[1] for pair in dock.space.limits)
        assert "118 °" in dlg.bounds[0].text() and "160 °" in dlg.bounds[1].text()
        dlg.fields[0][1].setText("118.00000001")
        assert not dlg.go.isEnabled()
        dlg.fields[0][0].setText("10")
        dlg.fields[0][1].setText("37.25")
        dlg.fields[1][0].setText("85.125")
        dlg.fields[1][1].setText("85.125")
        assert "水平线" in dlg.message.text()
        wanted=dlg.values()
        for _ in range(15):
            dlg.units.setCurrentIndex(1)
            assert dlg.values()==wanted
            dlg.units.setCurrentIndex(0)
            assert dlg.values()==wanted
        dlg.units.setCurrentIndex(1)
        dlg.fields[1][1].setText("nan")
        assert not dlg.go.isEnabled()
        dlg.units.setCurrentIndex(0)
        assert dlg.unit==1 and dlg.units.currentIndex()==1 and "需要一个有限数值" in dlg.message.text()
        dlg.fields[1][1].setText(str(4*pi))
        assert not dlg.go.isEnabled() and "超出可用范围" in dlg.message.text()
        dlg.fields[1][1].setText(str(wanted[1][1]))
        assert dlg.go.isEnabled()
        dlg.swap.click()
        assert dlg.values()==wanted[::-1]
        dlg.swap.click()
        assert dlg.values()==wanted
        dlg.feedback.click()
        assert tuple(dlg.values()[0])==dock.snapshot().start
        dlg.fields[0][0].setText(str(wanted[0][0]))
        dlg.fields[1][0].setText(str(wanted[0][1]))
        dlg.units.setCurrentIndex(0)
        if picture:
            assert dlg.grab().save(str(picture))
        dlg.go.click()
        app.processEvents()
        assert dock.label=="输入角度" and dock.line[0]["q"]==wanted[0] and dock.line[-1]["q"]==wanted[1]
        assert s.clock==original[0] and np.array_equal(s.engine.data.qpos,original[1]) and np.array_equal(s.engine.data.ctrl,original[2])
        dock.angles_action.trigger()
        app.processEvents()
        stale=next(d for d in dock.findChildren(AngleDialog) if d.isVisible())
        old_line=dock.line
        s.reset()
        stale.go.click()
        assert dock.line is old_line and not stale.go.isEnabled() and "模型或工程已改变" in stale.message.text()
        stale.close()
        return dict(platform=app.platformName(),payload_kg=0,second_axis_angle_deg=degrees(angle),
                    sampled_arc_mm=arc*1000,analytic_arc_mm=angle*250,chord_mm=chord*1000,
                    exact_first_axis_range_deg=[10.,37.25],fixed_elbow_deg=85.125,
                    roundtrips_without_drift=15,nominal_boundaries_map_to_model_exactly=True,nan_out_of_range_and_stale_rejected=True,
                    live_feedback_and_command_unchanged=True)
    finally:
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path)
    opts=parser.parse_args()
    with TemporaryDirectory(prefix="ArmStudio 构型输入 ") as root:
        data=exercise(Path(root),opts.image)
    out=json.dumps(data,ensure_ascii=False,indent=2)
    if opts.report:
        opts.report.write_text(out+"\n",encoding="utf8")
    print(out)
