"""实测 Windows 高缩放下的构型图、绘图区和关键按钮是否在屏内、可通过原生桌面操作。"""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def exercise(home,image):
    from PySide6 import QtCore as C, QtWidgets as W
    from PySide6.QtTest import QTest
    from checks.desktop import await_condition
    from studio.ui import MainWindow
    from studio.project import Project
    os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(home/"设置")
    app=W.QApplication.instance() or W.QApplication([])
    h=MainWindow(Project.open(ROOT/"examples/V2_J1_J2").save_as(home/"紧凑桌面"))
    h.showMaximized()
    h.workspace.select("observe")
    h.physics_timer.stop()
    try:
        pad=h.show_tool("gamepad",dock=True)
        d=h.show_tool("cspace")
        await_condition(lambda:d.exposed and not d.visibleRegion().isEmpty(),"构型页没有出现")
        d.demo.click()
        d.make_grid()
        await_condition(lambda:d.grid is not None,"构型网格没有返回",20)
        d.seek()
        app.processEvents()
        results={}
        def rect_tuple(r):
            return [r.x(),r.y(),r.width(),r.height()]
        def visible_hit(widget,pt=None):
            loc=widget.mapToGlobal(pt if pt is not None else widget.rect().center())
            hit=h.childAt(h.mapFromGlobal(loc))
            return h.screen().availableGeometry().contains(loc) and (hit is widget or (hit is not None and widget.isAncestorOf(hit)))
        for name in ("maximized","restored"):
            if name=="restored":
                h.showNormal()
                QTest.qWait(120)
            h._display()
            app.processEvents()
            screen=h.screen().availableGeometry()
            parts={}
            for key,w in (("demo",d.demo),("export",d.exports),("plot",d.view.canvas),("store",d.store_btn),
                          ("cursor",d.slider),("status",d.map_status),("three_d",h.viewport)):
                global_rect=C.QRect(w.mapToGlobal(C.QPoint(0,0)),w.size())
                pt=global_rect.center()
                if key=="plot":
                    pt=w.mapToGlobal(w.plot_rect().center().toPoint())
                hit=h.childAt(h.mapFromGlobal(pt))
                parts[key]=dict(rect=rect_tuple(global_rect),center_visible=screen.contains(pt),
                                instance_hit=(hit is w or (hit is not None and w.isAncestorOf(hit))),
                                visible=w.isVisible())
            r=d.view.canvas.plot_rect()
            primary=("demo","export","plot","store","cursor","three_d")
            assert all(parts[k]["center_visible"] and parts[k]["instance_hit"] for k in primary),(name,parts)
            reader=d.readout_button
            had_scroll=d.scroll.verticalScrollBar().maximum()>0
            if had_scroll:
                assert visible_hit(reader) and reader.text()=="读数"
                QTest.mouseClick(reader,C.Qt.LeftButton)
                app.processEvents()
                assert reader.text()=="回到图" and visible_hit(d.map_status),(name,d.map_status.geometry())
                assert reader.width()>=reader.sizeHint().width(),(name,reader.width(),reader.sizeHint())
                assert all(visible_hit(w) for w in (d.demo,d.slider,d.store_btn,reader))
                QTest.mouseClick(reader,C.Qt.LeftButton)
                app.processEvents()
                assert reader.text()=="读数" and visible_hit(d.exports)
            else:
                assert not reader.isVisible() and visible_hit(d.map_status)
            assert d.scroll.horizontalScrollBar().maximum()==0
            results[name]=dict(screen=rect_tuple(screen),client=rect_tuple(C.QRect(h.mapToGlobal(C.QPoint(0,0)),h.size())),
                               plot_logical_px=[r.width(),r.height()],parts=parts,
                               scroll_to_readouts=had_scroll,all_primary_controls_reachable=True,readouts_reachable=True)
            if image and name=="maximized":
                assert h.grab().save(str(image))
        # Exercise the arrow menu and slider on the actual displayed page.
        d.second_action.trigger()
        assert d.label=="固定第一轴"
        canvas=d.view.canvas
        p=canvas.plot_rect().center().toPoint()
        QTest.mouseClick(canvas,C.Qt.LeftButton,pos=p)
        await_condition(lambda:d.label=="点选构型","构型图点击没有被接收")
        assert h.session.clock==0 and not h.viewport.tools.measuring
        return dict(platform=app.platformName(),scale=h.devicePixelRatioF(),layout=results,
                    preview_click_passed=True,live_clock_s=h.session.clock)
    finally:
        h.close()


if __name__=="__main__":
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument("--report",type=Path)
    a.add_argument("--image",type=Path)
    options=a.parse_args()
    with TemporaryDirectory(prefix="构型紧凑窗口 ") as folder:
        result=exercise(Path(folder),options.image)
    output=json.dumps(result,indent=2,ensure_ascii=False)
    if options.report:
        options.report.write_text(output+"\n","utf8")
    print(output)
