"""通过真实 pySerial 软件回环和 Arduino 窗口，复核标定、分轴异常和只读三维显示。"""
import argparse
import json
from math import degrees, isclose
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

import numpy as np
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.encoder_pose import AXES, AxisCalibration, PoseModel, load_profile, profile_path, read_capture, save_profile
from studio.encoder_pose_ui import EXAMPLE, EXAMPLE_ASSEMBLY
from studio.project import Project
from studio.ui import MainWindow


def payload(stamp,r1,r2,wrong=False):
    def axis(raw,wrong):
        return dict(ok=raw is not None,i2c_status=0 if raw is not None else 2,raw=raw,
                    deg=None if raw is None else round(raw*360/16384,4)+(1 if wrong else 0))
    return (json.dumps(dict(source="r2_mt6701",ms=stamp,J1=axis(r1,False),J2=axis(r2,wrong)))+"\r\n").encode()


def loop(monitor):
    monitor.port.setCurrentIndex(monitor.port.findData("loop://"))
    monitor.baud.setCurrentIndex(monitor.baud.findData(115200))
    monitor.connect_btn.click()
    await_condition(lambda:monitor.opened,"软件回环未打开")
    pieces = [payload(0,16380,8000),payload(50,4,8300),payload(100,800,9000),
              payload(150,1500,None),payload(200,1600,10000,True),payload(250,8190,9000),
              payload(700,1800,9000),payload(750,2000,8200),payload(10,16370,8100),payload(60,16360,8130)]
    wire = b"".join(pieces)
    received = bytearray()
    monitor.reader.packet.connect(lambda tag,chunk:received.extend(chunk) if tag=="rx" else None)
    # 仅此检查向 loop:// 送夹具；查看器本身从不创建端口或发送字节。
    for chunk in (wire[:7],wire[7:171],wire[171:802],wire[802:]):
        monitor.reader.pending.put_nowait(chunk)
    await_condition(lambda:len(received)==len(wire),"回环字节未接收完整")
    assert bytes(received)==wire
    monitor.connect_btn.click()
    await_condition(lambda:monitor.reader is None,"软件回环未关闭")
    monitor.save_btn.click()
    return monitor.last_log, len(wire)


