"""在同一桌面路径试算入口检验可达朝向、现场执行和一代平面臂的受限方向。"""
import argparse
import json
from math import acos, degrees
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np
from PySide6 import QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.project import Project
from studio.ui import MainWindow


def check(folder,screen):
    app=W.QApplication.instance() or W.QApplication([])
    host=MainWindow(Project.open(ROOT/"examples/pose_stage").save_as(folder/"七轴位姿"))
    host.show()
    try:
        view=host.show_tool("planning")
        view.mode.setCurrentIndex(3)
        assert view.orientation.isVisible()
        initial=host.session.pose()
        view.orientation.axis.setCurrentIndex(1)
        view.orientation.angle.setValue(35)
        view.orientation.apply.click()
        target=view.orientation.value().copy()
        view.line_button.click()
        await_condition(lambda:view.worker is None,"位姿试算未返回")
        assert view.result.ok and view.execute.isEnabled(),view.detail.text()
        assert host.session.clock==0 and host.session.pose()==initial
        assert "朝向误差" in view.cart_hint.text()
        detail=view.cart_hint.text()
        if screen:
            QTest.qWait(90)
            assert view.grab().save(str(screen))
        view.execute.click()
        await_condition(lambda:view.execution and view.execution.done,"实际轨迹未结束",20)
        assert view.execution.tip_error_rad is not None,view.execution.message
        final=host.session.pose()
        delta=1000*np.linalg.norm(np.subtract(final["pos"],initial["pos"]))
        angle=degrees(2*acos(min(1.,abs(np.dot(target,final["quat"])))))
        assert delta<.9 and angle<.8,(delta,angle)
        view.orientation.quat.setText("0,0,0,0")
        assert not view.line_button.isEnabled() and not view.execute.isEnabled()
        view._take_tip()
        assert view.line_button.isEnabled()
        assert host._close_tools()
        from studio.control import Session
        v1=Project.open(ROOT/"examples/V1_B125").save_as(folder/"一代")
        host._switch(v1,Session(v1))
        view=host.show_tool("planning")
        view.mode.setCurrentIndex(3)
        initial_v1=host.session.state()
        view.orientation.axis.setCurrentIndex(0)
        view.orientation.angle.setValue(25)
        view.orientation.apply.click()
        view.line_button.click()
        await_condition(lambda:not view.worker,"B125 试算未返回")
        now_v1=host.session.state()
        changed=[k for k,v in initial_v1.items() if k!="received_at" and v!=now_v1[k]]
        assert not view.result.ok and not view.execute.isEnabled() and not changed,(
            view.result.code,view.detail.text(),view.cart_hint.text(),view.execute.isEnabled(),changed)
        return dict(target_world_y_deg=35,seven_axis_preflight=detail,
                    executed_center_delta_mm=float(delta),executed_angle_error_deg=angle,
                    v1_unreachable=view.cart_hint.text(),invalid_quat_disables_run=True)
    finally:
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--screenshot",type=Path)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as tmp:
        report=check(Path(tmp),args.screenshot)
    text=json.dumps(report,ensure_ascii=False,indent=2)+"\n"
    print(text,end="")
    if args.report:
        args.report.write_text(text,encoding="utf8")
