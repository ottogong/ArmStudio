"""Record normal Win32 minimize/restore and a controlled main-loop stall in a disposable test GUI."""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep

from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.ui import MainWindow
from studio.project import Project


def exercise(root,image):
    app=W.QApplication.instance()
    p=Project.open(ROOT/"examples/V2_J1_J2").save_as(root/"诊断测试")
    host=MainWindow(p)
    host.physics_timer.stop()
    host.display_timer.stop()
    host.show()
    host.activateWindow()
    QTest.qWait(50)
    h=host.window_health
    action=host.findChild(G.QAction,"action_window_health")
    before=(host.session.clock,host.session.engine.data.ctrl.copy().tobytes(),host.session.command_timestamp)
    assert h.process is None and not (p.root/"experiments"/"窗口诊断").exists()
    def wait(condition,seconds=8):
        end=monotonic()+seconds
        while not condition():
            assert monotonic()<end,(h.notice,h.brief)
            app.processEvents()
            sleep(.006)
    def records(path):
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_bytes().splitlines() if line.endswith(b"}")]
    def sampled(condition):
        return any(condition(r) for r in records(h.path) if r["event"]=="sample")
    result=dict(platform=app.platformName(),scale=host.devicePixelRatioF(),physical_devices=False)
    try:
        pad=host.show_tool("gamepad")
        action.trigger()
        d=h.dialog
        assert d and d.isVisible()
        if app.platformName()!="windows":
            d.begin.click()
            assert h.process is None and "Windows" in h.notice
            return dict(unsupported_backend_explained=True)
        d.duration.setCurrentIndex(0)
        d.begin.click()
        assert h.process
        wait(lambda: sampled(lambda r:"gamepad" in r["windows"] and r["windows"]["gamepad"]["responded"]))
        d.hide()
        for i in range(3):
            sequence=max(r.get("sample",0) for r in records(h.path))
            pad.showMinimized()
            wait(lambda: sampled(lambda r:r["sample"]>sequence and r["windows"].get("gamepad",{}).get("minimized")))
            QTest.qWait(230)
            pad.showNormal()
            sequence=max(r.get("sample",0) for r in records(h.path))
            wait(lambda: sampled(lambda r:r["sample"]>sequence and
                                 r["windows"].get("gamepad",{}).get("minimized") is False))
        assert not any(r["event"]=="sample" and any(not w["responded"] for w in r["windows"].values())
                       for r in records(h.path))
        # Intentionally pause only this disposable Qt thread. The external observer
        # must keep writing while the app cannot service its heartbeat or WM_NULL.
        prior=sum(r["event"]=="sample" for r in records(h.path))
        sleep(2.3)
        during=records(h.path)
        assert sum(r["event"]=="sample" for r in during)>prior
        assert any(r["event"]=="sample" and not r["windows"]["main"]["responded"] for r in during)
        wait(lambda: any(r["event"]=="sample" and r["sample"]>during[-1]["sample"]
                         and r["windows"]["main"]["responded"] for r in records(h.path)))
        pad.release_control()
        host.gamepad_dock.attach(pad)
        wait(lambda:sampled(lambda r:r["layout"]=="docked" and r["windows"]["main"]["responded"]
                            and "gamepad" not in r["windows"]))
        action.trigger()
        QTest.mouseClick(d.end,C.Qt.MouseButton.LeftButton)
        wait(lambda:h.process is None)
        assert "第一次超时" in d.info.toPlainText(),d.info.toPlainText()
        if image:
            assert d.grab().save(str(image))
        rows=records(h.path)
        end=rows[-1]
        assert end["reason"]=="user" and end["summary"]["main"]["timeouts"]>0
        result.update(samples=end["samples"],controlled_stall_s=2.3,summary=end["summary"],
                      report_while_gui_blocked=True,max_heartbeat_age_ms=end["max_heartbeat_age_ms"])
        assert all(not (set(r)&{"axis","keyboard","keystrokes","file","path","title","hwnd","pid"}) for r in rows)
        assert before==(host.session.clock,host.session.engine.data.ctrl.copy().tobytes(),host.session.command_timestamp)
        # Bounded duration, stop on project switch, stop when app closes.
        h.start(4)
        wait(lambda:h.process is None,9)
        assert records(h.path)[-1]["reason"]=="duration"
        h.start(12)
        first=h.path
        wait(lambda:sampled(lambda r:bool(r["windows"])))
        nextp=Project.open(ROOT/"examples/V2_J1_J2").save_as(root/"第二个工程")
        assert host.open_project(nextp.root)
        wait(lambda:h.process is None)
        assert records(first)[-1]["reason"]=="project_changed"
        action.trigger()
        assert not h.path
        h.start(12)
        wait(lambda:sampled(lambda r:bool(r["windows"])))
        last=h.path
        assert host.close()
        wait(lambda:h.process is None)
        assert records(last)[-1]["reason"]=="closing"
        result.update(no_startup_logging=True,has_no_input_values=True,normal_minimize_cycles=3,
                      real_controls_unchanged=True,docked_uses_main_only=True,timeout_then_recovered=True,
                      duration_stops=True,switch_stops=True,close_stops=True)
        return result
    finally:
        if host.isVisible():
            host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as td:
        folder=Path(td)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"settings")
        app=W.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        result=json.dumps(exercise(folder,args.image),ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(result+"\n",encoding="utf8")
        print(result)
