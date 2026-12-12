"""通过原生 Qt 图层菜单、游标、键盘和真实渲染像素核对端面切向。"""
import argparse
import ctypes
from ctypes.wintypes import DWORD
import json
from math import radians
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import traceback
from unittest.mock import patch
import xml.etree.ElementTree as ET

import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def exercise(folder,image):
    from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
    from PySide6.QtTest import QTest
    from checks.desktop import await_condition
    from studio.cspace_angles import AngleDialog
    from studio.cspace_differential import local_mapping
    from studio.cspace_tangent_view import COLORS
    from studio.example_workspace import copy_template
    from studio.experiment_movie import _film_font
    from studio.ui import MainWindow
    app=W.QApplication([])
    font=app.font()
    font.setFamily(_film_font(app))
    app.setFont(font)
    errors=[]
    sys.excepthook=lambda *args:errors.append("".join(traceback.format_exception(*args)))
    v2=copy_template(ROOT/"examples/V2_J1_J2",folder/"原装 V2")
    tilted=copy_template(ROOT/"examples/V2_J1_J2",folder/"倾斜基座",prepare=lambda p:
                         p.data["base"].update(pos=[.07,-.05,.53],euler=[1.20,.25,.11]))
    def edit_axis(p,tilt=False):
        path=p.root/p.data["robot"]
        xml=ET.parse(path)
        j=xml.find(".//joint[@name='elbow']")
        if tilt:
            j.set("axis","1 0 0")
        else:
            j.set("range","-3.2 3.2")
            xml.find(".//position[@joint='elbow']").set("ctrlrange","-3.2 3.2")
        xml.write(path,encoding="utf-8")
    bench=copy_template(ROOT/"examples/bench",folder/"伸直与对折夹具",prepare=edit_axis)
    skew=copy_template(ROOT/"examples/bench",folder/"非平行轴",prepare=lambda p:edit_axis(p,True))
    h=MainWindow(v2)
    h.showMaximized()
    h.workspace.select("observe")
    h.physics_timer.stop()
    d=h.show_tool("cspace")
    panel=d.tangents
    report={}

    def toggle_by_keyboard():
        menu=d.layers.menu()
        used=[]
        def choose():
            if menu.isVisible():
                for _ in range(len(menu.actions())+1):
                    if menu.activeAction() is panel.action:
                        break
                    QTest.keyClick(menu,C.Qt.Key_Down)
                used.append(menu.activeAction() is panel.action)
                QTest.keyClick(menu,C.Qt.Key_Return)
        def popup():
            C.QTimer.singleShot(12,menu,choose)
        d.scroll.ensureWidgetVisible(d.layers)
        d.window().activateWindow()
        QTest.qWait(20)
        d.layers.setFocus()
        menu.aboutToShow.connect(popup)
        QTest.keyClick(d.layers,C.Qt.Key_Space)
        menu.aboutToShow.disconnect(popup)
        QTest.qWait(55)
        assert used==[True],("未从图层菜单用键盘选中切向",used,menu.isVisible())

    def angles(start,end):
        d.angles_action.trigger()
        dlg=next(w for w in d.findChildren(AngleDialog) if w.isVisible())
        for i in range(2):
            for j,point in enumerate((start,end)):
                field=dlg.fields[i][j]
                field.selectAll()
                QTest.keyClicks(field,str(point[i]))
        QTest.mouseClick(dlg.go,C.Qt.LeftButton)
        assert d.frame and panel.result and not dlg.isVisible()

    def state():
        s=h.session
        return (s.clock,s.command_timestamp,s.status,s.engine.data.ctrl.tobytes(),s.engine.data.qpos.tobytes())

    def verify():
        r=panel.result
        expected=[]
        q=dict(zip(r["names"],r["q_rad"]))
        eps=.00005  # Degree step, independent FK via the session engine.
        for i,name in enumerate(r["names"]):
            def pos(sign):
                point={**q,name:q[name]+sign*radians(eps)}
                return np.array(h.session.engine.forward(point)["pos"])
            v=(pos(1)-pos(-1))*(1000/(2*eps))
            cells=panel.rows[i]
            assert cells[0].text()==name
            assert np.allclose(r["tangent_mm_per_deg"][name],v,rtol=0,atol=2e-7)
            assert np.allclose([float(cell.text()) for cell in cells[1:]],v,rtol=0,atol=.000501)
            expected.append(v)
        return np.array(expected)

    def picture(vectors):
        plot=panel.plot
        img=plot.grab().toImage().convertToFormat(G.QImage.Format_RGBA8888)
        rgb=np.frombuffer(img.constBits(),np.uint8).reshape(img.height(),img.width(),4)[:,:,:3].astype(int)
        scores=[]
        for vec,color in zip(vectors,COLORS):
            mask=np.max(abs(rgb-G.QColor(color).getRgb()[:3]),axis=2)<22
            y,x=np.where(mask)
            assert len(x)>9
            direction=np.array([x.mean()-img.width()/2,img.height()/2-y.mean()])
            wanted=vec[list(plot.axes)]
            cosine=direction@wanted/(np.linalg.norm(direction)*np.linalg.norm(wanted))
            assert cosine>.96,(direction,wanted,cosine)
            scores.append(round(float(cosine),5))
        return scores

    try:
        await_condition(lambda:d.exposed and d.space is not None,"没有构型图")
        orig=state()
        assert not panel.action.isChecked() and not panel.isVisible()
        original_minimum=d.minimumSizeHint().width()
        # The disabled layer and unchanged selected pose should require no repeated solver work.
        with patch("studio.cspace_differential.local_mapping",wraps=local_mapping) as calls:
            d.demo.click()
            d.seek()
            assert not calls.called
            toggle_by_keyboard()
            assert panel.isVisible()
            assert d.minimumSizeHint().width()<=original_minimum+1
            angles((0,75),(15,75))
            before=calls.call_count
            for _ in range(30):
                d.seek()
                d.sync(h.session.state())
            assert calls.call_count==before
        world=verify()
        assert panel.plot.axes==(0,1) and panel.result["rank"]==2
        scores=picture(world)
        d.slider.setFocus()
        QTest.keyClick(d.slider,C.Qt.Key_Left)
        assert np.allclose(panel.result["q_rad"],d.frame["q"]) and panel.result["q_rad"][0]<radians(15)
        panel.projection.setFocus()
        QTest.keyClick(panel.projection,C.Qt.Key_Home)
        QTest.keyClick(panel.projection,C.Qt.Key_Down)
        QTest.keyClick(panel.projection,C.Qt.Key_Down)
        assert panel.plot.axes==(0,2) and "从侧面" in panel.note.text() and panel.result["rank"]==2
        assert state()==orig
        report["original"]=dict(at_degrees=[15,75],world_mm_per_degree=world.tolist(),arrow_cosines=scores,
                                edge_on_rank=2,unchanged_pose_refreshes=30)
        assert h.open_project(tilted.root/"project.json")
        h._display()
        orig=state()
        panel.projection.setCurrentIndex(0)
        angles((0,75),(15,75))
        world=verify()
        assert np.max(abs(world[:,2]))>2 and panel.plot.axes==(0,2)
        scores=picture(world)
        # A second button used with Space hides the layer without clearing route or cursor.
        close=panel.findChild(W.QToolButton,"configurationTangentClose")
        close.setFocus()
        QTest.keyClick(close,C.Qt.Key_Space)
        assert not panel.isVisible() and panel.result is None and d.line
        toggle_by_keyboard()
        assert np.allclose(panel.result["q_rad"],d.frame["q"])
        d.close()
        assert not d.isVisible()
        h.show_tool("cspace")
        QTest.qWait(30)
        assert panel.isVisible() and np.allclose(verify(),world)
        h.showNormal()
        d.setFloating(False)
        h.resize(910,590)
        h.resizeDocks([d],[267],C.Qt.Horizontal)
        QTest.qWait(70)
        panel.reveal()
        h._display()
        assert state()==orig and not h._render_failed and not errors,errors
        assert d.scroll.horizontalScrollBar().maximum()==0
        assert 225<=panel.width()<=360,(d.width(),panel.size(),h.size())
        assert close.width()>10 and panel.rows[1][3].width()>=panel.fontMetrics().horizontalAdvance("−0.000")-3
        assert not panel.table.visibleRegion().isEmpty()
        reader=d.readout_button
        assert reader.width()>=reader.sizeHint().width(),(reader.text(),reader.width(),reader.minimumWidth(),reader.sizeHint())
        if image:
            assert h.grab().save(str(image))
        report["tilted"]=dict(world_mm_per_degree=world.tolist(),automatic_projection="XZ",arrow_cosines=scores,
                              scroll_button=dict(label=reader.text(),width=reader.width(),hint_width=reader.sizeHint().width()),
                              window_logical_px=h.size().toTuple(),dock_width=d.width(),panel_width=panel.width(),
                              readout_horizontal_scroll=d.scroll.horizontalScrollBar().maximum())
        assert h.open_project(bench.root/"project.json")
        h._display()
        orig=state()
        assert panel.result["posture"]=="extended" and panel.result["rank"]==1
        straight=panel.note.text()
        assert "伸直" in straight and "同一直线" in straight
        verify()
        angles((0,0),(0,180))
        assert panel.result["posture"]=="folded" and panel.result["rank"]==1
        folded=panel.note.text()
        assert "折叠" in folded and "同一直线" in folded
        verify()
        h._transport("reset")
        h._display()
        assert panel.result["posture"]=="extended" and not d.frame
        assert state()[:2]==orig[:2] and state()[3:]==orig[3:]
        report["bench_fixture"]=dict(extended=straight,folded=folded,reset_returns_to_frozen_start=True)
        assert h.open_project(skew.root/"project.json")
        h._display()
        assert panel.result is None and not panel.table.isVisible() and "平行" in panel.note.text()
        assert not errors,errors
        report.update(qt=app.platformName(),screen_scale=h.devicePixelRatioF(),read_only=True,
                      menu_keyboard=True,unsupported=panel.note.text(),slot_errors=errors)
        return report
    finally:
        h.close()


