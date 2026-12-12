"""真实 Qt 助手和采集子进程；模拟可插拔原始 USB 输入，真正使用快照驱动仿真。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from PySide6 import QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.project import Project,atomic_write
from studio.ui import MainWindow
from studio.workbench_joystick import JoystickAssistant


def exercise(folder):
    project = Project.open(ROOT/"examples/bench").save_as(folder/"工程")
    win = MainWindow(project)
    win.show()
    win.findChild(G.QAction,"action_gamepad").trigger()
    pad = win.workbenches["gamepad"]
    pad.source.setCurrentIndex(pad.source.findData("snapshot"))
    button = pad.findChild(W.QPushButton,"openUsbJoystick")
    button.click()
    usb = pad.usb_assistant
    await_condition(lambda:usb.devices.count()>0,"本机 GLFW 未返回枚举")
    actual = [dev["name"] for dev in usb.slots.values()]
    assert win.session.clock==0 and win.session.command_timestamp is None
    usb.close()
    fixture = folder/"virtual.json"
    initial = dict(id=0,token="unit-one",name="试验台原始摇杆",guid="fixture-v1-generic",raw_axes=[0.,0.,0.],
                   raw_buttons=[False,False],standard_axes=None,standard_buttons=None)
    def put(dev):
        atomic_write(fixture,json.dumps({"devices":[dev] if dev else []},ensure_ascii=False).encode("utf8"))
    put(initial)
    usb = JoystickAssistant(pad,worker_args=["-u",str(ROOT/"checks/joystick_bridge.py"),"--fixture-worker",str(fixture)])
    pad.usb_assistant = usb
    button.click()
    await_condition(lambda:usb.devices.count()==2,"虚拟摇杆没有出现")
    usb.devices.setCurrentIndex(1)
    await_condition(lambda:usb.latest is not None and usb.start.isEnabled(),"无法只读监视")
    assert usb.mode.currentData()=="raw" and win.session.clock==0
    usb.start.click()
    assert not usb.output.exists() and "使能" in usb.message.text()
    usb._learn("LX")
    put(dict(initial,raw_axes=[.02,-.69,0.]))
    await_condition(lambda:usb.pending_gesture is None,"未识别正向拨动")
    lx, reverse = usb.bindings["LX"]
    assert lx.currentData()==1 and reverse.isChecked()
    put(initial)
    await_condition(lambda:usb.latest["raw_axes"][1]==0,"未读回中位")
    usb._learn("enable")
    put(dict(initial,raw_buttons=[False,True]))
    await_condition(lambda:usb.enable_button.currentData()==1,"未识别使能按钮")
    put(initial)
    usb.save_profile.click()
    assert usb.profiles.is_file()
    assert usb.grab().save(str(ROOT/"evidence/usb-joystick-window.png"))
    usb.start.click()
    await_condition(lambda:usb.state=="publishing" and usb.output.is_file(),"未发布")
    usb.back.click()
    QTest.qWait(150)
    pad.start_button.click()
    await_condition(lambda:pad.jog.phase=="ready","摇杆未回中就绪")
    assert win.session.joints()["shoulder"]["target"]==0.
    put(dict(initial,raw_axes=[0.,-.75,0.],raw_buttons=[False,True]))
    await_condition(lambda:win.session.joints()["shoulder"]["value"]>.08,"原始摇杆未驱动肩轴")
    put(initial)
    await_condition(lambda:not pad.jog.moving and pad.jog.phase=="ready","松开未保持")
    degrees = win.session.joints()["shoulder"]["value"]*180/3.141592653589793
    put(None)
    await_condition(lambda:usb.state=="idle" and pad.jog.phase=="off","拔除后未释放")
    put(dict(initial,token="unit-two"))
    await_condition(lambda:"unit-two" in usb.slots,"重插未出现")
    assert usb.state=="idle" and pad.jog.phase=="off" and not usb.start.isEnabled()
    button.click()
    usb.devices.setCurrentIndex(usb.devices.findData("unit-two"))
    await_condition(lambda:usb.state=="monitor" and usb.start.isEnabled(),"无法重新监视")
    assert usb.raw_mapping()=={"enable_button":1,"axes":{"LX":{"index":1,"invert":True}}}
    usb.start.click()
    await_condition(lambda:usb.state=="publishing","无法重新发布")
    usb.stop.click()
    await_condition(lambda:usb.state=="monitor","停止发布无响应")
    assert not json.loads(usb.output.read_text(encoding="utf8"))["enable"]
    usb.close()
    assert usb.process.state()==usb.process.ProcessState.NotRunning
    win.close()
    return dict(physical_glfw_names=actual,fixture="independent worker using synthetic raw axes/buttons",
                input_axis=1,inverted=True,enable_button=1,shoulder_feedback_deg_after_release=degrees,
                disconnected_releases=True,reconnect_requires_explicit_start=True,saved_mapping=True,
                stop_published_neutral=True)


if __name__=="__main__":
    app=W.QApplication([])
    with TemporaryDirectory(prefix="armstudio-usb-assistant-") as tmp:
        result=exercise(Path(tmp))
    text=json.dumps(result,ensure_ascii=False,indent=2)
    (ROOT/"evidence/usb-joystick-window.json").write_text(text+"\n",encoding="utf8")
    print(text)
