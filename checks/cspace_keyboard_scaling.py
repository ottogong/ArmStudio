"""在 Win32 私有桌面从新建练习检查缩放、单点有效路线与键盘构型预览。"""
import argparse
import json
from math import degrees, radians
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import traceback

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def windows_accessibility(hwnd,folder):
    """Read the published Win32 UI Automation tree from a second process."""
    from checks.desktop import await_condition
    script="""
    $ErrorActionPreference = 'Stop'
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    Add-Type -AssemblyName UIAutomationClient
    $root = [Windows.Automation.AutomationElement]::FromHandle([IntPtr]::new(HANDLE))
    $items = $root.FindAll([Windows.Automation.TreeScope]::Descendants,[Windows.Automation.Condition]::TrueCondition)
    $el = $items | Where-Object {$_.Current.Name -like '关节构型图，横轴*'} | Select-Object -First 1
    if (-not $el) { throw 'no cspacePlot in UIA' }
    [ordered]@{name=$el.Current.Name;description=$el.Current.HelpText;focusable=$el.Current.IsKeyboardFocusable} | ConvertTo-Json -Compress
    """
    with subprocess.Popen(["powershell","-NoProfile","-NonInteractive","-Command",script.replace("HANDLE",str(hwnd))],
                          cwd=folder,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          creationflags=subprocess.CREATE_NO_WINDOW) as process:
        try:
            await_condition(lambda:process.poll() is not None,"Windows 辅助功能树读取超时",12)
        finally:
            if process.poll() is None:
                process.kill()
        out,err=process.communicate()
        assert process.returncode==0,err.decode("utf8","replace")
        return json.loads(out.decode("utf-8-sig"))


