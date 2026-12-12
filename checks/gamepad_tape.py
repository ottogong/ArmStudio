"""Record real Qt keyboard events; replay the take through a second Python process into MuJoCo."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from PySide6 import QtCore as C, QtGui as G, QtTest as T, QtWidgets as W

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from studio.gamepad_exchange import Publisher, SnapshotReader
from studio.gamepad_tape import read_take, replay_origin
from studio.project import Project
from studio.ui import MainWindow


def until(check, timeout=4., step=None):
    end = monotonic()+timeout
    while monotonic()<end:
        W.QApplication.processEvents()
        if step:
            step()
        if check():
            return
        sleep(.008)
    raise AssertionError("等待条件超时")


def spaced(fn, count):
    for _ in range(count):
        fn()
        sleep(.031)


def run():
    app = W.QApplication.instance() or W.QApplication([])
    evidence = {}
    with TemporaryDirectory(prefix="pad-take-") as temp:
        tmp = Path(temp)
        project = Project.open(APP/"examples/bench").save_as(tmp/"测试工程")
        host = MainWindow(project)
        host.show()
        app.processEvents()
        host.physics_timer.stop()
        host.display_timer.stop()
        host.findChild(G.QAction,"action_gamepad").trigger()
        app.processEvents()
        pad = host.workbenches["gamepad"]
        pad.monitor_toggle.setChecked(True)
        pad.observer_timer.stop()
        tape = pad.monitor.tape
        keyboard = pad.keyboard
        keyboard.setFocus()
        pad.observe_input()
        tape.record.click()
        assert tape.recorder
        spaced(pad.observe_input,6)
        for key in (C.Qt.Key_Space,C.Qt.Key_D):
            T.QTest.keyPress(keyboard,key)
        spaced(pad.observe_input,16)
        for key in (C.Qt.Key_Space,C.Qt.Key_D):
            T.QTest.keyRelease(keyboard,key)
        spaced(pad.observe_input,5)
        for key in (C.Qt.Key_Space,C.Qt.Key_S):
            T.QTest.keyPress(keyboard,key)
        spaced(pad.observe_input,9)
        for key in (C.Qt.Key_Space,C.Qt.Key_S):
            T.QTest.keyRelease(keyboard,key)
        spaced(pad.observe_input,5)
        tape.record.click()
        file = tape.last_path
        doc = read_take(file)
        s = host.session
        assert s.clock==0 and s.command_timestamp is None and s.status=="paused"
        assert doc["source"]["kind"]=="keyboard"
        assert any(f[2] and f[1][0]==1. for f in doc["frames"])
        assert any(f[2] and f[1][1]==-1. for f in doc["frames"])
        evidence["capture"] = dict(n=len(doc["frames"]), duration_seconds=doc["frames"][-1][0]/1e9,
                                   input="Qt keyboard events", simulation_time=s.clock)
        if "--refresh-sample" in sys.argv:
            sample = APP/"examples/bench/input/recordings/keyboard-demo.pad.json"
            sample.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(file,sample)
        count = tape.files.count()
        pad.observe_input()
        tape.record.click()
        spaced(pad.observe_input,2)
        tape.discard.click()
        assert not tape.recorder and tape.files.count()==count
        tape.record.click()
        spaced(pad.observe_input,3)
        pad.source.setCurrentIndex(pad.source.findData("snapshot"))
        assert not tape.recorder and read_take(tape.last_path)["ended"]=="来源切换"
        ext=Publisher(pad.project_input)
        ext.publish({},False)
        pad.observe_input()
        tape.record.click()
        spaced(lambda:(ext.publish({"RX":.2},False),pad.observe_input()),3)
        sleep(.28)
        pad.observe_input()
        assert not tape.recorder and "过期" in read_take(tape.last_path)["ended"], (tape.note.text(),pad.monitor.source_label.text())
        evidence["capture_end"] = ["discard","source switch","stale source"]
        tape.files.setCurrentIndex(tape.files.findData(str(file)))
        tape.play.click()
        worker=tape.process
        assert worker, (tape.note.text(),tape.play.isEnabled(),tape.files.currentIndex())
        until(lambda:tape.output.exists())
        child_pid=int(worker.processId())
        assert child_pid and child_pid!=os.getpid()
        subscriber=SnapshotReader(tape.output)
        first=subscriber.read()
        assert not first.enable and replay_origin(tape.output,first.session)
        pad.observe_input()
        assert pad.monitor.tape.is_replay and not tape.record.isEnabled() and not s.command_timestamp
        pad.start_button.click()
        pad.frequency.stop()
        assert pad.jog.phase=="ready",pad.status.text()
        initial=s.joints()["shoulder"]["value"]
        def tick():
            s.advance(5)
            pad.poll()
            if tape.process:
                subscriber.read()
        until(lambda:pad.jog.phase in ("active","off"),step=tick)
        assert pad.jog.phase=="active",(pad.status.text(),tape.note.text(),tape.error,pad.jog.reason)
        until(lambda:s.joints()["shoulder"]["value"]>initial+.02,step=tick)
        tape.pause.click()
        until(lambda:tape.paused and not subscriber.read().enable,step=tick)
        until(lambda:pad.jog.phase=="ready",step=tick)
        paused_at=s.joints()["shoulder"]["target"]
        seq=subscriber.read().seq
        for _ in range(8):
            tick()
            sleep(.025)
        assert not subscriber.read().enable and subscriber.read().seq>seq
        assert s.joints()["shoulder"]["target"]==paused_at
        tape.pause.click()
        until(lambda:not tape.paused and subscriber.read().enable,step=tick)
        until(lambda:subscriber.read().axes["LY"]<-.5,step=tick)
        until(lambda:tape.process is None,step=tick)
        last = subscriber.read()
        assert not last.enable and not any(last.axes.values()) and last.session==first.session
        assert not tape.error, tape.note.text()
        elapsed_target = s.joints()["shoulder"]["value"]-initial
        assert elapsed_target>.02
        until(lambda:pad.jog.phase=="off",step=tick)
        assert "过期" in pad.status.text()
        evidence["simulation"]=dict(publisher_pid=child_pid,receiver_pid=os.getpid(),source_session=first.session,
                                    shoulder_delta_rad=elapsed_target, paused_target_rad=paused_at, final_seq=last.seq,
                                    stale_releases=True, recursive_record_disabled=True, neutral_during_pause=True)
        def next_publisher(previous):
            try:
                return bool(tape.process and SnapshotReader(tape.output).read().session!=previous)
            except ValueError:
                return False
        tape.play.click()
        until(lambda:next_publisher(last.session))
        second=SnapshotReader(tape.output)
        assert not second.read().enable
        until(lambda:second.read().enable)
        tape.stop.click()
        until(lambda:tape.process is None)
        assert not second.read().enable
        sleep(.28)
        tape.play.click()
        until(lambda:next_publisher(second.previous.session))
        replacement=Publisher(tape.output)
        replacement.publish({"RY":.21},False)
        until(lambda:tape.process is None)
        assert "其他发布源" in tape.note.text() and SnapshotReader(tape.output).read().session==replacement.session
        evidence["early_stop_and_replacement"]=True
        sleep(.28)
        tape.play.click()
        until(lambda:next_publisher(replacement.session))
        pad.start_button.click()
        pad.frequency.stop()
        assert pad.jog.phase=="ready"
        def jog_tick():
            s.advance(5)
            pad.poll()
        until(lambda:pad.jog.phase=="active",step=jog_tick)
        tape.process.kill()
        until(lambda:tape.process is None,step=jog_tick)
        until(lambda:pad.jog.phase=="off",step=jog_tick)
        assert "过期" in pad.status.text()
        evidence["abrupt_publisher_exit_releases"]=True
        # Independent CLI reproduction with timing measured by a live consumer.
        cli=[sys.executable,"-I","-S",str(APP/"studio/gamepad_tape.py")]
        out=tmp/"independent.json"
        with subprocess.Popen(cli+[str(file),str(out),"--lead",".15"],stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
            print_started=json.loads(proc.stdout.readline())
            assert print_started["event"]=="started"
            reader=SnapshotReader(out)
            pad.set_input_file(out)
            pad.observe_input()
            assert not tape.process and tape.is_replay and not tape.record.isEnabled()
            edges=[]
            state=(False,0.,0.)
            while proc.poll() is None:
                sample=reader.read()
                current=(sample.enable,sample.axes["LX"],sample.axes["LY"])
                if current!=state:
                    edges.append((sample.mono_ns,current))
                    state=current
                sleep(.004)
            assert proc.returncode==0,proc.stderr.read()
        recorded=[]
        for t,axes,button in doc["frames"]:
            current=(button,axes[0],axes[1])
            if current!=(recorded[-1][1] if recorded else (False,0.,0.)):
                recorded.append((t,current))
        assert [c for _,c in edges]==[c for _,c in recorded]
        errors=[abs((a-edges[0][0])-(b-recorded[0][0]))/1e6 for (a,_),(b,_) in zip(edges,recorded)]
        assert max(errors)<75,errors
        evidence["timing"]=dict(edges=len(edges), edge_error_ms=errors, publisher_flags=["-I","-S"])
        broken=tmp/"broken.pad.json"
        for name,mapper in (("sequence",lambda fs:fs[1].__setitem__(0,0)),
                            ("value",lambda fs:fs[1][1].__setitem__(2,1.01)),
                            ("enable",lambda fs:fs[1].__setitem__(2,1))):
            bad=json.loads(file.read_bytes())
            mapper(bad["frames"])
            broken.write_text(json.dumps(bad),encoding="utf8")
            newout=tmp/(name+".json")
            proc=subprocess.run(cli+[str(broken),str(newout)],capture_output=True,timeout=5)
            assert proc.returncode and not newout.exists()
        evidence["malformed_rejected_before_publish"]=["sequence","axis","enable"]
        host.close()
    (APP/"evidence/gamepad-tape.json").write_text(json.dumps(evidence,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
    print(json.dumps(evidence,ensure_ascii=False))


if __name__ == "__main__":
    run()