def native(folder,image):
    from portable_gui_launcher import PrivateDesktop
    with PrivateDesktop() as desk:
        env=dict(os.environ,ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"),QT_SCALE_FACTOR="1.5",QT_QPA_PLATFORM="windows")
        args=["-B","-X","utf8",Path(__file__).resolve(),"--worker",folder]
        if image:
            args+=["--image",image.resolve()]
        desk.start(Path(sys.executable).with_name("pythonw.exe"),args,folder,env)
        assert desk.kernel.WaitForSingleObject(desk.proc,40000)==0,"原生切向图检查超时"
        code=DWORD()
        desk.kernel.GetExitCodeProcess(desk.proc,ctypes.byref(code))
        error=folder/"error.txt"
        assert not error.exists() and code.value==0,error.read_text("utf8") if error.exists() else code.value
        return json.loads((folder/"result.json").read_bytes())


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    p.add_argument("--offscreen",action="store_true")
    p.add_argument("--report",type=Path)
    p.add_argument("--image",type=Path)
    opts=p.parse_args()
    if opts.worker:
        try:
            result=exercise(opts.worker,opts.image)
            (opts.worker/"result.json").write_text(json.dumps(result),"utf8")
        except BaseException:
            (opts.worker/"error.txt").write_text(traceback.format_exc(),"utf8")
            raise
    else:
        with TemporaryDirectory(prefix="ArmStudio 局部切向 ") as tmp:
            work=Path(tmp)
            if opts.offscreen:
                os.environ.update(QT_QPA_PLATFORM="offscreen",ARMSTUDIO_SETTINGS_DIR=str(work/"设置"))
                try:
                    result=exercise(work,opts.image)
                except BaseException:
                    traceback.print_exc()
                    raise
            else:
                result=native(work,opts.image)
            if opts.report:
                opts.report.write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n","utf8")
            print(json.dumps(result,ensure_ascii=True))