def exercise(temp,create):
    project = Project.open(ROOT/"examples/Arm500_R2").save_as(temp/"R2")
    owner = MainWindow(project)
    owner.show()
    owner.session.set_target("J3",-2.0)
    for _ in range(40):
        owner.session.step()
    before = owner.session.engine.data.qpos.copy()
    ctrl = owner.session.engine.data.ctrl.copy()
    clock = owner.session.clock
    fw = owner.show_tool("arduino")
    monitor = fw.show_monitor()
    log,nbytes = loop(monitor)
    data_before = log.read_bytes()
    fw.pose_btn.click()
    view = fw.encoder_pose
    assert view is not None
    await_condition(lambda:view.reader is None and view.section is not None,"实窗未载入串口日志")
    assert len(view.sections)==2 and view.section.source=="software_loopback"
    assert view.model.engine is not owner.session.engine
    assert np.array_equal(view.model.reference,before)
    assert all(x["angle"] is None for x in view.last_state[1].values())
    calibration = {"J1":AxisCalibration(16380,30,1),"J2":AxisCalibration(8000,95,-1)}
    view.assembly.setText(EXAMPLE_ASSEMBLY)
    for n,c in calibration.items():
        enabled,raw,angle,direction = view.fields[n]
        enabled.setChecked(True)
        raw.setValue(c.raw)
        angle.setValue(c.joint_deg)
        direction.setCurrentIndex(direction.findData(c.direction))
    view.save()
    assert view.last_calibration.is_relative_to(project.root/"firmware/calibration")
    section0 = view.section
    qaddr = {n:j.q for n,j in view.model.engine._joints.items()}
    def seek(ms):
        view.slider.setValue(ms)
        return view.last_state
    q,obs,_ = seek(50)
    assert isclose(obs["J1"]["angle"],30+8*360/16384)
    assert isclose(obs["J2"]["angle"],95-300*360/16384)
    q,obs,_ = seek(150)
    assert obs["J1"]["angle"] is not None and obs["J2"]["angle"] is None
    assert q[qaddr["J2"]] == before[qaddr["J2"]]
    assert "不一致" in seek(200)[1]["J2"]["reason"]
    assert "限位" in seek(250)[1]["J1"]["reason"]
    q,obs,status = seek(500)
    assert "断流" in status and np.array_equal(q,before)
    q,obs,_ = seek(700)
    assert all(obs[n]["angle"] is not None for n in AXES)
    assert all(q[a]==before[a] for n,a in qaddr.items() if n not in AXES)
    def enter_known():
        dialog = W.QApplication.activeModalWidget()
        fields = dialog.findChildren(W.QLineEdit)
        fields[0].setText("69.50")
        fields[1].setText("73.00")
        dialog.accept()
    C.QTimer.singleShot(20,enter_known)
    view.verify_pose()
    assert "J1 +0.139°" in view.status.text() and "J2 +0.027°" in view.status.text()
    view.resize(940,685)
    view.show()
    view.raise_()
    QTest.qWait(120)
    assert view.grab().save(str(ROOT/"evidence/r2-encoder-pose.png"))
    assert view.views[0].pixmap().toImage()!=view.views[1].pixmap().toImage()
    view.resize(690,520)
    QTest.qWait(40)
    assert all(v.width()>100 and not v.pixmap().isNull() for v in view.views)
    view.segment.setCurrentIndex(1)
    assert view.section.times==[.01,.06] and not view.axes
    view.assembly.setText(EXAMPLE_ASSEMBLY)
    view.restore()
    assert isclose(view.last_state[1]["J1"]["angle"],30-10*360/16384)
    # 同一 COM 名无法证明是同一套装配，切换来源/装配/模型必须重新核对。
    profile = view.last_calibration
    for attr,value in (("source","serial_device"),("port","COM999")):
        prior = getattr(view.section,attr)
        setattr(view.section,attr,value)
        try:
            try:
                load_profile(profile,view.model,view.section,EXAMPLE_ASSEMBLY)
            except ValueError:
                pass
            else:
                raise AssertionError("不应套用其他来源的标定")
        finally:
            setattr(view.section,attr,prior)
    assert profile_path(project.root,view.model,view.section,"其他装配") != profile
    with (temp/"different-model.json").open("w",encoding="utf8") as f:
        content = json.loads(profile.read_text(encoding="utf8"))
        json.dump(dict(content,model_sha256="0"*64),f)
    try:
        load_profile(temp/"different-model.json",view.model,view.section,EXAMPLE_ASSEMBLY)
    except ValueError:
        pass
    else:
        raise AssertionError("不同模型应禁止复用标定")
    if create:
        EXAMPLE.mkdir(exist_ok=False)
        shutil.copyfile(log,EXAMPLE/"r2-loopback.jsonl")
        save_profile(EXAMPLE/"r2-loopback-calibration.json",view.model,section0,EXAMPLE_ASSEMBLY,calibration)
    view.example()
    await_condition(lambda:view.reader is None and bool(view.axes),"随附回环样例与专用标定不可重开")
    assert log.read_bytes()==data_before and monitor.reader is None
    assert owner.session.clock==clock and np.array_equal(owner.session.engine.data.qpos,before)
    assert np.array_equal(owner.session.engine.data.ctrl,ctrl)
    view.close()
    owner.close()
    QTest.qWait(80)
    try:
        PoseModel(Project.open(ROOT/"examples/bench"))
    except ValueError:
        pass
    else:
        raise AssertionError("不兼容机械臂不应使用 R2 输出轴映射")
    return dict(source="pySerial loop://, generated firmware-format RX fixture",physical_device=False,
                rx_bytes=nbytes,samples=[8,2],wrap_J1_deg=30+8*360/16384,J2_negative_deg=95-300*360/16384,
                at_700ms_deg={n:p["angle"] for n,p in obs.items()},
                checks=["independent reference qpos", "single-turn wrap", "negative direction",
                        "bad axis retains reference","raw/deg disagreement","joint limit","stale stream",
                        "clock rewind","profile source, port, assembly, model", "existing live state unchanged",
                        "GUI opened bundled capture", "held out reference check",
                        "reduced window size", "different robot rejected"])


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--create-example",action="store_true")
    args = parser.parse_args()
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as folder:
        report = exercise(Path(folder),args.create_example)
    text = json.dumps(report,indent=2,ensure_ascii=False)
    (ROOT/"evidence/r2-encoder-pose.json").write_text(text+"\n",encoding="utf8")
    print(text)
