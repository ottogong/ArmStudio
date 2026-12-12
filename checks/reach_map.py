"""以 CAD 独立坐标链、双滑台障碍及 R2 四轴验证工作空间采样和桌面操作。"""
import csv
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.collision_planning import FrozenScene
from studio.control import Session
from studio.project import Project
from studio.reach_map import configurations, sample
from studio.ui import MainWindow
from v1 import preview_point


def science():
    with Session.load(ROOT/"examples/V1_B125") as arm:
        sc=FrozenScene(arm)
        motion=arm.engine.data.qpos.copy()
        data=sample(sc,4096)
        sub=data.section(pitch=.010)
        # Derive the TCP once from the machinist's final STEP jaw extents in the CAD frame.
        cad=json.loads((ROOT/"evidence/v1-cad.json").read_text("utf8"))
        a,b=(cad["jaw_local_bounds_mm"][k] for k in ("微张夹爪 左爪","微张夹爪 右爪"))
        tcp=np.array(cad["frame_j2_local_to_cad_mm"])@np.array([min(a[3],b[3]),(a[1]+b[4])/2,(a[2]+a[5]+b[2]+b[5])/4,1])
        expected=np.array([preview_point(tcp[:3],2,*q) for q in data.q])
        error=np.linalg.norm(1000*data.xyz-expected,axis=1).max()
        assert error<.003 and np.ptp(data.xyz[:,2])<1e-12
        assert np.array_equal(arm.engine.data.qpos,motion) and arm.clock==0
        assert len(sub.indices)==len(data.q) and len(sub.cells)>2000
        assert any(c.blocked and c.clear for c in sub.cells.values())
        nearest,gap=sub.nearest_clear(sc.objects["marker"])
        independent=min(np.linalg.norm(p-sc.objects["marker"]) for p,h in zip(data.xyz,data.reasons) if not h)
        assert abs(gap-independent)<1e-12 and not data.reasons[nearest]
        assert len(data.section(center=.045,thickness=.004).indices)==0
        r=np.linalg.norm(data.xyz[:,:2],axis=1)*1000
        v1=dict(poses=len(data.q),cells_10mm=len(sub.cells),mixed_cells=sum(bool(c.clear and c.blocked) for c in sub.cells.values()),
                sampled_radius_mm=[r.min(),r.max()],tcp_z_mm=data.xyz[0,2]*1000,maximum_cad_fk_error_mm=error,
                sampled_clear_distance_to_marker_center_mm=gap*1000)
        one=sample(FrozenScene(arm,["J2"]),64)
        assert one.q.shape[1]==1 and abs(one.q[:,0].min()-sc.low[1])<1e-12
        stopped=[0]
        def stop():
            stopped[0]+=1
            return stopped[0]>12
        try:
            sample(sc,4096,cancelled=stop)
        except InterruptedError:
            pass
        else:
            raise AssertionError("未中止")
        assert np.array_equal(sc.data.qpos,sc.start_pose)
    with Session.load(ROOT/"examples/Arm500_R2") as arm:
        sc=FrozenScene(arm)
        q=configurations(sc,4096)
        assert np.array_equal(q,configurations(sc,4096)) and np.all(q>=sc.low) and np.all(q<=sc.high)
        data=sample(sc,4096)
        assert not sc.stale(arm) and len(data.q)==4096
        assert len(data.q[0])==4 and any("自由物体接触" in reason for r in data.reasons for reason in r)
        r2=dict(poses=len(data.q),active=sc.names,clear=data.reasons.count(()),blocked=len(data.q)-data.reasons.count(()))
    return dict(v1=v1,r2=r2,cancel_restored_frozen_pose=True)


