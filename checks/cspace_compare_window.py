"""真实工作台同时查看两种插值路线、同进度游标、接触、不可达前段及无渲染复算。"""
import argparse
import json
from math import dist,radians
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def check(folder,image):
    from PySide6 import QtWidgets as W
    from checks.desktop import await_condition
    from studio.project import Project
    from studio.scene import make_object
    from studio.ui import MainWindow
    from studio.path_correspondence import compare_paths
    os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"用户设置")
    app=W.QApplication.instance() or W.QApplication([])
    project=Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"同起终点的裸臂")
    obstacle=make_object("对照立柱","obstacle")
    obstacle.update(pos=[.2954423259,.1460944533,.12],size=[.008,.008,.08])
    project.data["scene"].append(obstacle)
    project.save()
    host=MainWindow(project)
    host.resize(1270,760)
    host.show()
    host.workspace.select("observe")
    host.physics_timer.stop()
    try:
        s=host.session
        values=lambda:(s.clock,s.command_timestamp,s.engine.data.qpos.tobytes(),s.engine.data.ctrl.tobytes())
        baseline=values()
        dock=host.show_tool("cspace")
        pair=dock.comparison
        angle=lambda a,b:(radians(a),radians(b))
        poses=[angle(-35,80),angle(55,80)]
        def wait():
            await_condition(lambda:pair.result is not None and pair.future is None,"两种路线未完成")
        dock.show_segments(dock.snapshot(),poses,"原始选段")
        pair.start_action.trigger()
        wait()
        result=pair.result
        a,b=result["joint"],result["cartesian"]
        assert a["complete"] and b["complete"] and not a["ok"] and b["ok"]
        assert a["first_blocked"] is not None and b["first_blocked"] is None
        assert len(a["samples"])==len(b["samples"])==81 and values()==baseline
        dock.slider.setValue(40)
        af,bf=a["samples"][40],b["samples"][40]
        gap=1000*dist(af["xyz"],bf["xyz"])
        assert abs(af["q"][1]-poses[0][1])<1e-13 and abs(bf["q"][1]-poses[0][1])>.1
        assert 100<gap<150 and f"{gap:.2f}" in pair.delta.text()
        assert dock.view.alternate_cursor==tuple(bf["q"])
        assert dock.hit_action.isEnabled() and dock.overlay()
        if image:
            host.tip_drag.frame_plane(dock.world+pair.other_world,activate=False)
            for _ in range(3):
                app.processEvents()
                host._display()
            assert host.grab().save(str(image))
        pair.swap_action.trigger()
        assert pair.selected=="cartesian" and dock.slider.value()==40 and not dock.hit_action.isEnabled()
        assert dock.view.cursor==tuple(bf["q"]) and dock.view.alternate_cursor==tuple(af["q"])
        saved=folder/"端面直线.armroute"
        saved.write_bytes(dock.recipe_bytes())
        python=Path(sys.executable)
        if python.name.lower()=="pythonw.exe":
            python=python.with_name("python.exe")
        output=subprocess.run([str(python),"-B","-X","utf8",str(ROOT/"main.py"),str(project.root),"--cspace","--route",str(saved)],
                              env=dict(os.environ,DISPLAY="",QT_QPA_PLATFORM="forbidden"),cwd=folder,capture_output=True,timeout=45)
        assert output.returncode==0,output.stderr
        replay=json.loads(output.stdout)
        assert replay["line"]["samples"]==dock.line and replay["samples_per_segment"]==2
        longer=[angle(1,95),angle(-51,150),angle(117,150)]
        dock.show_segments(dock.snapshot(),longer,"多段路点")
        assert not dock.view.alternate and not pair.isVisible()
        pair.start_action.trigger()
        wait()
        fail=pair.result["cartesian"]["failure"]
        assert pair.result["start"]==list(longer[1]) and fail["code"]=="joint_limit"
        assert "限位" in pair.summary.text() and dock.view.alternate_cursor is None
        assert "没有有效构型" in pair.delta.text()
        count=len(pair.result["cartesian"]["samples"])
        if count>=2:
            pair.swap_action.trigger()
            assert len(dock.line)==count and "有效前段" in dock.label
        assert values()==baseline
        begun,stopped=Event(),Event()
        def gated(*args,**kw):
            begun.set()
            # Wait for cancellation without spending CPU in the user-interface thread.
            stop=kw["cancelled"]
            while not stop():
                stopped.wait(.005)
            stopped.set()
            return compare_paths(*args,**kw)
        with patch("studio.path_correspondence.compare_paths",gated):
            pair.start_action.trigger()
            await_condition(begun.is_set,"比较任务没开始")
            dock.clear_line()
            await_condition(stopped.is_set,"清除后后台未收到取消")
        app.processEvents()
        assert not dock.line and not dock.view.alternate and pair.result is None and values()==baseline
        return dict(platform=app.platformName(),samples_each=81,
                    joint_blocked=sum(r["blocked"] for r in a["samples"]),cartesian_blocked=0,
                    midpoint_separation_mm=gap,joint_mid_q=af["q"],cartesian_mid_q=bf["q"],
                    failed_chord=fail,partial_samples=count,selected_segment_of_polyline=True,
                    paired_cursor_and_native_overlay=True,cli_recomputed_cartesian_samples_exactly=True,
                    cancellation_cleared_stale_results=True,live_clock_control_and_feedback_unchanged=True)
    finally:
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="两条直线窗口 ") as tmp:
        result=check(Path(tmp),args.image)
    text=json.dumps(result,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(text+"\n","utf8")
    print(text)
