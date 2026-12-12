"""走主窗口打开增益实验，对齐首次接触并定位两份归档。"""
import csv
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_compare import DEMO


def check(folder):
    main=MainWindow(Project.create(folder/"project"))
    main.show()
    main.findChild(G.QAction,"action_runs").trigger()
    lab=main.workbenches["runs"]
    lab.compare_button.click()
    panel=lab.comparison
    assert panel.isVisible() and not panel.export.isEnabled()
    def ready():
        await_condition(lambda: panel.result is not None or panel.work is None,
                        "对照任务超时")
        assert panel.result is not None,panel.notes.text()
        return panel.result
    panel.demo.click()
    base=ready()
    assert base.signal=="joint:shoulder" and len(base.points)==91
    assert base.metrics["b"]["rms"]>base.metrics["a"]["rms"]*4
    assert panel.export.isEnabled() and all(b.isEnabled() for b in panel.replay_buttons)
    panel.mode.setCurrentIndex(panel.mode.findData("error"))
    panel.alignment.setCurrentIndex(panel.alignment.findData("contact"))
    ready()
    panel.contact.setCurrentText("cube ↔ paddle")
    by_contact=ready()
    assert all(abs(x-y)<1e-10 for x,y in zip(by_contact.anchors,(.38,.4))),by_contact.anchors
    index=min(range(len(by_contact.points)),key=lambda i:abs(by_contact.points[i]["t"]))
    xx=round(panel.plot._x(0))
    QTest.mouseClick(panel.plot,C.Qt.MouseButton.LeftButton,pos=C.QPoint(xx,round(panel.plot.plot_rect().center().y())))
    assert panel.plot.index==index and "采样" in panel.cursor.text()
    QTest.keyClick(panel.plot,C.Qt.Key.Key_Right)
    assert panel.plot.index==index+1
    QTest.keyClick(panel.plot,C.Qt.Key.Key_Left)
    assert panel.plot.index==index
    assert panel.grab().save(str(ROOT/"evidence/run-compare-window.png"))
    live_state = main.session.engine.data.qpos.copy()
    panel.pair_button.click()
    twin=panel.paired
    await_condition(lambda:twin.loader is None and (all(not v.image.isNull() for v in twin.views) or not twin.pair),
                    "双模型窗口载入超时")
    assert len(twin.pair)==2,twin.views[0].cover
    assert [round(v.state()["time"],3) for v in twin.pair]==[.38,.40]
    assert all(not r.state()["interpolated"] for r in twin.pair)
    assert all("cube" in {c["a"] for c in v.state()["contacts"]}|{c["b"] for c in v.state()["contacts"]} for v in twin.pair)
    twin.views[1].tools.move([75.,-51.,.49,*twin.views[1].center])
    await_condition(lambda:twin.views[1].tools.phase.state()==C.QAbstractAnimation.State.Stopped and
                    abs(twin.views[0].azimuth-75.)<1e-6,"B 的取景没有同步到 A")
    twin.go_to(.011)
    assert all(r.state()["interpolated"] for r in twin.pair)
    twin.smooth.click()
    assert all(not r.state()["interpolated"] for r in twin.pair)
    assert [round(r.state()["time"],3) for r in twin.pair]==[.38,.40]
    twin.zero.click()
    twin.tick()
    assert twin.grab().save(str(ROOT/"evidence/run-compare-poses.png"))
    twin.play.click()
    await_condition(lambda:twin.time_s>.03,"双视图同步播放未推进")
    twin.play.click()
    assert not twin.playing
    assert (main.session.engine.data.qpos==live_state).all()
    twin.close()
    await_condition(lambda:panel.paired is None,"关闭后未释放两个归档")
    poses=[]
    for side,button in enumerate(panel.replay_buttons):
        button.click()
        viewer=main.workbenches["replay"]
        await_condition(lambda: viewer.loader is None and viewer.replay is not None,"三维对照链接超时")
        assert viewer.path==by_contact.paths[side] and abs(viewer.time_s-by_contact.anchors[side])<1e-10
        poses.append(dict(log=viewer.path.name,time_s=viewer.time_s,
                          angle=viewer.replay.state()["joints"]["shoulder"]["value"]))
    panel.mode.setCurrentIndex(panel.mode.findData("delta"))
    assert "B − A" in panel.cursor.text()
    panel.alignment.setCurrentIndex(panel.alignment.findData("manual"))
    ready()
    panel.anchors[0].setValue(.18)
    panel.anchors[1].setValue(.21)
    manual=ready()
    assert manual.anchors==(.18,.21)
    p=next((i for i,q in enumerate(manual.points) if q["a"]["observed"] and not q["b"]["observed"]),None)
    assert p is not None
    panel.pick(p)
    assert panel.replay_buttons[0].isEnabled() and not panel.replay_buttons[1].isEnabled()
    assert "插值" in panel.cursor.text(),panel.cursor.text()
    out=folder/"比较.csv"
    with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(out),"CSV")):
        panel.export.click()
    with out.open(encoding="utf-8-sig",newline="") as f:
        rows=list(csv.DictReader(f))
    assert len(rows)==len(manual.points) and rows[p]["b_observed"]=="False"
    panel.signal.setCurrentIndex(panel.signal.findData("object:cube:y"))
    assert ready().unit=="mm"
    # Fix a missing source while a previous selection is still being loaded.
    bad=folder/"missing.jsonl"
    panel.set_file(1,bad)
    await_condition(lambda:panel.work is None,"坏路径未返回")
    assert panel.result is None and not panel.export.isEnabled() and "missing.jsonl" in panel.notes.text()
    standalone=folder/"copied.jsonl"
    shutil.copyfile(DEMO/"bench-kp4.jsonl",standalone)
    panel.set_file(1,standalone)
    ready()
    assert not panel.replay_buttons[1].isEnabled() and not panel.pair_button.isEnabled() and "归档" in panel.notes.text()
    panel.set_file(1,bad)
    panel.demo.click()
    assert ready().signal=="joint:shoulder"
    gapdir=folder/"dropped"
    gapdir.mkdir()
    shutil.copytree(DEMO/"models",gapdir/"models")
    dropped=gapdir/"missing-frames.jsonl"
    lines=[]
    for line in (DEMO/"bench-kp4.jsonl").read_text(encoding="utf8").splitlines():
        item=json.loads(line)
        if item.get("event")!="sample" or not .21<item["t"]<.79:
            lines.append(line)
    dropped.write_text("\n".join(lines)+"\n",encoding="utf8")
    panel.set_file(1,dropped)
    ready()
    panel.alignment.setCurrentIndex(panel.alignment.findData("start"))
    ready()
    panel.pair_button.click()
    gapped=panel.paired
    await_condition(lambda:gapped.loader is None,"缺帧记录未载入")
    assert gapped.pair
    gapped.go_to(.5)
    assert not gapped.views[0].cover and "缺口" in gapped.views[1].cover
    gapped.go_to(1)
    assert all(not v.cover for v in gapped.views)
    assert main.close()
    return dict(samples=len(base.points),shoulder_rms_deg=[base.metrics[s]["rms"] for s in ("a","b")],
                contact_anchors_s=by_contact.anchors,linked_poses=poses,manual_csv_rows=len(rows),
                interpolated_replay_disabled=True,missing_archive_disables_only_its_pose=True,
                replaced_pending_load=True,dual_replay=dict(linked_orbit_from_b=True,at_contact_s=[.38,.40],
                synchronized_play=True,independent_live_state=True,interpolated_and_sample_hold=True,
                one_sided_gap_hidden_and_recovered=True))


if __name__=="__main__":
    from plot_pixels import configure_font
    app=W.QApplication([])
    configure_font(app)
    with TemporaryDirectory(prefix="armstudio-ab-") as temp:
        data=check(Path(temp))
    text=json.dumps(data,indent=2,ensure_ascii=False)
    (ROOT/"evidence/run-compare-window.json").write_text(text+"\n",encoding="utf8")
    print(text)
