"""Learn a raw USB layout through Qt, use its real bridge process in both normal sandbox receivers."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6 import QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.gamepad_trace import RECEIVERS,read_feedback
from studio.joystick_calibration import GuidedAxis, rule
from studio.joystick_bridge import Reading,device_mapping,mapped
from studio.project import Project,atomic_write
from studio.ui import MainWindow
from studio.workbench_joystick import JoystickAssistant


def wait(fn,seconds=12):
    limit=monotonic()+seconds
    while not fn():
        W.QApplication.processEvents()
        QTest.qWait(8)
        if monotonic()>limit:
            raise AssertionError("等待设备桥或沙盒状态超时")


def pure():
    def collect(g,values,stamp):
        for i,x in enumerate(values):
            g.add(dict(token="device",raw_axes=[x],sampled_ns=(stamp+i)*100_000_000))
    capture=GuidedAxis("device",None,"negative")
    collect(capture,[-.96]*5,10)
    assert capture.finish_stage() is None
    collect(capture,[.84]*5,20)
    learned=capture.finish_stage()
    assert learned["invert"] and learned["calibration"]["mode"]=="positive"
    mapping=dict(axes={"RT-LT":learned},enable_button=0)
    hold=mapped(Reading([-.959],[True]),"raw",mapping)[0]["RT-LT"]
    full=mapped(Reading([.84],[True]),"raw",mapping)[0]["RT-LT"]
    assert hold==0 and full==-1
    unstable=GuidedAxis("device",0,"both")
    collect(unstable,[-.07,.08,-.06,.09,-.07],0)
    try:
        unstable.finish_stage()
    except ValueError as exc:
        assert "不稳定" in str(exc)
    else:
        raise AssertionError("不稳定中位被接受")
    return dict(single_ended_rest_output=hold,single_ended_full_output=full,unstable_center_rejected=True)


def exercise(folder,old,old_python):
    project=Project.open(ROOT/"examples/bench").save_as(folder/"控制工程")
    host=MainWindow(project)
    host.display_timer.stop()
    pad=host.show_tool("gamepad")
    src=folder/"fixture.json"
    sample=dict(id=0,token="one",name="软件原始摇杆",guid="fixture-unequal-range",raw_axes=[.02,.18,.5],
                raw_buttons=[False,False,False],standard_axes=None,standard_buttons=None)
    def update(value=.18,pressed=False,*,present=True,token="one",guid=None):
        entry=dict(sample,token=token,guid=guid or sample["guid"],raw_axes=[.02,value,.5],raw_buttons=[False,False,pressed])
        atomic_write(src,json.dumps(dict(devices=[entry] if present else [])).encode("utf8"))
    update()
    args=["-u",str(ROOT/"checks/joystick_bridge.py"),"--fixture-worker",str(src)]
    usb=JoystickAssistant(pad,worker_args=args)
    source=folder/"同一手柄.json"
    usb.output=source
    usb.open_assistant()
    children=[]
    try:
        wait(lambda:"one" in usb.slots)
        usb.devices.setCurrentIndex(1)
        wait(lambda:usb.latest and usb.confirmed_token=="one")
        usb._learn("enable")
        update(pressed=True)
        wait(lambda:usb.enable_button.currentData()==2)
        update()
        usb.findChild(W.QPushButton,"calibrateRawLX").click()
        wizard=usb.raw_wizard
        assert wizard and not usb.start.isEnabled()
        for i in range(10):
            update(.18+(-.006,0,.006)[i%3])
            QTest.qWait(105)
        wait(wizard.accept_stage.isEnabled)
        wizard.accept_stage.click()
        assert wizard.capture.stages[0]=="positive",wizard.status.text()
        update(-.70)
        QTest.qWait(950)
        assert wizard.grab().save(str(ROOT/"evidence/joystick-calibration.png"))
        wizard.accept_stage.click()
        assert wizard.capture.stages[0]=="negative",wizard.status.text()
        update(.82)
        QTest.qWait(950)
        wizard.accept_stage.click()
        assert usb.raw_wizard is None
        update()
        config=usb.raw_mapping()
        axis=config["axes"]["LX"]
        r=rule(axis["calibration"])
        assert axis["index"]==1 and axis["invert"] and .173<=r.center<=.187
        assert (r.low,r.high)==(-.70,.82) and r.value(.18)==0
        usb.save_profile.click()
        assert json.loads(usb.profiles.read_text())[sample["guid"]]==config
        assert device_mapping(usb.profiles,sample)==config
        usb.start.click()
        wait(lambda:usb.state=="publishing" and source.is_file())
        # Isolated old Pygame main loop and V1 MuJoCo Qt workbench, both watching this same real publisher.
        cmd=[str(ROOT/"checks/gamepad_feedback.py"),"--old",str(old),"--folder",str(folder),"--worker"]
        for name,exe in (("2d",old_python),("3d",sys.executable)):
            children.append(subprocess.Popen([str(exe),*cmd,name],env={**os.environ,"SDL_VIDEODRIVER":"dummy",
                    "QT_QPA_PLATFORM":"offscreen","PYTHONUTF8":"1"},stdout=subprocess.DEVNULL))
        def feedback(phase):
            try:
                rows={n:read_feedback(source,n) for n in RECEIVERS}
            except ValueError:
                return None
            return rows if all(r["phase"]==phase for r in rows.values()) else None
        wait(lambda:feedback("off"))
        (folder/"ARM").touch()
        wait(lambda:feedback("ready"))
        update(-.26,True)  # Independent intermediate position, not seen during calibration.
        def active():
            rows=feedback("active")
            return rows and all(r["joints"]["J1"][0]>.02 for r in rows.values())
        wait(active)
        moving=feedback("active")
        frame=json.loads(source.read_bytes())
        calibrated=frame["axes"]["LX"]
        assert .47<calibrated<.52 and frame["enable"],frame
        assert all(r["source"]["session"]==frame["session"] and r["engaged"] for r in moving.values())
        update(.50,True)  # Independent point halfway to the shorter raw positive end.
        wait(lambda:-.52<json.loads(source.read_bytes())["axes"]["LX"]<-.47)
        negative=json.loads(source.read_bytes())["axes"]["LX"]
        update(.18,False)
        wait(lambda:feedback("ready"))
        released=json.loads(source.read_bytes())
        assert released["axes"]["LX"]==0 and not released["enable"]
        update(present=False)
        wait(lambda:usb.state=="idle" and feedback("off"))
        update(token="two")
        wait(lambda:"two" in usb.slots)
        usb.devices.setCurrentIndex(1)
        wait(lambda:usb.confirmed_token=="two")
        assert usb.raw_mapping()==config and usb.state=="monitor"
        usb.calibrate_axis("LX")
        wait(lambda:usb.raw_wizard is not None)
        update(present=False)
        wait(lambda:usb.raw_wizard is None)
        update(token="three",guid="different-model")
        wait(lambda:"three" in usb.slots)
        usb.devices.setCurrentIndex(1)
        wait(lambda:usb.confirmed_token=="three")
        assert not usb.axis_rules and usb.bindings["LX"][0].currentData() is None
        untouched=source.read_bytes()
        usb.command("start",mode="raw",mapping=config,path=str(source))
        wait(lambda:"不匹配" in usb.message.text())
        assert source.read_bytes()==untouched and usb.state=="monitor"
        return dict(raw_axis=axis["index"],inverted=axis["invert"],enable_button=2,calibration=axis["calibration"],
                 unseen_raw_to_output={"-0.26":calibrated,"0.50":negative},max_error_from_half=max(abs(calibrated-.5),abs(negative+.5)),
                 receivers={n:dict(phase=r["phase"],units=r["units"],joints=r["joints"],seq=r["source"]["seq"]) for n,r in moving.items()},
                 neutral_after_release=True,hot_unplug_turns_off_both=True,correct_guid_restored=True,
                 other_guid_rejected=True,calibration_interrupted_by_unplug=True)
    finally:
        for mark in ("ARM","BLUR","FOCUS","ARM2","CLIENT","STOP"):
            (folder/mark).touch(exist_ok=True)
        for child in children:
            try:
                child.wait(3)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait(5)
        usb.close()
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--old",type=Path,default=ROOT.parent/"状态机/block_sandbox",help="旧二维 main.py 所在目录")
    parser.add_argument("--old-python",type=Path,help="带 pygame-ce 的旧二维 Python")
    args=parser.parse_args()
    app=W.QApplication([])
    if os.environ.get("QT_QPA_PLATFORM")=="offscreen" and Path("C:/Windows/Fonts/msyh.ttc").is_file():
        G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")
        app.setFont(G.QFont("Microsoft YaHei",9))
    native=subprocess.check_output([sys.executable,"-m","studio.joystick_bridge","--list"],cwd=ROOT,encoding="utf8")
    devices=next(json.loads(line)["devices"] for line in native.splitlines() if json.loads(line)["type"]=="devices")
    with TemporaryDirectory() as temp:
        result=dict(actual_glfw_device_count=len(devices),source="synthetic raw axes via independent bridge worker",
                    analytic=pure(),integration=exercise(Path(temp),args.old,args.old_python or args.old/".venv/Scripts/python.exe"))
    out=json.dumps(result,ensure_ascii=False,indent=2)
    (ROOT/"evidence/joystick-calibration.json").write_text(out+"\n",encoding="utf8")
    print(out)
