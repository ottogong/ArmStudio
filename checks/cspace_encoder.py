"""在 Windows 私有桌面核对 3D、构型图与双轴 RX 的同帧读数。只打开 pySerial 的 loop://。"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
import json
from math import degrees, radians
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import traceback
from unittest.mock import patch

HERE=Path(__file__).resolve()
ROOT=HERE.parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(HERE.parent))  # Windows embeddable python uses an explicit ._pth.


def run(work):
    import numpy as np
    import serial
    from PySide6 import QtGui as G, QtWidgets as W
    from PySide6.QtTest import QTest
    from encoder_live import image_data, wait, wire, modal
    from studio.board_feedback import BoardFeed
    from studio.cspace_view import ENCODER
    from studio.encoder_live_widgets import CalibrationDialog
    from studio.encoder_recording import RxLog
    from studio.project import Project
    from studio.ui import MainWindow

    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    assert app.platformName()=="windows"
    project=Project.open(ROOT/"examples/V2_J1_J2").save_as(work/"裸臂")
    host=MainWindow(project)
    host.show()
    host.display_timer.stop()
    arm=host.session
    arm.set_target("J1",radians(60))
    def physics():
        d=arm.engine.data
        return (arm.clock,arm.command_timestamp,d.qpos.tobytes(),d.qvel.tobytes(),d.ctrl.tobytes())
    original=physics()
    opened=[]
    real_port=serial.serial_for_url
    def open_software(url,*args,**opts):
        assert url=="loop://",url
        opened.append(url)
        return real_port(url,*args,**opts)
    results={}
    def display():
        host._display()
        assert not host._render_failed,host.console.toPlainText()
    def missing(reason):
        display()
        assert dock.view.encoder is None and host.tip_drag.encoder is None
        assert reason in dock.encoder_info.text(),(reason,dock.encoder_info.text())
        assert ("encoder","编码器") not in dock.view.canvas.legend_items()
        results.setdefault("hidden",[]).append(dock.encoder_info.text())
    def same(source):
        display()
        q=dock.view.encoder
        actual=tuple(host.tip_drag.encoder[0][n] for n in dock.names)
        assert source in dock.encoder_info.text() and q==actual
        assert ("encoder","编码器") in dock.view.canvas.legend_items()
        np.testing.assert_allclose(arm.engine.forward(dict(zip(dock.names,q)))["pos"],
                                   enc.sample["observed_xyz"][-1],atol=1e-10,rtol=0)
        delta=[degrees(v-arm.joints()[n]["value"]) for n,v in zip(dock.names,q)]
        for n,v in zip(dock.names,delta):
            assert abs(v-enc.sample["delta_deg"][n])<1e-10
            assert f"Δ{n} {v:+.2f}°" in dock.encoder_info.text()
        return dict(source=source,observed_deg=list(map(degrees,q)),delta_deg=delta,tip_m=enc.sample["observed_xyz"][-1])
    def purple(q):
        canvas=dock.view.canvas
        pixmap=canvas.grab()
        image=pixmap.toImage().convertToFormat(G.QImage.Format_RGBA8888)
        a=np.frombuffer(image.constBits(),dtype=np.uint8).reshape(image.height(),image.width(),4)
        point=canvas.pixel(q)*pixmap.devicePixelRatio()
        x,y=round(point.x()),round(point.y())
        region=a[y-13:y+14,x-13:x+14,:3].astype(int)
        rgb=G.QColor(ENCODER).getRgb()[:3]
        return int(np.count_nonzero(np.max(abs(region-rgb),axis=2)<25))

    def calibrate(dlg):
        dlg.identifier.setText("两轴合成 RX 验证台")
        for name,raw,angle,sign in (("J1",16380,30,1),("J2",8000,95,-1)):
            use,field,known,direction=dlg.fields[name]
            use.setChecked(True)
            field.setValue(raw)
            known.setText(str(angle))
            direction.setCurrentIndex(direction.findData(sign))
        dlg.apply()

    try:
        with patch.object(serial,"serial_for_url",new=open_software):
            dock=host.show_tool("cspace")
            wait(lambda:dock.isVisible() and dock.exposed)
            display()
            assert not dock.encoder_action.isChecked()
            dock.encoder_action.trigger()
            missing("等待打开")
            assert opened==[] and "encoder_live" not in host.workbenches
            enc=host.show_tool("encoder_live")
            enc.timer.stop()
            missing("等待选择")
            enc.demo_btn.click()
            wait(lambda:enc.source.seq>=3)
            enc.gap.click()
            enc._display()
            with patch.object(enc.source,"snapshot",wraps=enc.source.snapshot) as reads:
                results["live"]=same("软件回环")
                assert reads.call_count==1,reads.call_count
            QTest.qWait(180)
            missing("断流")
            enc.clear_btn.click()
            missing("等待选择")

            # Reuse an in-memory stand-in for an already connected receive-only monitor.
            # Generate the exact raw log with the same recorder used by the application.
            feed=BoardFeed("QA-RX")
            feed.open()
            enc.follow(feed)
            with patch.object(feed,"snapshot",wraps=feed.snapshot) as reads:
                missing("等待 RX")
                assert reads.call_count==1,reads.call_count
            log=work/"独立双轴 RX.jsonl"
            recorder=RxLog(log,feed,enc.comparison.calibration.sha256,115200)
            def receive(ms,j1=16380,j2=8000,**flags):
                feed.receive((wire(ms,j1,j2,**flags)+"\n").encode("ascii"),monotonic())
            try:
                receive(1000)
                missing("未标定")
                modal(enc.calibrate_btn,CalibrationDialog,calibrate)
                receive(1050,500,8500,i2c_status=4)
                missing("单轴无效")
                receive(1080,500,8500)
                enc._display()
                results["read_only_fixture"]=same("只读串口")
                receive(1500)
            finally:
                recorder.close()
            feed.close()
            missing("已断开")
            enc.load(log)
            wait(lambda:bool(enc.sections))
            missing("未标定")
            modal(enc.calibrate_btn,CalibrationDialog,calibrate)
            enc.slider.setValue(80)
            enc._display()
            dock.setFloating(True)
            dock.resize(320,420)
            app.processEvents()
            results["history"]=same("历史 RX · 只读串口")
            assert results["history"]["observed_deg"]==results["read_only_fixture"]["observed_deg"]
            expected=[504*360/16384,-500*360/16384]
            np.testing.assert_allclose(results["history"]["delta_deg"],expected,atol=1e-8,rtol=0)
            narrow_width=dock.width()
            assert narrow_width<=400 and dock.encoder_info.isVisible(),narrow_width
            # Other tool rows may need horizontal scroll. The optional measurement itself fits
            # in the visible area and must not increase the content's minimum width.
            required_width=dock.box.minimumSizeHint().width()
            label=dock.encoder_info
            assert label.fontMetrics().horizontalAdvance(label.text())+10<dock.width()
            q=dock.view.encoder
            count=purple(q)
            assert count>=10,count
            dock.encoder_action.trigger()
            display()
            assert not dock.encoder_info.isVisible() and dock.view.encoder is None and host.tip_drag.encoder
            assert dock.box.minimumSizeHint().width()>=required_width
            assert purple(q)==0
            dock.encoder_action.trigger()
            same("历史 RX · 只读串口")
            dock.resize(max(400,required_width+24),430)
            app.processEvents()
            assert dock.grab().save(str(work/"overlay.png"))
            display()
            ghost=image_data(host.viewport.image)
            enc.hide()
            missing("等待打开")
            changed=int(np.count_nonzero(ghost!=image_data(host.viewport.image)))
            assert changed>100,changed
            enc.show()
            enc.slider.setValue(50)
            missing("单轴无效")
            enc.slider.setValue(380)
            missing("断流")
            enc.slider.setValue(500)
            enc._display()
            same("历史 RX · 只读串口")
            assert physics()==original
            results.update(canvas_marker_pixels=count,ghost_changed_pixels=changed,
                           narrow_dock_width=narrow_width,body_min_width=required_width,
                           device_scale=dock.devicePixelRatioF(),physics_unchanged=True,
                           rx_snapshots_per_host_display=1,board_connected=False,opened_ports=opened)
            arm.start()
            arm.advance(120)
            arm.pause()
            enc._display()
            moving=results["moving_simulation"]=same("历史 RX · 只读串口")
            assert abs(moving["delta_deg"][0])>.05
            # Rebuilding this same session must invalidate the old calibration even before the monitor ticks.
            arm.transmission({"enabled":not arm.transmission()["enabled"]})
            missing("工程已切换")
            enc.refresh()
            missing("等待选择")
            other=Project.open(ROOT/"examples/bench").save_as(work/"台架")
            assert host.open_project(other.root/"project.json")
            dock=host.show_tool("cspace")
            display()
            assert not dock.encoder_action.isEnabled() and dock.view.encoder is None
            assert opened==["loop://"] and host.tip_drag.encoder is None
            results["incompatible_project_disabled"]=True
    finally:
        host.close()
    return results


def launch(work):
    from portable_gui_launcher import PrivateDesktop
    env=dict(os.environ,QT_QPA_PLATFORM="windows",QT_SCALE_FACTOR="1.5",ARMSTUDIO_SETTINGS_DIR=str(work/"设置"))
    with PrivateDesktop() as desk:
        desk.start(sys.executable,["-B","-X","utf8",HERE,"--worker",work],work,env)
        assert desk.kernel.WaitForSingleObject(desk.proc,60000)==0,"私有桌面检查超时"
        code=wt.DWORD()
        desk.kernel.GetExitCodeProcess(desk.proc,ct.byref(code))
        desk.kernel.CloseHandle(desk.proc)
        desk.proc=None
    message=(work/"result.json").read_text("utf8")
    assert code.value==0,message
    return json.loads(message)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path)
    args=parser.parse_args()
    if args.worker:
        path=args.worker/"result.json"
        try:
            path.write_text(json.dumps(run(args.worker),ensure_ascii=False),"utf8")
        except BaseException:
            path.write_text(traceback.format_exc(),"utf8")
            raise
    else:
        with TemporaryDirectory(prefix="构型编码器同帧 ") as tmp:
            work=Path(tmp)
            message=json.dumps(launch(work),ensure_ascii=False,indent=2)
            if args.report:
                args.report.write_text(message+"\n","utf8")
            if args.image:
                shutil.copyfile(work/"overlay.png",args.image)
            print(message)
