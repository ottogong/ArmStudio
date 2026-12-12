"""从 V2 构型图的真实路点按钮复验原角度、连接段、旧稿和版本失效。"""
import argparse
import json
from math import dist,radians
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))


def run(folder,image):
    os.environ['ARMSTUDIO_SETTINGS_DIR']=str(folder/'个人设置')
    os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
    import mujoco
    from PySide6 import QtCore as C,QtWidgets as W
    from PySide6.QtTest import QTest
    from checks.desktop import await_condition as wait
    from studio.example_workspace import copy_template
    from studio.experiment_movie import _film_font
    from studio.ui import MainWindow
    from studio.v2_practice import detour_post
    from studio.waypoints import Plan
    from studio.waypoint_strip import check_append_route
    app=W.QApplication.instance() or W.QApplication([])
    font=app.font(); font.setFamily(_film_font(app)); app.setFont(font)
    project=copy_template(APP/'examples/V2_J1_J2',folder/'我的构型练习',prepare=detour_post)
    host=MainWindow(project)
    host.resize(1190,750)
    host.show()
    host.workspace.select('observe')
    host.physics_timer.stop()
    session=host.session
    def state():
        d=session.engine.data
        return (session.clock,session.status,session.command_timestamp,session.trajectory_active,
                d.qpos.tobytes(),d.qvel.tobytes(),d.ctrl.tobytes())
    try:
        planner=host.show_tool('planning')
        planner.search_button.click()
        wait(lambda:planner.worker is None,'原始规划未完成')
        result=planner.result
        assert result.code=='detour' and len(result.points)==3
        planner.cspace_button.click()
        dock=host.configuration_dock
        goal=result.points[-1]; midpoint=result.points[1]
        store=dock.store_btn
        def click_store():
            assert store.isEnabled()
            QTest.mouseClick(store,C.Qt.LeftButton)
            return host.statusBar().currentMessage()
        def display(q):
            space=dock.snapshot()
            dock.show_segments(space,[space.start,tuple(q[n] for n in space.names)],'点选构型')
        # Omitting the bend asks for a direct connection, even on a free previewed path.
        baseline=state()
        assert not dock.frame['blocked'] and dock.label=='规划绕行'
        first=click_store()
        assert '首段' in first and 'survey_post' in first and 'waypoints' not in host.workbenches,first
        assert baseline==state()
        # The feedback can be far behind an already-issued command, even with physics paused.
        for n,q in goal.items():session.set_target(n,q)
        display(goal)
        lag=click_store()
        assert '现场反馈到首段' in lag and 'survey_post' in lag and 'waypoints' not in host.workbenches,lag
        session.reset()
        dock.sync(session.state())
        baseline=state()
        start={n:v['target'] for n,v in session.joints().items() if v['target'] is not None}
        assert set(start)=={'J1','J2'}
        display(midpoint)
        assert '草稿第 1 点' in click_store()
        fresh=host.workbenches['waypoints']
        assert fresh.retained and fresh.path is None and fresh.dirty and fresh.plan().points[0][1]==midpoint
        assert not list((project.root/'motions').glob('*.waypoints.json'))
        host.tip_drag.strip.undo.trigger()
        assert not fresh.table.rowCount() and not fresh.dirty and not fresh.drafts.store.path.exists()
        original=project.root/'motions'/'先前已存.waypoints.json'
        original.parent.mkdir(exist_ok=True)
        limits={'J1':{'speed':.6}}
        Plan(session.waypoint_model(),[(.4,start.copy())],limits).save(original)
        source_bytes=original.read_bytes()
        table=host.show_tool('waypoints',draft=True)
        assert table.open_path(original)
        display(goal)
        previous=click_store()
        assert '上一路点' in previous and 'survey_post' in previous and not table.dirty,previous
        assert len(table.plan().points)==1 and source_bytes==original.read_bytes()
        # A blocked sample itself is also rejected before changing a persisted table.
        dock.hit_action.trigger()
        assert '所选构型受阻' in click_store() and len(table.plan().points)==1

        planner=host.show_tool('planning')
        planner.search_button.click()
        wait(lambda:planner.worker is None,'重新搜索未完成')
        planner.cspace_button.click()
        index=next(i for i,p in enumerate(dock.line) if tuple(p['q'])==tuple(midpoint[n] for n in dock.names))
        dock.slider.setValue(index)
        assert '草稿第 2 点' in click_store() and table.plan().points[-1][1]==midpoint
        assert table.dirty and table.drafts.store.path.is_file() and original.read_bytes()==source_bytes
        dock.slider.setValue(dock.slider.maximum())
        assert '草稿第 3 点' in click_store() and table.plan().points[-1][1]==goal
        assert [p for _,p in table.plan().points]==[start,midpoint,goal] and table.limits==limits
        if image:
            dock.map_btn.click()
            wait(lambda:dock.future is None,'构型碰撞图未完成')
            host._display()
            app.processEvents()
            assert host.grab().save(str(image))
        # Exercise real mouse picking and the delayed selection update.
        canvas=dock.view.canvas
        target=(radians(66.9),radians(82.7))
        pixel=canvas.pixel(target).toPoint()
        QTest.mouseClick(canvas,C.Qt.LeftButton,pos=pixel)
        wait(lambda:store.isEnabled() and dock.label=='点选构型','鼠标拾取未更新')
        selected=dict(zip(dock.names,dock.frame['q']))
        assert dist(list(selected.values()),target)<.025
        assert '草稿第 4 点' in click_store() and table.plan().points[-1][1]==selected
        host.tip_drag.strip.undo.trigger()
        assert len(table.plan().points)==3 and table.plan().points[-1][1]==goal
        assert table.path==original and table.dirty and source_bytes==original.read_bytes() and state()==baseline
        new_path=original.with_name('绕开立柱.waypoints.json')
        assert table.save_path(new_path)
        reopened,_=Plan.load(new_path,session.waypoint_model())
        assert reopened.points==[[t,p] for t,p in table.plan().points] and reopened.limits==limits
        assert original.read_bytes()==source_bytes
        # External changes do not accidentally reuse the last cursor or append to the file.
        digest=new_path.read_bytes()
        display(goal)
        session.set_target('J1',start['J1'])
        assert '重新点选' in click_store()
        display(goal)
        model=session.engine.model
        g=model.geom('survey_post').id
        size=model.geom_size[g].copy()
        model.geom_size[g,0]+=.005
        geometry=click_store()
        assert '几何' in geometry,geometry
        model.geom_size[g]=size
        display(goal)
        session.transmission({'payload_kg':.1})
        drive=click_store()
        assert '重新点选' in drive,drive
        assert not table.dirty and len(table.plan().points)==3 and new_path.read_bytes()==digest
        # Real solver feedback beyond an active soft limit must not become an entry segment.
        e=session.engine; j=e._joints['J1']; e.data.qpos[j.q]=j.maximum+.002
        mujoco.mj_forward(e.model,e.data)
        try:check_append_route(session,None,start)
        except ValueError as exc:assert 'J1' in str(exc) and '限位' in str(exc),exc
        else:raise AssertionError('超出实际关节行程的反馈应拦截')
        # Put a 0.2 mm post at one actual elbow housing corner. The ordinary
        # segment checker misses the short central contact, but the chart saw it.
        from studio.v2_practice import add_post
        thin=copy_template(APP/'examples/V2_J1_J2',folder/'窄立柱',prepare=lambda p:
                           add_post(p,'corner_post',(.28803457,.00089181,.176),(.0002,.0002,.002)))
        assert host.open_project(thin.root/'project.json')
        dock=host.show_tool('cspace')
        s=host.session
        space=dock.snapshot()
        a,b=space.start
        target={'J1':radians(35),'J2':b}
        check_append_route(s,None,target)
        dock.show_segments(space,[(a,b),(radians(35),b)],'窄立柱')
        assert not dock.frame['blocked'] and dock.first_blocked is not None
        known=click_store()
        assert '已有受阻采样' in known and 'corner_post' in known and 'waypoints' not in host.workbenches
        # The same dock follows a new project. A third drive must not move just to
        # recreate the frozen feedback represented by the chart's two coordinates.
        r2=copy_template(APP/'examples/Arm500_R2',folder/'带腕的 R2')
        assert host.open_project(r2.root/'project.json')
        dock=host.show_tool('cspace')
        assert not dock.store_btn.isEnabled() and not dock.line
        s2=host.session
        wrist=s2.joints()['J3']['target']
        s2.set_target('J3',wrist+.03)
        space=dock.snapshot()
        dock.show_segments(space,[space.start,space.start],'R2 双轴切片')
        assert not dock.frame['blocked']
        hidden=click_store()
        assert '图外关节 J3' in hidden and 'waypoints' not in host.workbenches,hidden
        s2.reset()
        dock.sync(s2.state())
        r2_table=host.show_tool('waypoints',draft=True)
        r2_table.append_targets({'J3':wrist+.1})
        r2_table.append_targets({'J3':wrist})
        dock.waypoints.click()
        assert 'J3' in dock.message.text() and '无法完整表示' in dock.message.text() and not store.isEnabled()
        return dict(platform=app.platformName(),scale=host.devicePixelRatioF(),model='V2_J1_J2',payload_kg=0,
                    direct_first_rejection=first,feedback_to_command_rejection=lag,previous_point_rejection=previous,
                    selected_mouse_rad=selected,saved_poses_rad=[p for _,p in reopened.points],original_file_unchanged=True,
                    exact_angles_and_undo=True,recovery_draft=True,separately_saved_and_reopened=True,
                    stale_command_rejected=True,geometry_rejection=geometry,drive_rejection=drive,
                    active_limit_rejected=True,fresh_unsaved_first_point=True,project_switch_clears_selection=True,
                    hidden_axis_rejection=hidden,hidden_axis_table_rejected=True,known_thin_contact=known,
                    live_state_unchanged=True)
    finally:
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Discard):
            assert host.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report',type=Path)
    parser.add_argument('--image',type=Path)
    options=parser.parse_args()
    with TemporaryDirectory(prefix='arm-cspace-store-') as tmp:
        result=run(Path(tmp),options.image)
    out=json.dumps(result,ensure_ascii=False,indent=2)
    if options.report:options.report.write_text(out+'\n',encoding='utf8')
    print(out)