def exercise(folder,image):
    from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
    from PySide6.QtTest import QTest
    from checks.desktop import await_condition
    from studio.project import Project
    from studio.ui import MainWindow
    app=W.QApplication([])
    host=MainWindow(Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"用户原工程"))
    scale=host.devicePixelRatioF()
    screen=host.screen().availableGeometry()
    # Constrain the normal client on the isolated desktop like a small display.
    width=min(screen.width()-12,round(1366/scale))
    height=min(screen.height()-42,round(768/scale)-39)
    host.resize(width,height)
    host.show()
    host.activateWindow()
    host.physics_timer.stop()
    QTest.qWait(100)
    def visible(w):
        reg=w.visibleRegion()
        assert not reg.isEmpty(),(w.objectName(),w.size(),reg)
        center=reg.boundingRect().center()
        hit=W.QApplication.widgetAt(w.mapToGlobal(center))
        assert hit is w or w.isAncestorOf(hit),(w.objectName(),hit)
        return center
    def tab_to(start,target):
        start.setFocus()
        for _ in range(100):
            if target.hasFocus():
                return
            QTest.keyClick(app.focusWidget() or start,C.Qt.Key_Tab)
        raise AssertionError(f"Tab 无法到达 {target.objectName()}")
    try:
        host.findChild(G.QAction,"action_new_experiment").trigger()
        dialog=host._example_library
        dialog.resize(min(width,dialog.width()),min(height,dialog.height()))
        dialog.move(screen.topLeft())
        assert dialog.entry["id"]=="v2_j1_j2"
        dialog.parent_path.setText(str(folder))
        exp=dialog.experiment
        idx=next(i for i in range(exp.count()) if tuple(exp.itemData(i))==("practice","spaces"))
        dialog.scroll.ensureWidgetVisible(exp)
        QTest.qWait(35)
        visible(exp)
        exp.setFocus()
        QTest.keyClick(exp,C.Qt.Key_Home)
        for _ in range(idx):
            QTest.keyClick(exp,C.Qt.Key_Down)
        assert exp.currentIndex()==idx
        gallery_geometry=dialog.size().toTuple()
        clone=dialog.clone
        QTest.mouseClick(clone,C.Qt.LeftButton,pos=visible(clone))
        await_condition(lambda:not dialog.isVisible(),"未创建个人实验")
        dock=host.configuration_dock
        pair=dock.comparison
        await_condition(lambda:pair.result is not None,"练习未开始比较")
        assert host.project.root.parent==folder and host.project.root.name!="用户原工程"
        if dock.isFloating():
            # Include native window chrome in the small-display budget.
            dock.resize(min(dock.width(),width-12),min(dock.height(),height-32))
        (dock if dock.isFloating() else host).activateWindow()
        QTest.qWait(70)
        session=host.session
        def state():
            d=session.engine.data
            return session.clock,session.command_timestamp,d.qpos.tobytes(),d.qvel.tobytes(),d.ctrl.tobytes()
        live=state()
        assert session.clock==0 and "123.76 mm" in pair.delta.text() and dock.slider.value()==40
        if dock.readout_button.isVisible():
            QTest.mouseClick(dock.readout_button,C.Qt.LeftButton,pos=visible(dock.readout_button))
        dock.scroll.ensureWidgetVisible(pair.choice)
        app.processEvents()
        visible(pair.choice)
        pair.choice.setFocus()
        QTest.keyClick(pair.choice,C.Qt.Key_Down)
        assert pair.selected=="cartesian" and dock.slider.value()==40 and "123.76 mm" in pair.delta.text()
        dock.scroll.ensureWidgetVisible(pair.delta,0,0)
        app.processEvents()
        visible(pair.delta)
        for widget in (pair.delta,dock.readout_button,dock.store_btn,dock.demo):
            if widget.isVisible():
                area=C.QRect(widget.mapToGlobal(C.QPoint()),widget.size())
                assert dock.window().frameGeometry().contains(area),(widget.objectName(),area,dock.window().frameGeometry())
                assert screen.contains(area),(widget.objectName(),area,screen)
        if dock.isFloating():
            assert dock.frameGeometry().height()*scale<=768 and dock.frameGeometry().width()*scale<=1366
        if image:
            assert dock.grab().save(str(image))
        # At 159.9° the analytic continuation exceeds the V2 elbow limit on its very first step.
        knots=[(radians(x),radians(159.9)) for x in (-51,117)]
        dock.show_segments(dock.snapshot(),knots,"肘轴限位")
        pair.start_action.trigger()
        await_condition(lambda:pair.result is not None,"限位比较未完成")
        cart=pair.result["cartesian"]
        assert cart["failure"]["code"]=="joint_limit" and len(cart["samples"])==1,cart["failure"]
        assert "没有有效构型" in pair.delta.text() and "有效点到 0.0%" in pair.summary.text()
        pair.choice.setFocus()
        QTest.keyClick(pair.choice,C.Qt.Key_Down)
        assert pair.selected=="cartesian" and dock.frame["q"]==list(knots[0])
        assert not dock.replay.isEnabled() and not dock.recipe_action.isEnabled() and dock.export_action.isEnabled()
        assert "同进度 0%" in pair.delta.text() and "1/1" in dock.message.text()
        QTest.keyClick(pair.choice,C.Qt.Key_Up)
        assert pair.selected=="joint" and dock.slider.value()==0
        dock.slider.setValue(40)
        origin=tuple(dock.frame["q"])
        canvas=dock.view.canvas
        dock.scroll.verticalScrollBar().setValue(0)
        tab_to(dock.view.constraint,canvas)
        iface=G.QAccessible.queryAccessibleInterface(canvas)
        name=iface.text(G.QAccessible.Text.Name)
        assert iface.state().focusable and "J1" in name and "J2" in name
        def key(key,modifier=C.Qt.NoModifier):
            QTest.keyClick(canvas,key,modifier)
        key(C.Qt.Key_Right)
        key(C.Qt.Key_Right,C.Qt.ShiftModifier)
        key(C.Qt.Key_Up)
        await_condition(lambda:dock.label=="点选构型" and not dock.throttle.isActive(),"方向键未选择")
        q=dock.frame["q"]
        assert abs(degrees(q[0]-origin[0])-1.1)<1e-8 and q[1]==dock.space.limits[1][1],(q,origin)
        assert "0.1°" in iface.text(G.QAccessible.Text.Description)
        assert f"{degrees(q[0]):.2f}°" in iface.text(G.QAccessible.Text.Description)
        dock.view.constraint.setCurrentIndex(1)
        key(C.Qt.Key_Left)
        key(C.Qt.Key_Down,C.Qt.ShiftModifier)
        await_condition(lambda:not dock.throttle.isActive(),"固定轴无读数")
        actual=dock.frame["q"]
        assert actual[0]==q[0] and abs(degrees(q[1]-actual[1])-.1)<1e-8
        assert state()==live and not session.trajectory_active
        floating=dock.isFloating()
        uia=windows_accessibility(int(dock.window().winId()),folder) if scale==2.5 else None
        if uia:
            assert uia["focusable"] and "J1 34.10°" in uia["name"] and "0.1°" in uia["name"],uia
        dock.close()
        assert not dock.isVisible() and host.isVisible()
        host.activateWindow()
        await_condition(lambda:app.activeWindow() is host,"关闭构型窗后主窗无焦点")
        host.findChild(G.QAction,"action_configuration_space").trigger()
        assert dock.isVisible() and dock.isFloating()==floating and state()==live
        QTest.qWait(90)
        assert app.activeWindow() is host,"构型工具窗打开或刷新时抢走主窗焦点"
        return dict(platform=app.platformName(),scale=scale,available_logical=screen.size().toTuple(),
                    requested_client_logical=[width,height],actual_client_logical=host.size().toTuple(),
                    gallery_client_logical=gallery_geometry,midpoint_gap_mm=123.76,
                    floating=floating,dock_logical=dock.size().toTuple(),reopened_from_scene_menu=True,
                    reopen_kept_owner_focus=True,
                    windows_ui_automation=uia,
                    short_route_valid_samples=len(cart["samples"]),failure_at_u=cart["failure"]["u"],
                    accessible_name=name,accessible_description=iface.text(G.QAccessible.Text.Description),
                    source_cursor_deg=[degrees(v) for v in origin],keyboard_selected_deg=[degrees(v) for v in actual],
                    readout_hit_test=True,tab_focus=True,live_state_unchanged=True)
    finally:
        host.close()


