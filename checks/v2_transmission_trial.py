"""从实际 Qt 菜单在临时旧 V2 副本试用传动，核对保存、恢复、运行权与 F5。"""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from math import radians
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch
import xml.etree.ElementTree as ET

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from studio.example_workspace import copy_template
from studio.motion_replay import _pack
from studio.project import Project


SCRIPT = """from math import degrees, radians
drive = arm.transmission()
assert drive["enabled"] and drive["payload_kg"] == .2
arm.set_target("J1", radians(55))
arm.wait(.2)
print(f'试用 200 g · 0.20 s · J1 {degrees(arm.joints()["J1"]["value"]):.4f}°')
"""


def snapshot(path):
    return {p.relative_to(path): sha256(p.read_bytes()).hexdigest()
            for p in path.rglob("*") if p.is_file()}


def old_copy(p):
    p.data.pop("transmission")
    p.data.update(name="我的旧工程 · 继续调试", scripts=["scripts/我保留的脚本.py"])
    (p.root / p.data["scripts"][0]).write_text(SCRIPT, encoding="utf8")
    (p.root / "我的设置.txt").write_text("私人副本中的原有数据", encoding="utf8")
    xml = p.root / p.data["robot"]
    model = ET.parse(xml)
    for parent in model.iter():
        for child in list(parent):
            if "pinion_index" in child.get("name", ""):
                parent.remove(child)
    model.write(xml, encoding="utf-8", xml_declaration=True)


