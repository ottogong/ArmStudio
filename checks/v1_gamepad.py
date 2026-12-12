"""Record Qt keyboard-pad input on the V1 and replay every physics step through the normal editor runner."""
import argparse
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep

import numpy as np
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from studio.project import Project
from studio.teach import export_teach,teach_segments
from studio.ui import MainWindow


def run(temp,install=False):
    src=Project.open(APP/"examples/V1_B125")
    p=src.save_as(temp/"v1")
    host=MainWindow(p)
    host.show()
    W.QApplication.processEvents()
    host.physics_timer.stop()
    def action(n):
        host.findChild(G.QAction,"action_"+n).trigger()
    action("gamepad")
    pad=host.workbenches["gamepad"]
    pad.source.setCurrentIndex(pad.source.findData("sim"))
    bindings={b.axis:b.joint for b in pad._bindings()}
    assert bindings=={"LX":"J1","LY":"J2"} and pad.jog.phase=="off"
    s=host.session
    s.reset()
    history=[]
    original=s.step
    def sample():
        original()
        history.append(np.concatenate((s.engine.data.qpos,s.engine.data.qvel,s.engine.data.ctrl)).copy())
    s.step=sample
    action("teach")
    assert s.teach.active
    pad.start_button.click()
    pad.frequency.stop()
    pad.keyboard.setFocus()
    pad.poll()
    def motion(keys,loops,capture=False):
        for k in keys:QTest.keyPress(pad.keyboard,k)
        for _ in range(loops):
            s.advance(10)
            pad.poll()
        if capture:
            assert pad.jog.phase=="active"
            assert pad.grab().save(str(APP/"evidence/v1-pad-input.png"))
        for k in reversed(keys):QTest.keyRelease(pad.keyboard,k)
        pad.poll()
        pad.poll()  # Second neutral observation rearms the next deliberate hold.
    key=C.Qt.Key
    motion([key.Key_Space,key.Key_D,key.Key_S],24)
    first_feedback={n:float(np.degrees(j["value"])) for n,j in s.joints().items()}
    motion([key.Key_Space,key.Key_A,key.Key_S],13,capture=True)
    pad.close()
    s.advance(110)
    action("teach")
    assert host.grab().save(str(APP/"evidence/v1-gamepad-window.png"))
    expected=np.array(history)
    end=s.clock
    joints={n:float(np.degrees(j["value"])) for n,j in s.joints().items()}
    delta_tcp=np.asarray(s.pose()["pos"])-np.array([-.3249971392536,.00113460464,.0211475682512])
    assert end>.7 and abs(joints["J1"])>2 and abs(joints["J2"])>12 and np.linalg.norm(delta_tcp)>.01
    logfile=s.teach.last_record
    section=teach_segments(logfile)[0]
    assert section["reproducible"] and section["changes"]>70
    script=export_teach(p,logfile,name="recorded_pad_take")
    host._populate_scripts(script.relative_to(p.root).as_posix())
    # The GUI clock also runs during Python process startup. Begin the reproduction comparison
    # at the recorded take's explicit reset, as performed by the generated program itself.
    original_reset=s.reset
    def observe_reset():
        original_reset()
        history.clear()
    s.reset=observe_reset
    history.clear()
    host.physics_timer.start()
    def replay():
        host.run_btn.click()
        t=monotonic()
        while host.runner.active:
            assert monotonic()-t<40
            QTest.qWait(12)
            sleep(.001)
        assert "脚本完成" in host.console.toPlainText()
        np.testing.assert_array_equal(history,expected)
        assert s.clock==end
    replay()
    # Keep a runnable measured take beside the example, with its content-addressed model fingerprint.
    if install:
        dest=src.root/"scripts/02_gamepad_take.py"
        shutil.copyfile(script,dest)
        name=dest.relative_to(src.root).as_posix()
        if name not in src.data["scripts"]:
            src.data["scripts"].append(name)
            src.save()
    else:
        included=src.root/"scripts/02_gamepad_take.py"
        assert included.is_file()
        host._populate_scripts("scripts/02_gamepad_take.py")
        replay()
    host.close()
    return dict(source="Qt keyboard simulator in the V1 gamepad window",actual_hardware=False,
                bindings=bindings,recorded_target_changes=section["changes"],sim_seconds=end,
                compared_physics_steps=len(expected),first_feedback_deg=first_feedback,end_feedback_deg=joints,
                tcp_displacement_mm=float(np.linalg.norm(delta_tcp)*1000),
                max_all_steps_abs_error={"qpos":0,"qvel":0,"ctrl":0},included_script="scripts/02_gamepad_take.py")


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--install-example",action="store_true",help="replace the committed teaching take with this recording")
    args=cli.parse_args()
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory(prefix="v1-pad-") as tmp:
        report=run(Path(tmp),args.install_example)
    data=json.dumps(report,ensure_ascii=False,indent=2)
    (APP/"evidence/v1-gamepad.json").write_text(data+"\n",encoding="utf8")
    print(data)
