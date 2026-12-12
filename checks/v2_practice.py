"""Exercise all five V2 starts from the ordinary new-experiment dialog."""
import argparse
from hashlib import sha256
import json
from math import radians
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from time import monotonic,sleep

from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.ui import MainWindow
from studio.v2_practice import PRACTICES
from studio.workbench_teach import TeachExportDialog


def tree(root):
    return {p.relative_to(root).as_posix():sha256(p.read_bytes()).hexdigest() for p in root.rglob("*") if p.is_file()}


def exercise(folder,image):
    source=ROOT/"examples/V2_J1_J2"
    existing=Project.open(source).save_as(folder/"我原来的 V2")
    existing.data.pop("transmission",None)
    existing.save()
    old=tree(existing.root)
    bundled=tree(source)
    app=W.QApplication.instance()
    host=MainWindow(existing)
    host.physics_timer.stop()
    host.display_timer.stop()
    host.resize(1260,800)
    host.show()
    host.activateWindow()
    QTest.qWait(70)
    def wait(done,sec=15):
        stop=monotonic()+sec
        while not done():
            app.processEvents()
            sleep(.004)
            assert monotonic()<stop,host.console.toPlainText()[-300:]

    result=dict(platform=app.platformName(),scale=host.devicePixelRatioF(),hardware=False)
    directories=[]
    try:
        for key,(title,guide) in PRACTICES.items():
            dialog=host._new_experiment()
            assert dialog.entry["id"]=="v2_j1_j2"
            dialog.parent_path.setText(str(folder))
            idx=next(i for i in range(dialog.experiment.count())
                     if tuple(dialog.experiment.itemData(i))==("practice",key))
            if key=="detour":
                offered=[tuple(dialog.experiment.itemData(i))[1] for i in range(dialog.experiment.count())
                         if tuple(dialog.experiment.itemData(i))[0]=="practice"]
                assert offered==["detour","spaces","controller","teaching","encoder","loaded"]
            dialog.experiment.setCurrentIndex(idx)
            assert guide in dialog.guide.text()
            intended=dialog.project_name.text()
            if key=="encoder":
                dialog.project_name.setText("我自选的编码器实验")
                dialog.project_name.setModified(True)
                dialog.experiment.setCurrentIndex(0)
                dialog.experiment.setCurrentIndex(idx)
                intended="我自选的编码器实验"
            assert dialog.project_name.text()==intended
            if image and key=="detour":
                app.processEvents()
                assert dialog.grab().save(str(image))
            QTest.mouseClick(dialog.clone,C.Qt.MouseButton.LeftButton)
            wait(lambda: not dialog.isVisible())
            assert host.project.root==folder/intended
            assert host.session.transmission()["payload_kg"]==(1.5 if key=="loaded" else 0.)
            assert (host.project.root/"练习说明.md").is_file()
            assert not any(host.project.root==p for p in directories)
            directories.append(host.project.root)
            if key=="detour":
                s=host.session
                project=Project.open(host.project.root)
                targets={"J1":radians(65),"J2":radians(80)}
                assert project.data["planning_targets"]==targets and project.data["transmission"]["payload_kg"]==0
                assert [obj["name"] for obj in project.data["scene"]]==["table","survey_post"]
                assert "定位首个受阻构型" in (project.root/"练习说明.md").read_text("utf8")
                planner=host.workbenches["planning"]
                assert planner.isVisible() and planner.targets()==targets and guide in planner.detail.text()
                assert planner.worker is planner.result is None and not planner.execute.isEnabled()
                def state():
                    d=s.engine.data
                    return (s.clock,s.status,s.command_timestamp,s.trajectory_active,
                            d.qpos.tobytes(),d.qvel.tobytes(),d.ctrl.tobytes())
                original=state()
                assert s.clock==0 and not s.trajectory_active and s.command_timestamp is None
                QTest.mouseClick(planner.search_button,C.Qt.MouseButton.LeftButton)
                wait(lambda:planner.worker is None)
                assert planner.result.code=="detour" and len(planner.result.points)>2
                QTest.mouseClick(planner.cspace_button,C.Qt.MouseButton.LeftButton)
                dock=host.configuration_dock
                assert dock.isVisible() and dock.label=="规划绕行" and dock.first_blocked is None
                detour_frames=len(dock.line)
                assert host.show_tool("planning") is planner
                planner.direct_chart.trigger()
                assert dock.label=="原关节直线" and dock.first_blocked is not None
                dock.hit_action.trigger()
                assert any(set(c["pair"])=={"forearm_rail","survey_post"} for c in dock.frame["contacts"])
                assert state()==original
                result[key]=dict(first_practice=True,goal_deg=[65,80],payload_kg=0,
                                 direct_frames=len(dock.line),direct_blocked=sum(row["blocked"] for row in dock.line),
                                 detour_frames=detour_frames,detour_blocked=0,unchanged_live_clock_s=s.clock)
            elif key=="spaces":
                d=host.configuration_dock
                wait(lambda:d.comparison.result is not None)
                data=d.comparison.result
                assert d.slider.value()==40 and d.comparison.selected=="joint"
                assert not data["joint"]["ok"] and data["cartesian"]["ok"]
                assert "123.76 mm" in d.comparison.delta.text()
                d.comparison.swap_action.trigger()
                assert d.comparison.selected=="cartesian" and d.slider.value()==40
                assert host.session.clock==0 and host.project.data["transmission"]["payload_kg"]==0
                result[key]=dict(poses=81,progress=.5,separation_mm=123.76,unchanged_live_clock_s=0.)
            elif key=="loaded":
                strip=host.tip_drag.strip
                assert strip.isVisible() and strip.table and not strip.table.isVisible()
                trial=host.tip_drag.trial
                def observe_trial():
                    strip.run.click()
                    wait(lambda: trial.result or trial.failed)
                    assert trial.result,trial.summary.toolTip()
                    return trial.result
                fast=observe_trial()
                assert fast.first_hit and fast.first_hit["step"]==472
                trial.leave.click()
                strip.list_plans()
                next(a for a in strip.library.actions() if a.text()=="02 限速").trigger()
                slow=observe_trial()
                assert slow.ok and abs(slow.duration-2.096)<1e-8
                assert host.session.clock==0
                trial.leave.click()
                result[key]=dict(fast_contact_s=fast.first_hit["time"],slow_duration_s=slow.duration)
            elif key=="controller":
                pad=host.workbenches["gamepad"]
                assert host.gamepad_dock.contains(pad) and pad.jog.phase=="off"
                assert host.project.data["scene"][-1]["name"]=="guard"
                result[key]=dict(docked=True,not_acquired=True)
            elif key=="teaching":
                export=host.findChild(TeachExportDialog)
                assert export
                wait(lambda: export.fit.generate.isEnabled())
                preview=export.fit.preview
                rows=len(preview.keys)
                assert 3<=rows<120 and abs((len(preview.take.raw)-1)*preview.take.model["timestep"]-3.)<.003
                export.fit.generate.click()
                wait(lambda: app.activeModalWidget() is None)
                script=host.project.root/host.scripts.currentData()
                assert script.is_file() and script.name not in ("01_two_axes.py","02_transmission.py")
                host.workspace.select("program")
                editor=host.show_tool("editor")
                editor.open_path(script)
                host.script_clock.setChecked(True)
                host.physics_timer.start()
                editor.window().activateWindow()
                editor.code.setFocus()
                wait(editor.code.hasFocus)
                QTest.keyClick(editor.code,C.Qt.Key.Key_F5)
                wait(lambda:host.runner.active,5)
                wait(lambda:not host.runner.active,35)
                host.physics_timer.stop()
                record=Path(host.runner.last_record)
                last=json.loads(record.read_bytes().splitlines()[-1])
                assert last["result"]=="脚本完成",last
                result[key]=dict(frames=rows,simulated_seconds=last["t"],f5_completed=True)
            elif key=="encoder":
                enc=host.workbenches["encoder_live"]
                assert enc.loop and "软件回环" in enc.source_text
                wait(lambda:enc.overlay() is not None)
                enc.gap.click()
                wait(lambda:enc.overlay() is None)
                enc.gap.click()
                wait(lambda:enc.overlay() is not None)
                result[key]=dict(software=True,outage_recovered=True)
            else:
                raise AssertionError(f"未验证的练习 {key}")
            assert tree(existing.root)==old and tree(source)==bundled
        assert len(directories)==6
        result.update(independent_projects=len(directories),original_files_unchanged=len(old),template_files_unchanged=len(bundled))
        return result
    finally:
        with patch.object(W.QMessageBox,"question",return_value=W.QMessageBox.Discard):
            assert host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as work:
        folder=Path(work)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"settings")
        app=W.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        if app.platformName()=="offscreen":
            for f in ("msyh.ttc","msyhbd.ttc","segoeui.ttf"):
                G.QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+f)
            app.setFont(G.QFont("Microsoft YaHei UI"))
        report=json.dumps(exercise(folder,args.image),ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(report+"\n",encoding="utf8")
        print(report)