def run(temp, report):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(temp / "设置")
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W, QtTest as T
    from studio.recent_projects import RecentProjects
    from studio.ui import MainWindow
    from studio.checkpoint import save as checkpoint
    from studio.workbench_checkpoint import restore_path
    from studio.workbench_transmission import _owner
    app = W.QApplication.instance() or W.QApplication([])
    for font in ("msyh.ttc", "msyhbd.ttc"):
        G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + font)
    app.setFont(G.QFont("Microsoft YaHei", 9))
    p = copy_template(APP / "examples/V2_J1_J2", temp / "我的旧副本", prepare=old_copy)
    initial = snapshot(p.root)
    unchanged = deepcopy(p.data)
    win = MainWindow(p, recent=RecentProjects(temp / "设置/recent.json"))
    win.physics_timer.stop()
    win.display_timer.stop()
    win.resize(560, 480)
    win.show()
    app.processEvents()
    menu = win.findChild(G.QAction, "action_transmission")
    original_title = win.windowTitle()
    pose_width = win.pose_text.width()
    s = win.session
    original = _pack(s.engine._recording_files)[0]
    result = dict(platform=app.platformName(), device_pixel_ratio=win.devicePixelRatioF(),
                  original=original, blocked=[])

    def choose(callback):
        actions = []
        def interact():
            dlg = app.activeModalWidget()
            try:
                assert dlg.objectName() == "transmissionDialog"
                callback(dlg)
                actions.append(None)
            except BaseException as exc:
                actions.append(exc)
            finally:
                if dlg and dlg.isVisible():
                    dlg.reject()
        C.QTimer.singleShot(35, interact)
        menu.trigger()
        assert actions, win.console.toPlainText()
        if actions[0]:
            raise actions[0]

    def denied(kind, phrase):
        assert phrase in _owner(win), kind
        menu.trigger()
        assert phrase in win.statusBar().currentMessage(), kind
        win.statusBar().clearMessage()
        result["blocked"].append(kind)

    def estimated(d):
        assert d.quick.isVisible() and not d.enabled.isChecked()
        if s.status == "running":
            assert d.pause.isVisible() and not d.quick.isEnabled()
            d.pause.click()
            assert s.status == "paused"
        assert d.quick.isEnabled()
        d.quick.click()
        assert not d.isVisible(), d.error.text()

    def weigh(d):
        assert d.restore.isVisible() and d.enabled.isChecked()
        d.load.setValue(200.)
        d.fields["J2","speed_rad_s"].setValue(60.)
        T.QTest.keyClick(d.load, C.Qt.Key_Return)
        assert d.isVisible() and "transmission" not in p.data
        assert d.trial.isEnabled() and not d.quick.isEnabled()
        d.trial.click()
        assert not d.isVisible(), d.error.text()

    def inspect(d):
        assert "本次试用" in d.status.text() and "旧版" in d.status.text()
        assert d.load.value() == 200 and d.fields["J2","speed_rad_s"].value() == 60
        assert d.values() == s.transmission() and not d.trial.isEnabled() and d.save.isEnabled()
        if report:
            assert d.grab().save(str(report.with_suffix(".png")))
        d.resize(460, 370)
        app.processEvents()
        scroller = d.findChild(W.QScrollArea)
        assert scroller.verticalScrollBar().maximum() > 0
        assert scroller.horizontalScrollBar().maximum() == 0
        for b in d.findChildren(W.QPushButton):
            if b.isVisible():
                assert d.rect().contains(b.mapTo(d,b.rect().bottomRight()))
        result["narrow_dialog"] = [d.width(), d.height()]
        d.load.setValue(456)
        d.reject()

    def restore(d):
        assert d.restore.isEnabled() and d.restore.isVisible()
        d.restore.click()
        assert not d.isVisible(), d.error.text()

    def blocked_after_open(d):
        d.load.setValue(250)
        s.schedule([(.5, {"J1": radians(35)})])
        d.trial.click()
        assert "轨迹" in d.error.text() and s.trajectory_active
        assert d.isVisible() and s.transmission()["payload_kg"] == .2
        d.reject()

    def stale_assets(d):
        d.restore.click()
        assert d.isVisible() and "机器人资源" in d.error.text(), d.error.text()
        d.reject()

    def save(d):
        d.save.click()
        assert not d.isVisible(), d.error.text()

    def custom(d):
        assert d.fields["J1","speed_rad_s"].value() == 56.12
        d.fields["J2","torque_nm"].setValue(.73)
        d.trial.click()
        assert not d.isVisible()

    try:
        assert not s.transmission()["enabled"] and s.engine.model.nuserdata == 0
        win._transport("start")
        choose(estimated)
        assert s.transmission()["enabled"] and s.engine.model.nuserdata == 6
        assert win.session is s and win.tip_drag.engine is s.engine
        choose(weigh)
        config = s.transmission()
        assert config["payload_kg"] == .2 and config["J2"]["speed_rad_s"] == radians(60)
        assert "本次试用" in win.windowTitle() and "200 g" in win.windowTitle()
        assert win.pose_text.width() == pose_width and "接触" in win.pose_text.text()
        assert s.engine.project is not p and s.project is p and p.data == unchanged
        trial_hash = _pack(s.engine._recording_files)[0]
        assert trial_hash != original
        result.update(temporary=trial_hash, title=win.windowTitle(), pose_width=pose_width)
        with s.fork() as shadow:
            assert shadow.transmission() == config and shadow.engine.model.nuserdata == 6
            assert shadow.project.data == unchanged
        choose(inspect)
        assert s.transmission() == config and initial == snapshot(p.root)
        win._transport("reset")
        assert s.transmission() == config
        choose(restore)
        assert original == _pack(s.engine._recording_files)[0]
        assert win.windowTitle() == original_title and s.engine.model.nuserdata == 0
        assert s.engine.project is p and p.data == unchanged and snapshot(p.root) == initial
        result["restored_exact_fingerprint"] = True

        choose(estimated)
        choose(weigh)
        old_engine = s.engine
        xml = p.root / p.data["robot"]
        raw = xml.read_bytes()
        try:
            xml.write_bytes(raw + b"\n")
            choose(stale_assets)
        finally:
            xml.write_bytes(raw)
        assert s.engine is old_engine and s.transmission() == config
        assert initial == snapshot(p.root)
        result["rejected_robot_change"] = True
        win.save_project()
        assert p.data == unchanged and initial == snapshot(p.root) and s.transmission() == config

        saved = temp / "有临时传动的现场.armstate"
        checkpoint(s, saved)
        with patch.object(W.QMessageBox, "question", return_value=W.QMessageBox.StandardButton.Yes):
            assert restore_path(win, saved)
        s = win.session
        assert win.project.data == unchanged and s.transmission() == config
        assert s.project is win.project and s.engine.project is not s.project
        win.save_project()
        assert initial == snapshot(p.root)
        result["checkpoint_keeps_override_separate"] = True

        choose(blocked_after_open)
        denied("paused_trajectory", "轨迹")
        win._transport("reset")
        s.teach.start()
        denied("teaching", "示教")
        assert s.teach.active
        s.teach.stop()
        s.start_recording()
        denied("recording", "录像")
        assert s.stop_recording()["frames"] == 1
        instruments = win.show_tool("instruments")
        instruments.toggle_record()
        denied("instrument_recording", "录像")
        assert instruments.recording
        instruments.stop_record()
        instruments.close()
        with patch("studio.gamepad.XInput.devices", return_value=[]):
            pad = win.show_tool("gamepad")
            pad.source.setCurrentIndex(pad.source.findData("sim"))
            pad.start_button.click()
            assert pad.jog.phase != "off"
            denied("screen_gamepad", "手柄")
            assert pad.jog.phase != "off"
            pad.stop_button.click()
            pad.close()
            app.processEvents()
        win._transport("reset")
        win.tip_drag.trial.start([(.1, dict(J1=radians(33)))], owner="tip")
        denied("motion_trial", "试走")
        win.tip_drag.trial.clear()
        win.script_clock.setChecked(True)
        win.run_btn.command.trigger()
        assert win.runner.active
        denied("script", "脚本")
        win.physics_timer.start()
        stop = monotonic() + 30
        while win.runner.active and monotonic() < stop:
            T.QTest.qWait(15)
        win.physics_timer.stop()
        assert win.runner.last_result == "脚本完成", win.console.toPlainText()
        rows = [json.loads(r) for r in win.runner.last_record.read_bytes().splitlines()]
        result["script"] = "".join(r["text"] for r in rows if r["event"] == "output").strip()
        assert "试用 200 g" in result["script"] and trial_hash in json.dumps(rows[0])
        assert s.transmission() == config and p.data == unchanged
        win._transport("pause")
        win.save_as(temp / "正常另存")
        assert win.project.root != p.root and win.project.data == unchanged
        assert not win.session.transmission()["enabled"] and win.windowTitle() == original_title
        for path, stamp in initial.items():
            for source in (win.project.root,p.root):
                assert sha256((source / path).read_bytes()).hexdigest() == stamp, path
        assert win.open_project(p.root)
        assert original == _pack(win.session.engine._recording_files)[0]
        result["save_copy_reopen_original_inputs_unchanged"] = True
        s = win.session
        choose(estimated)
        choose(weigh)
        choose(save)
        stored = Project.open(p.root)
        assert stored.data == dict(unchanged, transmission=config) and win.session.transmission() == config
        assert win.windowTitle() == original_title
        with (p.root / "我的设置.txt").open(encoding="utf8") as f:
            assert f.read() == "私人副本中的原有数据"
        assert win.open_project(p.root)
        assert _pack(win.session.engine._recording_files)[0] == trial_hash
        result["explicit_save_restores_trial_on_reopen"] = True
        stored.data["transmission"] = {"enabled":True, "payload_kg":.2, "J1":{"speed_rad_s":radians(56.123456)}}
        stored.save()
        assert win.open_project(p.root)
        s = win.session
        previous = s.transmission()
        before = snapshot(p.root)
        choose(custom)
        assert s.transmission()["J1"] == previous["J1"] and s.transmission()["J2"]["torque_nm"] == .73
        choose(restore)
        assert s.transmission() == previous and snapshot(p.root) == before
        result["custom_full_precision_restored"] = True
        return result
    finally:
        win.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="可选验收 JSON 和同名 PNG")
    args = parser.parse_args()
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="旧工程试用 ") as folder:
        data = run(Path(folder), args.report)
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(text + "\n", encoding="utf8")
    print(text)
