"""录制 V2 构型空间工具的实际双视图，并核对同一场景的无渲染 CLI 输出。"""
import csv
import json
from math import degrees
from pathlib import Path
import subprocess
import sys
from time import monotonic,sleep

import numpy as np
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest
from studio.scene import make_object

ROOT=Path(__file__).resolve().parents[1]


def record(host,film):
    def display():
        W.QApplication.processEvents()
        host._display()
        assert not host._render_failed,host.console.toPlainText()

    def wait_ui(condition,limit=10):
        until=monotonic()+limit
        while not condition():
            W.QApplication.processEvents()
            sleep(.008)
            assert monotonic()<until,"等待构型视图超时"

    def pair_views(dock):
        host.resizeDocks([dock],[510],C.Qt.Orientation.Horizontal)
        display()
        film.layout(host.workspace.view,dock.widget(),split=.55)

    def include_shoulders():
        wait_ui(lambda:host.viewport.tools.phase.state()==C.QAbstractAnimation.State.Stopped)
        view=host.viewport
        at=view.rect().center()
        wheel=G.QWheelEvent(C.QPointF(at),C.QPointF(view.mapToGlobal(at)),C.QPoint(),C.QPoint(0,-120),
                            C.Qt.NoButton,C.Qt.NoModifier,C.Qt.ScrollPhase.NoScrollPhase,False)
        W.QApplication.sendEvent(view,wheel)
        display()

    def bare_and_frozen():
        session=host.session
        assert session.engine.drive_config["payload_kg"]==0 and session.clock==0
        assert list(session.joints())==["J1","J2"]
        return session.engine.data.qpos.copy(),session.engine.data.ctrl.copy(),session.command_timestamp

    def unchanged(before):
        session=host.session
        assert session.clock==0 and session.command_timestamp==before[2]
        np.testing.assert_array_equal(session.engine.data.qpos,before[0])
        np.testing.assert_array_equal(session.engine.data.ctrl,before[1])

    initial=bare_and_frozen()
    host.resize(1280,705)
    display()
    action=host.findChild(G.QAction,"action_configuration_space")
    menu=next(m for m in action.associatedObjects() if isinstance(m,W.QMenu))
    menu.popup(host.menuBar().mapToGlobal(host.menuBar().actionGeometry(menu.menuAction()).bottomLeft()))
    W.QApplication.processEvents()
    film.caption("V2   /   双轴构型空间","在「场景」菜单中打开「双轴构型空间」。")
    film.inset(host,menu,276)
    film.point(menu,menu.actionGeometry(action).center())
    film.frames(1.6)
    QTest.mouseClick(menu,C.Qt.LeftButton,pos=menu.actionGeometry(action).center())
    dock=host.configuration_dock
    assert dock.isVisible() and dock.space
    pair_views(dock)
    film.caption("V2   /   小臂端面","零附加载荷。点「只转第一轴」，让 J2 保持不动。")
    film.point(dock.demo)
    film.frames(1.7)
    film.click(dock.demo)
    include_shoulders()
    qs=np.asarray([r["q"] for r in dock.line])
    xyz=np.asarray(dock.world)
    assert len(qs)==81 and np.ptp(qs[:,1])<1e-12
    assert not any(r["blocked"] for r in dock.line)
    axis=host.tip_drag.arm
    radius=np.linalg.norm(xyz-axis.center,axis=1)
    assert np.ptp(radius)<1e-9
    sag=float(np.linalg.norm(xyz[len(xyz)//2]-(xyz[0]+xyz[-1])/2))
    assert sag>.04
    film.caption("V2   /   两幅图读同一动作",f"左边端面画圆弧。右边 J2 始终是 {degrees(qs[0,1]):.0f}°，所以轨迹是横线。")
    film.point(dock.view.canvas,dock.view.canvas.pixel(qs[len(qs)//2]).toPoint())
    film.frames(2.55)
    film.caption("V2   /   同步游标","点「播放」。右边的方框与左边的半透明手臂指向同一个采样点。")
    film.click(dock.replay)
    assert dock.play_started is not None
    started=monotonic()
    cursors=[]
    while dock.play_started is not None:
        assert monotonic()-started<7
        display()
        i=dock.slider.value()
        np.testing.assert_allclose(dock.frame["q"],dock.view.cursor,atol=1e-12)
        np.testing.assert_allclose(dock.frame["xyz"],xyz[i],atol=1e-12)
        cursors.append(i)
        if film.poster==0 and .42*dock.slider.maximum()<=i<=.8*dock.slider.maximum():
            film.poster=film.count
        film.frame()
        delay=started+len(cursors)/15-monotonic()
        if delay>0:
            sleep(delay)
    assert len(set(cursors))>=16 and dock.slider.value()==dock.slider.maximum(),cursors
    assert film.poster>0
    film.caption("V2   /   读世界坐标",f"J1 从 {degrees(qs[0,0]):.0f}° 到 {degrees(qs[-1,0]):.0f}°，端面半径保持 {radius[0]*1000:.1f} mm。")
    film.point(dock.message)
    film.frames(2.15)
    unchanged(initial)

    # Use a second temporary project to show precisely when a wall enters the scene.
    wall_project=host.project.save_as(host.project.root.parent/"V2 固定障碍演示")
    wall=make_object("wall","obstacle")
    wall.update(size=[.03,.03,.22],pos=[.145,-.005,.11],rgba=[.77,.42,.18,1.])
    wall_project.data["scene"].append(wall)
    wall_project.save()
    assert host.open_project(wall_project.root/"project.json")
    before_grid=bare_and_frozen()
    dock=host.show_tool("cspace")
    pair_views(dock)
    dock.demo.click()
    include_shoulders()
    film.caption("V2   /   加入桌面障碍物","切到带一根障碍柱的同款裸臂。点「碰撞图」检查关节范围。")
    film.point(dock.map_btn)
    film.frames(1.9)
    film.click(dock.map_btn)
    wait_ui(lambda:dock.view.grid is not None)
    display()
    grid=dock.view.grid[2]
    checked=grid.size
    hits=int(np.count_nonzero(grid==1))
    assert grid.shape==(61,61) and 0<hits<checked and not np.any(grid<0)
    film.caption("V2   /   读碰撞网格",f"红格是采样时发生接触的姿态。本次 {checked} 个格点有 {hits} 个接触。")
    blocked=[i for i,row in enumerate(dock.line) if any("wall" in c["pair"] for c in row["contacts"])]
    assert len(blocked)>2
    mid=blocked[len(blocked)//2]
    film.point(dock.view.canvas,dock.view.canvas.pixel(dock.line[mid]["q"]).toPoint())
    film.frames(2.25)
    film.caption("V2   /   定位接触","路线上的红叉是受阻采样。在「清除」的箭头里定位首个受阻构型。")
    assert len(dock.view.blocked_samples)==sum(row["blocked"] for row in dock.line)
    extra=dock.reset_btn.menu()
    arrow=C.QPoint(dock.reset_btn.width()-3,dock.reset_btn.height()//2)
    film.point(dock.reset_btn,arrow)
    film.frames(.9)
    def choose_hit():
        film.inset(host,extra,294)
        at=extra.actionGeometry(dock.hit_action).center()
        film.point(extra,at)
        film.frames(1.)
        QTest.mouseClick(extra,C.Qt.LeftButton,pos=at)
    C.QTimer.singleShot(70,choose_hit)
    QTest.mousePress(dock.reset_btn,C.Qt.LeftButton,pos=arrow)
    QTest.mouseRelease(dock.reset_btn,C.Qt.LeftButton,pos=arrow)
    wait_ui(lambda:dock.slider.value()==dock.first_blocked)
    mid=dock.slider.value()
    pair_views(dock)
    film.caption("V2   /   首个受阻姿态","时间轴已停在首次受阻的采样点。左边红叉与右边的游标对应。")
    film.point(dock.message)
    display()
    assert dock.frame["blocked"]
    pair_name=next(r["pair"] for r in dock.frame["contacts"] if "wall" in r["pair"])
    film.frames(1.6)

    report_file=film.path.with_name("headless-result.json")
    csv_file=film.path.with_name("v2-cspace-path.csv")
    command=[sys.executable,"-B","-X","utf8",str(ROOT/"main.py"),str(wall_project.root/"project.json"),
             "--cspace","--no-render","--start-deg",*[f"{degrees(q):.12g}" for q in qs[0]],
             "--end-deg",*[f"{degrees(q):.12g}" for q in qs[-1]],"--samples",str(len(qs)),
             "--grid","61","61","--output",str(report_file),"--csv",str(csv_file)]
    subprocess.run(command,cwd=wall_project.root,check=True,timeout=35,capture_output=True)
    raw=json.loads(report_file.read_bytes())
    assert raw["format"]=="armstudio.cspace/v1" and raw["units"]=={"joint":"rad","position":"m"}
    np.testing.assert_array_equal(raw["grid"]["values"],grid)
    with csv_file.open(encoding="utf-8-sig",newline="") as stream:
        rows=list(csv.DictReader(stream))
    assert len(rows)==len(qs)
    exported=np.array([[float(r[k]) for k in ("x_m","y_m","z_m")] for r in rows])
    np.testing.assert_allclose(exported,dock.world,atol=1e-10)
    np.testing.assert_array_equal([int(r["blocked"]) for r in rows],[int(r["blocked"]) for r in dock.line])
    X,Y,Z=exported[mid]
    film.caption("V2   /   无渲染导出   ·   --cspace --csv",
                 f"同一行 CSV 的世界坐标是 ({X:.4f}, {Y:.4f}, {Z:.4f}) m，与视口一致。")
    film.point(dock.message)
    film.frames(2.8)
    unchanged(before_grid)
    return dict(payload_kg=0.,tip="小臂型材端面中心",world_radius_mm=float(radius[0]*1000),
                chord_sag_mm=sag*1000,clean_path_samples=len(qs),clean_path_contacts=0,
                start_deg=np.rad2deg(qs[0]).tolist(),end_deg=np.rad2deg(qs[-1]).tolist(),
                distinct_playback_cursors=len(set(cursors)),grid_shape=list(grid.shape),
                sampled_contacts=hits,selected_index=mid,contact_pair=pair_name,
                cli_path_csv=csv_file.name,matching_export_rows=len(rows),cli_grid_matches_ui=True,
                max_xyz_difference_m=float(np.max(np.abs(exported-np.asarray(dock.world)))),
                selected_world_m=[X,Y,Z],live_qpos_and_ctrl_unchanged=True,physical_devices=False)
