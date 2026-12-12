"""用独立于标定轨迹的保留样本核对归一化，经正式 Qt 入口核对保存与来源隔离。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import sleep

from PySide6 import QtGui as G, QtWidgets as W

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from studio.gamepad import PadState
from studio.gamepad_calibration import AxisCapture
from studio.gamepad_exchange import Publisher
from studio.project import Project
from studio.ui import MainWindow


def fit(mode, center, lo, hi):
    job=AxisCapture("independent","RT-LT",mode)
    now=1_000_000_000
    for i in range(13):
        job.add(PadState({"RT-LT":center+(-.002,0.,.002)[i%3]}),now+i*30_000_000)
    assert job.finish() is None
    for i in range(31):
        f=max(0.,min(1.,(i-2)/26))
        job.add(PadState({"RT-LT":lo+(hi-lo)*f}),now+(i+15)*30_000_000)
    return job.finish()


def main():
    app=W.QApplication.instance() or W.QApplication([])
    report={}
    for mode,c,lo,hi in [("both",.13,-.62,.87),("positive",-.86,-.86,.96),("negative",.78,-.91,.78)]:
        rule=fit(mode,c,lo,hi)
        tests=[v for v in (-.89,-.37,.0,.11,.63,.93) if (mode!="positive" or v>=0) and (mode!="negative" or v<=0)]
        unperturbed=[c+v*((hi-c) if v>=0 else (c-lo)) for v in tests]
        # 与端点扫描独立的测试集，给留出的档位加入已知的 +/-0.003 以内测量扰动。
        offsets=(.0027,-.0012,.0018,-.0021,.0009,-.0017)
        readings=[rule.value(x+noise) for x,noise in zip(unperturbed,offsets)]
        err=max(abs(got-want) for got,want in zip(readings,tests))
        assert err < .004
        if mode=="positive":
            assert rule.value(-1)==0
        elif mode=="negative":
            assert rule.value(1)==0
        report[mode]={"center":rule.center,"low":rule.low,"high":rule.high,"held_out_max_error":err,
                      "independent_targets":tests,"independent_readings":readings}
    for mode,low,high in [("both",.1,.1),("both",.1,.8),("negative",.1,.8)]:
        try:
            fit(mode,.1,low,high)
        except ValueError:
            pass
        else:
            raise AssertionError("未拒绝恒定/缺向轴")
    with TemporaryDirectory() as tmp:
        project=Project.open(APP/"examples/bench").save_as(Path(tmp)/"工程")
        mapping_file=project.root/"input/gamepad.json"
        mapping_file.parent.mkdir(parents=True,exist_ok=True)
        legacy=json.dumps({"deadzone":.15,"bindings":[dict(axis="LX",joint="shoulder",rate=.8),
                                                       dict(axis="LY",joint="elbow",rate=.8)]}).encode()
        mapping_file.write_bytes(legacy)
        host=MainWindow(project)
        host.show()
        app.processEvents()
        host.physics_timer.stop()
        host.display_timer.stop()
        action=host.findChild(G.QAction,"action_gamepad")
        action.trigger()
        pad=host.workbenches["gamepad"]
        s=host.session
        s0=s.joints()["shoulder"]["target"]
        writer=Publisher(pad.project_input)
        before=None
        def choose():
            pad.source.setCurrentIndex(pad.source.findData("snapshot"))
            pad.monitor_toggle.setChecked(True)
            pad.observer_timer.stop()
        def emit(x, enabled=False):
            writer.publish({"LX":x},enabled)
            pad.observe_input()
        choose()
        emit(.21)
        mon=pad.monitor
        mon.next.click()
        assert mon.capture.stage=="center"
        for _ in range(18):
            pad.observe_input()
        assert len(mon.capture.samples)==1
        mon.next.click()
        assert "0.25" in mon.note.text()
        for i in range(12):
            emit(.21+(-.0015,0,.0015)[i%3])
            sleep(.025)
        mon.next.click()
        assert mon.capture.stage=="range"
        for i in range(27):
            f=max(0,min(1,(i-2)/22))
            emit(-.71+1.60*f)
            sleep(.026)
        mon.next.click()
        assert mon.capture is None
        oldkey=mon.identity
        assert abs(mon.profiles[oldkey]["LX"].center-.21)<.002
        path=project.root/"input/gamepad-calibration.json"
        before=path.read_bytes()
        # No actuation or simulation clock change during calibration. Exercise with enable held.
        emit(.55,True)
        assert s.clock==0 and s.status=="paused" and s.command_timestamp is None
        assert mapping_file.read_bytes()==legacy
        assert abs(float(mon.norm_cells[0].text())-.5)<.003 and float(mon.raw_cells[0].text())==.55
        pad.grab().save(str(APP/"evidence/gamepad-calibration.png"))
        mon.next.click()
        emit(.21)
        for _ in range(12):
            emit(.21)
            sleep(.024)
        mon.next.click()
        for _ in range(26):
            emit(.21)
            sleep(.025)
        mon.next.click()
        assert "不足" in mon.note.text() and mon.capture and path.read_bytes()==before
        # Switching source cancels a pending capture and keeps unrelated keyboard defaults.
        pad.source.setCurrentIndex(pad.source.findData("sim"))
        pad.observe_input()
        assert mon.capture is None and mon.identity=="keyboard" and not mon.profiles.get("keyboard")
        pad.close()
        action.trigger()
        pad=host.workbenches["gamepad"]
        mon=pad.monitor
        choose()
        emit(.244)
        assert mon.identity==oldkey and abs(float(mon.norm_cells[0].text())-.05)<.004
        pad.start_button.click()
        pad.frequency.stop()
        assert pad.jog.phase=="ready"
        writer.publish({"LX":.244},True)
        s.advance(10)
        pad.poll()
        assert s.joints()["shoulder"]["target"]==s0 and s.command_timestamp is None
        writer.publish({"LX":.55},True)
        s.advance(10)
        pad.poll()
        assert s.joints()["shoulder"]["target"]>s0
        pad.release_control()
        writer=Publisher(pad.project_input)
        emit(.55)
        pad.observe_input()
        assert mon.identity!=oldkey and float(mon.norm_cells[0].text())==.55
        sleep(.28)
        pad.observe_input()
        assert mon.raw is None and mon.norm_cells[0].text()=="—" and "不可用" in mon.source_label.text()
        # A slot alone supplies no stable physical identity.
        mon.switch(0)
        raw=PadState({"LX":.45})
        key1,_=mon.key(0,"",raw)
        assert key1.startswith("temporary/")
        mon.observe(0,"",raw)
        mon.unavailable(0,"测试断开")
        key2,_=mon.key(0,"",raw)
        assert key2!=key1
        mon.device_id.setText("verified-A")
        mon.confirm_device()
        key3,_=mon.key(0,"",raw)
        assert key3.startswith("xinput/id/") and key3!=oldkey
        host.close()
        report.update(read_only_before_arm=True, center_repeats_coalesced=True, stale_clears_values=True, legacy_mapping_unchanged=True,
                      failed_capture_preserved_file=True, switch_cancels_capture=True,
                      same_session_reopen=True,new_session_identity=True,physical_slots=pad.xinput.devices(),
                      raw_drift=.244,calibrated_drift=.05,deadzone=.15,deadzone_actuation=False)
    (APP/"evidence/gamepad-calibration.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(report,ensure_ascii=False))


if __name__=="__main__":
    main()
