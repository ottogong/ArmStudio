"""从路径窗口核对双滑台第一次碰撞和已通过绕障路径的每个离散姿态。"""
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np
from PySide6 import QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from planning_window import wait as await_condition
from studio.project import Project
from studio.ui import MainWindow


def check(folder,screenshot):
    app=W.QApplication.instance() or W.QApplication([])
    project=Project.open(ROOT/"examples/xy_obstacle").save_as(folder/"路径预览")
    host=MainWindow(project)
    host.show()
    try:
        window=host.show_tool("planning")
        window.line_button.click()
        await_condition(lambda:not window.worker,"直线路径未完成")
        assert window.result.code=="blocked" and window.preview_button.isEnabled()
        live=host.session.engine.data.qpos.copy()
        hit=window.result.hits[0]
        source=window.scene.data.qpos.copy()
        window.preview_button.click()
        viewer=window.preview_window
        await_condition(lambda:not viewer.viewport.image.isNull(),"受阻场景未绘制")
        assert viewer.source.currentData()=="hits" and viewer.pairs.count() and not viewer.play.isVisible()
        pair=viewer.pairs.currentData()
        assert pair in hit["contacts"] and np.allclose(viewer.engine.data.site_xpos[viewer.scene.tip],hit["tip"])
        viewer.focus.click()
        QTest.qWait(80)
        assert viewer.viewport.center==pair["pos"]
        if screenshot:
            assert viewer.grab().save(str(screenshot))
        assert np.array_equal(source,window.scene.data.qpos)
        viewer.close()
        window.search_button.click()
        await_condition(lambda:not window.worker,"绕行未完成")
        assert window.result.ok and window.result.code=="detour",(window.result.code,window.detail.text(),window.targets())
        window.preview_button.click()
        viewer=window.preview_window
        count=viewer.slider.maximum()+1
        assert viewer.source.currentData()=="route" and count==len(window.result.trace)
        for i,point in enumerate(window.result.trace):
            viewer.slider.setValue(i)
            assert np.allclose(viewer.engine.data.site_xpos[viewer.scene.tip],point,rtol=0,atol=1e-12)
        viewer.play.click()
        await_condition(lambda:viewer.slider.value()>=2,"路径没有播放")
        viewer.play.click()
        viewer.source.setCurrentIndex(viewer.source.findData("hits"))
        assert viewer.pairs.count() and viewer.colliders.isChecked()
        assert np.array_equal(host.session.engine.data.qpos,live) and host.session.clock==0
        return dict(blocked_pair=pair["pair"],distance_mm=pair["distance"]*1000,
                    world_point_mm=[1000*x for x in pair["pos"]],detour_pose_count=count,
                    matched_original_tip_traces=count,live_time_s=host.session.clock,
                    frozen_qpos_unchanged=True,animation_and_inspection=True)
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
