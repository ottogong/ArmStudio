"""录制同起终点的两条真实工作台预览；两条线共用一个进度。"""
from math import degrees,dist
from PySide6 import QtCore as C


def record(host,film):
    from checks.desktop import await_condition
    from studio.v2_practice import prepare,activate
    project=host.project.save_as(host.project.root.parent/"双空间对照练习")
    prepare(project,"spaces")
    project.save()
    assert host.open_project(project.root)
    host.display_timer.start()
    activate(host,"spaces")
    dock=host.show_tool("cspace")
    pair=dock.comparison
    await_condition(lambda:pair.result is not None,"尚无两条线路")
    host.resize(1250,795)
    host.resizeDocks([dock],[420],C.Qt.Orientation.Horizontal)
    host.tip_drag.frame_plane(dock.world+pair.other_world,activate=False)
    await_condition(lambda:host.viewport.tools.phase.state()==C.QAbstractAnimation.State.Stopped,"相机未到位")
    host._display()
    assert host.session.engine.drive_config["payload_kg"]==0 and host.session.clock==0
    initial=host.session.engine.data.ctrl.tobytes(),host.session.engine.data.qpos.tobytes()
    a,b=(pair.result[key]["samples"] for key in ("joint","cartesian"))
    film.layout(host.workspace.view,dock.widget(),split=.63)
    def seek(i):
        dock.slider.setValue(i)
        host._display()
        assert pair.other_frame and pair.other_frame["u"]==i/80
        assert not host._render_failed
    seek(0)
    film.caption("V2   /   同起终点","观察同一副裸臂。两条路线从同一个姿态出发，到达同一个姿态。")
    film.point(dock.slider)
    film.frames(2.8)
    film.caption("V2   /   关节角插值","蓝线保持 J2 为 80°。看右边的水平线，再看左边端面画出的圆弧。")
    for i in range(41):
        seek(i)
        film.frame()
    mid=1000*dist(a[40]["xyz"],b[40]["xyz"])
    assert 123<mid<124 and 34<degrees(b[40]["q"][1]-a[40]["q"][1])<36
    film.poster=film.count
    film.point(pair.delta)
    film.caption("V2   /   半程读数",f"滑块到一半时，两个端面位置相距 {mid:.2f} mm。三角和方框对应同一进度。")
    film.frames(3.4)
    film.caption("V2   /   端面直线","在「当前预览」中选「端面直线」，观察 J2 如何弯曲再伸开。")
    film.point(pair.choice)
    film.frames(1.6)
    pair.choice.setFocus()
    from PySide6.QtTest import QTest
    QTest.keyClick(pair.choice,C.Qt.Key_End)
    assert pair.selected=="cartesian" and dock.slider.value()==40
    seek(40)
    film.frames(1.8)
    for i in range(40,81):
        seek(i)
        film.frame()
    assert dist(a[-1]["xyz"],b[-1]["xyz"])<1e-12
    film.caption("V2   /   终点重合","两个游标在终点重合。立柱旁，关节直线有 4 个采样点接触，端面直线为 0 个。")
    film.point(pair.summary)
    film.frames(4.)
    hits=[sum(r["blocked"] for r in route) for route in (a,b)]
    assert hits==[4,0] and host.session.clock==0
    assert initial==(host.session.engine.data.ctrl.tobytes(),host.session.engine.data.qpos.tobytes())
    return dict(samples_each=len(a),pose_gap_at_50_percent_mm=mid,blocked_samples=hits,
                start_gap_m=dist(a[0]["xyz"],b[0]["xyz"]),end_gap_m=dist(a[-1]["xyz"],b[-1]["xyz"]),
                alternate_selected_with_keyboard=True,feedback_and_drive_unchanged=True,
                simulation_seconds=0.,payload_kg=0.,physical_devices=False)
