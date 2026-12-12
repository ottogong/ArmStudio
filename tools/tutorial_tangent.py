"""用实际路线游标录下固定 J2 时改变的世界坐标局部切向。"""
from math import atan2, degrees, radians

import numpy as np
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest


def record(host,film):
    from checks.desktop import await_condition
    host.resize(1290,800)
    dock=host.show_tool("cspace")
    dock.setFloating(False)
    host.resizeDocks([dock],[448],C.Qt.Horizontal)
    dock.demo.click()
    await_condition(lambda:host.viewport.tools.phase.state()==C.QAbstractAnimation.State.Stopped,"相机未到位")
    viewport=host.viewport
    # A single wheel notch keeps the base and the last tangent tip inside the shot.
    center=viewport.rect().center()
    wheel=G.QWheelEvent(C.QPointF(center),C.QPointF(viewport.mapToGlobal(center)),C.QPoint(),C.QPoint(0,-120),
                        C.Qt.NoButton,C.Qt.NoModifier,C.Qt.ScrollPhase.NoScrollPhase,False)
    W.QApplication.sendEvent(viewport,wheel)
    host._display()
    panel=dock.tangents
    s=host.session
    assert s.clock==0 and s.engine.drive_config["payload_kg"]==0
    initial=s.engine.data.qpos.tobytes(),s.engine.data.ctrl.tobytes(),s.command_timestamp
    rows=dock.line
    angles=np.degrees([f["q"] for f in rows])
    xyz=np.array(dock.world)
    assert angles.shape==(81,2) and np.allclose(angles[[0,80]],[[30,95],[110,95]])
    assert np.ptp(angles[:,1])<1e-10 and not any(f["blocked"] for f in rows)
    axis=host.tip_drag.arm
    radial=xyz-axis.center
    radii=np.linalg.norm(radial,axis=1)
    assert np.ptp(radii)<1e-10
    dock.slider.setFocus()
    QTest.keyClick(dock.slider,C.Qt.Key_Home)
    host._display()
    assert dock.slider.value()==0 and not panel.action.isChecked()
    film.layout(viewport,dock.view,split=.56)
    film.caption("V2 裸臂   /   同一段运动","J2 固定在 95°。右图是一条横线，左图是端面走过的圆弧。")
    film.point(dock.view.canvas,dock.view.canvas.pixel(rows[40]["q"]).toPoint())
    film.frames(2.5)
    film.caption("构型图   /   图层","打开「图层」，选择「每转一度，端面往哪走」。")
    menu=dock.layers.menu()
    menu.popup(dock.layers.mapToGlobal(dock.layers.rect().bottomLeft()))
    W.QApplication.processEvents()
    # Preserve the real placement of the popup relative to the captured chart.
    _,(x,y,w,h)=film.parts[1]
    scale=min(w/dock.view.width(),h/dock.view.height())
    origin=dock.view.mapFromGlobal(menu.mapToGlobal(C.QPoint()))
    left=x+(w-scale*dock.view.width())/2+origin.x()*scale
    top=y+(h-scale*dock.view.height())/2+origin.y()*scale
    film.parts.append((menu,(left,top,scale*menu.width(),scale*menu.height())))
    click=menu.actionGeometry(panel.action).center()
    film.point(menu,click)
    film.frames(1.9)
    QTest.mouseClick(menu,C.Qt.LeftButton,pos=click)
    W.QApplication.processEvents()
    assert panel.result and panel.plot.axes==(0,1)
    # Keep the whole real chart and tangent readout legible independently of dock scrolling.
    film.pointer=None
    side=708
    top=round(628*dock.view.height()/(dock.view.height()+panel.height()))
    film.parts=[(viewport,(0,0,side-3,628)),(dock.view,(side+3,0,1280-side-3,top-2)),
                (panel,(side+3,top+2,1280-side-3,628-top-2))]
    projected_lengths=[]
    def arrow(widget,painter):
        if widget is not viewport:
            return
        at=np.array(dock.frame["xyz"])
        tangent=np.array(panel.result["tangent_mm_per_deg"]["J1"])
        # A teaching annotation, length deliberately enlarged to 65 mm.
        # The real current viewport camera projects both world points.
        def project(point):
            u,v=viewport.tools.frame.project(point)
            return C.QPointF(u*viewport.width(),v*viewport.height())
        start=project(at)
        end=project(at+.065*tangent/np.linalg.norm(tangent))
        line=C.QLineF(start,end)
        assert line.length()>20 and viewport.rect().contains(end.toPoint())
        projected_lengths.append(line.length())
        unit=(end-start)/line.length()
        normal=C.QPointF(-unit.y(),unit.x())
        blue=G.QColor("#2a84cf")
        for color,width in ((G.QColor("white"),5.5),(blue,3.0)):
            painter.setPen(G.QPen(color,width,C.Qt.SolidLine,C.Qt.RoundCap))
            painter.drawLine(start,end)
        painter.setBrush(blue)
        painter.setPen(G.QPen(G.QColor("white"),1.5))
        painter.drawPolygon(G.QPolygonF([end,end-12*unit+5*normal,end-12*unit-5*normal]))
    film.annotation=arrow
    stops=[]
    def note(i):
        r=panel.result
        tangent=np.array(r["tangent_mm_per_deg"]["J1"])
        assert np.allclose(r["q_rad"],rows[i]["q"]) and np.allclose(r["xyz_m"],xyz[i])
        assert abs(tangent@radial[i])<1e-9
        independent=np.cross(axis.normal,radial[i])*radians(1)*1000
        np.testing.assert_allclose(tangent,independent,atol=2e-9)
        stops.append(dict(index=i,frame=film.count,angles_deg=angles[i].tolist(),world_mm=(xyz[i]*1000).tolist(),
                          j1_tangent_mm_per_deg=tangent.tolist()))
        return tangent
    note(0)
    film.caption("起点   /   J1 30°","蓝箭头标出 J1 正转时的切线方向，长度已放大。起点处它朝左上。")
    film.frames(2.7)
    def sweep(start,end):
        dock.slider.setFocus()
        for i in range(start+1,end+1):
            QTest.keyClick(dock.slider,C.Qt.Key_Right)
            assert dock.slider.value()==i
            host._display()
            assert not host._render_failed and np.allclose(panel.result["q_rad"],rows[i]["q"])
            film.frame()
    film.caption("沿横线向右   /   J2 不动","右上方游标只向右走。留意左边的蓝箭头怎样随圆弧转动。")
    sweep(0,40)
    mid=note(40)
    q=dict(zip(dock.names,rows[40]["q"]))
    exact=(np.array(s.engine.forward({**q,"J1":q["J1"]+radians(.1)})["pos"])-xyz[40])*1000
    estimate=mid*.1
    assert np.linalg.norm(exact-estimate)<.001
    film.poster=film.count
    film.caption("半程   /   J1 70°",
                 f"此处若 J1 再转 +0.1°，估算 ΔX {estimate[0]:+.3f} mm、ΔY {estimate[1]:+.3f} mm。")
    film.frames(3.4)
    film.caption("从半程到终点   /   世界 XY","继续向右。右下表的 X、Y 变化率在变，J2 仍是 95°。")
    sweep(40,80)
    final=note(80)
    first=np.array(stops[0]["j1_tangent_mm_per_deg"])
    turn=degrees(atan2(np.cross(first,final)@axis.normal,first@final))
    assert abs(turn-80)<1e-8
    film.caption("终点   /   J1 110°","构型图走完 80° 的横线。端面走过圆弧，切线方向也转过 80°。")
    film.frames(3.5)
    assert s.clock==0 and initial==(s.engine.data.qpos.tobytes(),s.engine.data.ctrl.tobytes(),s.command_timestamp)
    return dict(payload_kg=0.,geometry="V2 零附加载荷，小臂型材端面中心",physical_devices=False,
                endpoint_radius_mm=1000*radii[0],tangent_turn_deg=turn,world_projection="XY",stops=stops,
                middle_delta_estimated_mm=estimate.tolist(),middle_delta_exact_fk_mm=exact.tolist(),
                error_norm_mm=float(np.linalg.norm(exact-estimate)),observed_cursor_samples=len(rows),
                annotation="图中蓝色切线标注从实际端面沿局部 J1 正向投影，绘制长度 65 mm",
                minimum_arrow_length_in_viewport_px=min(projected_lengths),live_pose_and_drive_unchanged=True)