def desktop(folder):
    project=Project.open(ROOT/"examples/xy_obstacle").save_as(folder/"xy")
    main=MainWindow(project)
    main.show()
    planner=main.show_tool("planning")
    planner.reach_button.click()
    win=planner.reach_window
    win.start.click()
    await_condition(lambda:win.worker is None,"双滑台采样未完成")
    sub=win.section
    assert sub and len(sub.cells)>300
    def pick_cell(key):
        size=win.section.pitch
        pt=win.plot.pixel((key[0]+.5)*size,(key[1]+.5)*size).toPoint()
        QTest.mouseClick(win.plot,C.Qt.MouseButton.LeftButton,pos=pt)
        assert win.plot.selected==key,(key,win.plot.selected)
    pick_cell((0,0))
    assert not win.send.isEnabled() and "barrier" in win.details.text()
    assert win.grab().save(str(ROOT/"evidence/reach-map-xy.png"))
    win.slice_box.click()
    win.level.setValue(60.)
    assert not len(win.section.indices) and not win.export.isEnabled()
    win.level.setValue(32.)
    assert len(win.section.indices)==len(sub.indices)
    win.plane.setCurrentIndex(1)
    assert win.level.prefix().startswith("Y") and len(win.section.indices)<len(sub.indices)
    output=folder/"横切片.csv"
    with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(output),"")):
        win.export.click()
    with output.open(encoding="utf-8-sig") as f:
        rows=list(csv.DictReader(f))
    assert len(rows)==len(win.section.indices) and all(abs(float(r["y_m"]))<=.004+1e-12 for r in rows)
    assert all(abs(float(r["x_m"])+.075-float(r["joint_x_m"]))<1e-10 for r in rows)
    win.plane.setCurrentIndex(0)
    win.slice_box.click()
    pick_cell((-6,3))
    expected=dict(zip(win.data.scene.names,win.data.q[win.chosen]))
    xyz=win.data.xyz[win.chosen].copy()
    assert win.send.isEnabled()
    win.send.click()
    assert all(abs(v-planner.targets()[key])<1e-6 for key,v in expected.items())
    assert not planner.execute.isEnabled() and main.session.clock==0
    planner.line_button.click()
    await_condition(lambda:planner.worker is None,"样本构型的直线路径未返回")
    assert planner.result.ok
    planner.execute.click()
    await_condition(lambda:planner.execution and planner.execution.done,"样本构型未执行完")
    assert not planner.execution.contacts
    measured=np.asarray(main.session.pose()["pos"])
    err=np.linalg.norm(measured-xyz)*1000
    assert err<1.75,err
    win.send.click()
    assert "变化" in win.statusBar().currentMessage()
    v1=Project.open(ROOT/"examples/V1_B125").save_as(folder/"v1")
    main._switch(v1,Session(v1))
    await_condition(lambda:planner.bound is main.session,"换模后未绑定")
    win.start.click()
    await_condition(lambda:win.worker is None,"一代采样未完成")
    assert win.data.scene.names==["J1","J2"]
    mixed=next(k for k,c in win.section.cells.items() if c.clear and c.blocked)
    pick_cell(mixed)
    assert win.send.isEnabled() and win.alternative.isEnabled()
    win.alternative.click()
    assert not win.send.isEnabled() and win.data.reasons[win.chosen]
    win.objects.setCurrentText("marker")
    win.nearest.click()
    assert win.send.isEnabled() and "三维距离" in win.details.text() and win.plot.query is not None
    assert win.grab().save(str(ROOT/"evidence/reach-map-v1.png"))
    assert main.close()
    return dict(xy_sampled=len(sub.indices),path_execution_target_mm=list(xyz*1000),
                actual_xyz_mm=list(measured*1000),execution_error_mm=err,export_slice_rows=len(rows),
                blocked_rejected=True,mixed_postures_separate=True,stale_state_rejected=True)


if __name__=="__main__":
    data=science()
    app=W.QApplication([])
    with TemporaryDirectory() as temp:
        data["desktop"]=desktop(Path(temp))
    text=json.dumps(data,indent=2,ensure_ascii=False)
    (ROOT/"evidence/reach-map.json").write_text(text+"\n",encoding="utf8")
    print(text)