def run(scale,image):
    from checks.portable_gui_launcher import PrivateDesktop
    with TemporaryDirectory(prefix="构型键盘缩放 ") as name, PrivateDesktop() as desk:
        folder=Path(name)
        args=["-B","-X","utf8",__file__,"--worker",folder]
        if image:
            args+=["--image",image.resolve()]
        env=dict(os.environ,QT_QPA_PLATFORM="windows",QT_SCALE_FACTOR=str(scale),
                 QT_SCALE_FACTOR_ROUNDING_POLICY="PassThrough",ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"))
        desk.start(Path(sys.executable).with_name("pythonw.exe"),args,folder,env)
        assert desk.kernel.WaitForSingleObject(desk.proc,60000)==0,"窗口验收超时"
        result=json.loads((folder/"result.json").read_bytes())
        assert "error" not in result,result
        assert abs(result["scale"]-scale)<1e-8,result
        return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker",type=Path)
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path,help="250% 原生窗口图")
    args=parser.parse_args()
    if args.worker:
        try:
            data=exercise(args.worker,args.image)
        except Exception:
            data={"error":traceback.format_exc()}
        (args.worker/"result.json").write_text(json.dumps(data,ensure_ascii=False),"utf8")
    else:
        results=[run(s,args.image if s==2.5 else None) for s in (1.25,2.,2.5)]
        report=json.dumps(results,ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(report+"\n","utf8")
        print(report)
