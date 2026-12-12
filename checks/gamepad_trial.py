"""在独立 Qt 手柄窗口逐物理步对照离线复算，并检查非整步输入边沿。"""
import argparse
from bisect import bisect_right
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.gamepad_tape import AXES, TakeRecorder, read_take
from studio.gamepad_trial import run_trial

STOCK = ROOT / "examples/bench/input/recordings/keyboard-demo.pad.json"


def load_lines(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def project_files(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


def record(tmp, name, changes, axis="LX"):
    recorder = TakeRecorder("keyboard", "软件时标夹具", "fixture")
    for ms, value, enable in changes:
        axes = dict.fromkeys(AXES, 0.)
        axes[axis] = value
        recorder.add("fixture", round(ms*1_000_000), axes, enable)
    path = tmp / (name+".pad.json")
    recorder.save(path, "夹具末帧")
    return path


def cli(project, take, *options):
    args = [sys.executable, "-B", "-X", "utf8", "-m", "studio.gamepad_trial", "--project", project,
            "--take", take, *options]
    return subprocess.run(args, cwd=ROOT, capture_output=True, timeout=35)


def match_desktop(window, pad, trace, frames):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    session = window.session
    samples = [r for r in load_lines(trace) if r["event"] == "sample"]
    stamps = [f[0] for f in frames]
    keys = set()
    pad.start_button.click()
    pad.frequency.stop()
    assert pad.jog.phase == "ready"
    key_events = 0
    for step, expected in enumerate(samples):
        # Independent timeline lookup, with real key events routed through KeyboardPad and the panel poll slot.
        index = bisect_right(stamps, round(step*session.dt*1e9))-1
        assert expected["input_index"] == index
        _, axes, enable = frames[index]
        desired = {Qt.Key_Space} if enable else set()
        for name, value in zip(AXES, axes):
            assert value in (-1, 0, 1)
            if value:
                desired.add(pad.keyboard.keys[name][int(value>0)])
        for key in keys-desired:
            QTest.keyRelease(pad.keyboard, key)
        for key in desired-keys:
            QTest.keyPress(pad.keyboard, key)
        key_events += len(keys ^ desired)
        keys = desired
        if step+1 == len(samples):
            pad.stop_button.click()
        else:
            pad.poll()
        actual = session.state()
        assert expected["phase"] == pad.jog.phase, (step,expected["phase"],pad.jog.phase)
        assert actual["time"] == expected["time_s"] and actual["tip"] == expected["tip"], step
        for name,j in actual["joints"].items():
            assert (j["value"], j["target"]) == tuple(expected["joints"][name][k] for k in ("feedback","target")),step
        if step+1<len(samples):
            session.advance()
    return dict(matched_boundaries=len(samples), qt_key_events=key_events, all_joint_and_tcp_values_equal=True)


def snapshot(session):
    data = session.engine.data
    return session.status, session.clock, session.command_timestamp, data.qpos.tobytes(), data.qvel.tobytes(), data.ctrl.tobytes()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--report", type=Path)
    args=p.parse_args()
    from PySide6.QtWidgets import QApplication
    from studio.headless import save_checkpoint
    from studio.project import Project
    from studio.ui import MainWindow
    import studio.workbench_gamepad as ui

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app=QApplication([])
    app.setQuitOnLastWindowClosed(False)
    report = dict(platform=app.platformName(), hardware_access=False, input="QTest → KeyboardPad → GamepadWindow.poll")
    source=ROOT/"examples/V2_J1_J2"
    source_files=project_files(source)
    with TemporaryDirectory(prefix="手柄输入带 试走 ") as tmp, patch.object(ui,"XInput") as xinput:
        xinput.return_value.devices.return_value = []
        xinput.return_value.read.side_effect = AssertionError("不应访问手柄设备")
        tmp = Path(tmp)
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(tmp/"用户设置")
        project = Project.open(source).save_as(tmp/"工程副本")
        window = MainWindow(project)
        window.show()
        app.processEvents()
        window.physics_timer.stop()
        window.display_timer.stop()
        pad=window.show_tool("gamepad")
        session=window.session
        frames=read_take(STOCK)["frames"]
        first_trace,second_trace=tmp/"默认.jsonl",tmp/"世界.jsonl"
        try:
            initial=snapshot(session)
            first=run_trial(session,STOCK,trace=first_trace)
            assert snapshot(session)==initial and first["mapping"]["source"]=="desktop_defaults"
            report["joint"]=match_desktop(window,pad,first_trace,frames)
            standalone=cli(project.root,STOCK,"--output",tmp/"独立.json","--trace",tmp/"独立.jsonl")
            assert standalone.returncode==0,standalone.stderr
            assert first==json.loads(standalone.stdout)==json.loads((tmp/"独立.json").read_bytes())
            assert (tmp/"独立.jsonl").read_bytes()==first_trace.read_bytes()
            report["joint"].update(steps=first["steps"],end=first["final"],independent_cli_trace_bytes_equal=True)
            before=project_files(project.root)
            personal=project.root/"runs"
            assert cli(project.root, STOCK, "--output",personal/"手柄试走.json","--trace",personal/"手柄试走.jsonl").returncode==0
            after=project_files(project.root)
            assert set(after)-set(before)=={"runs/手柄试走.json","runs/手柄试走.jsonl"}
            assert all(after[k]==v for k,v in before.items())
            assert (personal/"手柄试走.jsonl").read_bytes()==first_trace.read_bytes()
            report["new_outputs_in_personal_project_only"]=True

            session.set_target("J1", .86)
            session.wait(.14)
            session.pause()
            pad.mode.setCurrentIndex(1)
            pad.world_controls.axes[0].setCurrentText("LY")
            pad.world_controls.axes[1].setCurrentText("LX")
            pad.world_controls.speed.setValue(18.)
            pad.save_button.click()
            initial=snapshot(session)
            before=project_files(project.root)
            saved=save_checkpoint(session,tmp/"另一个起点.armstate")
            other=run_trial(session,STOCK,trace=second_trace)
            assert snapshot(session)==initial and other["start"]!=first["start"] and other["outcome"]=="end_of_tape"
            assert other["mapping"]["world"]["xyz"][:2]==["LY","LX"]
            independent=cli(project.root,STOCK,"--from-checkpoint",saved,"--trace",tmp/"第二起点.jsonl")
            assert independent.returncode==0,independent.stderr
            assert second_trace.read_bytes()==(tmp/"第二起点.jsonl").read_bytes()
            report["world"]=match_desktop(window,pad,second_trace,frames)
            report["world"].update(start=other["start"],end=other["final"],checkpoint_trace_bytes_equal=True)
            assert before==project_files(project.root)

            z=record(tmp,"世界 Z",[(0,0,False),(3,1,True),(151,1,True)],"RT-LT")
            rejected=run_trial(session,z)
            assert rejected["outcome"]=="jog_released" and rejected["steps"]==2
            assert "无法沿该世界方向" in rejected["end_reason"]
            report["unsupported_world_direction"]=rejected["end_reason"]

            cfg=project.root/"input/gamepad.json"
            cfg.write_text(json.dumps({"mode":"joint","deadzone":.2,"bindings":[
                {"axis":"LX","joint":"J1","rate":.42,"inverse":True}]}),encoding="utf8")
            session.reset()
            pulse=record(tmp,"边沿",[(0,1,True),(1.1,1,False),(3.19,0,False),(4.1,.6,True),(4.8,0,False),
                (7.1,.6,True),(16.5,.6,False),(17.4,.6,True),(19.1,0,False),(21.1,.6,True),(63.1,.6,True)])
            pulse_trace=tmp/"边沿.jsonl"
            trial=run_trial(session,pulse,trace=pulse_trace)
            samples=[r for r in load_lines(pulse_trace) if r["event"]=="sample"]
            assert [r["phase"] for r in samples[:5]]==["neutral","neutral","ready","neutral","neutral"]
            # The 4.1–4.8 ms pulse has no physics step and releases at 6 ms. Held enable at 8 ms cannot re-arm.
            assert samples[3]["edges"][0]["phase"]=="active"
            assert samples[3]["edges"][1]["phase"]=="neutral"
            assert all(r["joints"]["J1"]["target"]==samples[0]["joints"]["J1"]["target"] for r in samples[:11])
            assert samples[9]["phase"]=="neutral" and samples[10]["phase"]=="ready"
            assert abs(samples[11]["joints"]["J1"]["target"]-samples[11]["joints"]["J1"]["feedback"]+.00042)<1e-10
            assert trial["steps"]==32 and trial["phase_steps"]["active"]==21
            assert trial["final"]["joints"]["J1"]["target"]==trial["final"]["joints"]["J1"]["feedback"]
            report["substep_edges"]=dict(dt_ms=2, pulse_ms=[4.1,4.8], release_applied_ms=6,
                        rejected_held_enable_ms=8, rearmed_ms=20, first_motion_ms=22, inverse_increment_rad=-.00042,
                        eof_ms=63.1, released_at_ms=64, active_steps=21)
            limit=tmp/"限位.jsonl"
            cfg.write_text(json.dumps({"bindings":[{"axis":"LX","joint":"J1","rate":300.}],"deadzone":.15}),encoding="utf8")
            run_trial(session,record(tmp,"限位",[(0,0,False),(2,1,True),(25,1,True)]),trace=limit)
            hi=session.joints()["J1"]["maximum"]
            targets=[r["joints"]["J1"]["target"] for r in load_lines(limit) if r["event"]=="sample"]
            assert abs(max(targets)-hi)<1e-10 and min(targets)>=session.joints()["J1"]["minimum"]
            report["limit_rad"]=max(targets)

            source_state=snapshot(session)
            def cancelled():
                cancelled.count+=1
                return cancelled.count>13
            cancelled.count=0
            try:
                run_trial(session,STOCK,output=tmp/"取消.json",trace=tmp/"取消.jsonl",cancelled=cancelled)
            except InterruptedError:
                pass
            else:
                raise AssertionError("取消未生效")
            assert not any(tmp.glob("取消.*")) and not any(tmp.glob(".armstudio-export-*"))
            assert snapshot(session)==source_state
            occupied=tmp/"保留.json"
            occupied.write_bytes(b"unchanged")
            bad=cli(project.root,STOCK,"--output",occupied,"--trace",tmp/"冲突.jsonl")
            assert bad.returncode==2 and occupied.read_bytes()==b"unchanged" and not (tmp/"冲突.jsonl").exists()
            def concurrent_output():
                if not (tmp/"抢先.jsonl").exists() and list(tmp.glob(".armstudio-export-*")):
                    (tmp/"抢先.jsonl").write_bytes(b"other writer")
                return False
            try:
                run_trial(session,pulse,output=tmp/"未发布.json",trace=tmp/"抢先.jsonl",cancelled=concurrent_output)
            except FileExistsError:
                pass
            else:
                raise AssertionError("并发写入的目标应被保留")
            assert (tmp/"抢先.jsonl").read_bytes()==b"other writer" and not (tmp/"未发布.json").exists()
            assert not any(tmp.glob(".armstudio-export-*"))
            stop=cli(project.root,STOCK,"--stop-file",occupied,"--trace",tmp/"停止.jsonl")
            assert stop.returncode==130 and not (tmp/"停止.jsonl").exists()
            cfg.write_text('{"mode":"oops"}',encoding="utf8")
            invalid=cli(project.root,STOCK)
            assert invalid.returncode==2 and b"input/gamepad.json" in invalid.stderr
            report.update(cancelled_and_clean=True, conflict_preserved=True, concurrent_output_preserved=True,
                          bad_mapping_rejected=True)
        finally:
            window.close()
            app.processEvents()
        assert project_files(source)==source_files and xinput.return_value.read.call_count==0
        report["source_files_unchanged"]=len(source_files)
    if args.report:
        args.report.write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
    print(json.dumps(report,ensure_ascii=True))


if __name__=="__main__":
    main()
