"""Exercise exact sample links using the packaged R2 clamping run and a reset-boundary fixture."""
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.ui import MainWindow

EXAMPLE=ROOT/"assets/motion/r2-grip/transfer.jsonl"


def wait(check,note):
    begin=monotonic()
    while not check():
        if monotonic()-begin>35:
            raise AssertionError(note)
        QTest.qWait(20)
        sleep(.001)  # Let Python archive workers run between Qt's synthetic event waits.


def write_rows(path,rows):
    path.write_text("".join(json.dumps(row,ensure_ascii=False)+"\n" for row in rows),encoding="utf8")


def run(folder):
    project=Project.create(folder/"project")
    rundir=project.root/"runs"
    rundir.mkdir(exist_ok=True)
    # The replay window initially selects this other, most recent run. The link must take priority.
    latest=rundir/"other.jsonl"
    shutil.copyfile(EXAMPLE,latest)
    shutil.copytree(EXAMPLE.parent/"models",rundir/"models")
    owner=MainWindow(project)
    owner.show()
    owner.findChild(G.QAction,"action_runs").trigger()
    lab=owner.workbenches["runs"]

    def load(path):
        wait(lambda:lab.loader is None,"分析加载超时")
        lab.load(path)
        wait(lambda:lab.loader is None,"分析加载超时")
        assert lab.path==path.resolve()

    load(EXAMPLE)
    lab.joint.setCurrentText("jaw")
    physical=lab.analysis
    assert physical.spans[("cube","left_pad")]
    rect=lab.plot.plot_rect()
    wanted=physical.points[len(physical.points)//2]["t"]+.006
    x=round(rect.left()+(wanted-lab.plot.t0)*rect.width()/(lab.plot.t1-lab.plot.t0))
    hit_time=lab.plot.t0+(x-rect.left())*(lab.plot.t1-lab.plot.t0)/rect.width()
    expected=min(range(len(physical.points)),key=lambda i:abs(physical.points[i]["t"]-hit_time))
    QTest.mouseClick(lab.plot,C.Qt.MouseButton.LeftButton,pos=C.QPoint(x,round(rect.center().y())))
    assert lab.selected==expected and "偏差" in lab.sample_label.text()
    picked=physical.points[expected]
    assert f"{picked['error']:.5g}" in lab.sample_label.text()
    lab.unit.setCurrentIndex(1)
    assert lab.selected==expected and "m" in lab.sample_label.text()
    lab.unit.setCurrentIndex(0)

    def open_selected():
        assert lab.view_sample.isEnabled(),lab.view_sample.toolTip()
        QTest.mouseClick(lab.view_sample,C.Qt.MouseButton.LeftButton)
        viewer=owner.workbenches["replay"]
        wait(lambda:viewer.loader is None,"归档加载超时")
        row=lab.analysis.segment.samples[lab.selected]
        assert viewer.path==lab.path and viewer.replay is not None,viewer.message.text()
        assert viewer.segment==row["motion_segment"] and viewer.time_s==row["time"]
        state=viewer.replay.state()
        assert state["time"]==row["time"] and state["joints"]==row["joints"]
        assert not state["interpolated"]
        return viewer

    viewer=open_selected()
    assert viewer.export.isEnabled()
    pair=("cube","left_pad")
    first,last=physical.spans[pair][0]
    event=next(lab.events.item(i) for i in range(lab.events.count()) if
               "cube ↔ left_pad" in lab.events.item(i).text())
    lab.events.scrollToItem(event)
    lab.raise_()
    QTest.mouseClick(lab.events.viewport(),C.Qt.MouseButton.LeftButton,pos=lab.events.visualItemRect(event).center())
    assert lab.plot.times[lab.selected]==first and lab.contact.currentText()=="cube ↔ left_pad"
    assert lab.grab().save(str(ROOT/"evidence/analysis-link-curve.png"))
    original=viewer.replay
    assert open_selected() is viewer and viewer.replay is original
    QTest.qWait(140)
    assert pair in {tuple(sorted((c["a"],c["b"]))) for c in viewer.replay.state()["contacts"]}
    assert viewer.grab().save(str(ROOT/"evidence/analysis-link-pose.png"))

    # Actual poses reordered solely for segmentation edge cases. This is a format fixture, not a second run.
    rows=[json.loads(line) for line in EXAMPLE.read_text(encoding="utf8").splitlines()]
    samples=[row for row in rows if row["event"]=="sample"]
    edge=rundir/"boundary.jsonl"
    edge_rows=[rows[0],dict(event="exception",t=0.,traceback="测试起始事件"),dict(event="reset",t=0.),
               dict(event="reset",t=0.),dict(samples[0],t=0.),dict(event="reset",t=0.),
               dict(samples[20],t=0.),dict(samples[21],t=0.),dict(samples[22],t=.02),
               dict(samples[35],t=0.),dict(samples[36],t=.02)]
    write_rows(edge,edge_rows)
    load(edge)
    assert len(lab.segments)==4 and not lab.segments[0].samples
    for analysis_index,raw in enumerate((samples[0],samples[21],samples[35]),1):
        lab.segment.setCurrentIndex(analysis_index)
        assert lab.selected==0 and lab.analysis.segment.samples[0]["time"]==0
        assert open_selected() is viewer
        assert viewer.replay.state()["qpos"]==raw["qpos"] and viewer.segment==analysis_index-1
    for ai,raw in ((2,samples[22]),(3,samples[36])):
        lab.segment.setCurrentIndex(ai)
        rect=lab.plot.plot_rect()
        QTest.mouseClick(lab.plot,C.Qt.MouseButton.LeftButton,pos=C.QPoint(round(rect.right()),round(rect.center().y())))
        assert lab.plot.times[lab.selected]==.02
        open_selected()
        assert viewer.replay.state()["qpos"]==raw["qpos"]
    reasons={}
    legacy=folder/"old.jsonl"
    write_rows(legacy,[dict(event="start",t=0),dict(samples[0],t=0)])
    missing=folder/"missing-model.jsonl"
    write_rows(missing,rows[:2])
    for name,path,reason in [
        ("legacy",legacy,"缺少三维模型"),("missing_zip",missing,"缺少配套模型"),
        ("camera",ROOT/"evidence/vision-push-index.jsonl","摄像帧索引"),
        ("serial",ROOT/"evidence/workbench-r2-loopback.jsonl","串口记录"),
    ]:
        load(path)
        assert lab.analysis and not lab.view_sample.isEnabled() and reason in lab.view_sample.toolTip()
        assert reason in lab.statusBar().currentMessage()
        reasons[name]=lab.view_sample.toolTip()
    viewer.example.click()
    wait(lambda:viewer.loader is None,"内置回放未载入")
    assert viewer.replay and viewer.path==EXAMPLE.resolve() and viewer.export.isEnabled()
    viewer.load(edge)
    viewer.open_at(EXAMPLE,1,first)
    viewer.open_at(edge,2,0.)
    wait(lambda:viewer.loader is None,"最后一次定位未完成")
    assert viewer.path==edge and viewer.segment==2 and viewer.replay.state()["qpos"]==samples[35]["qpos"]
    owner.close()
    return dict(record="assets/motion/r2-grip/transfer.jsonl",joint="jaw",
                clicked_sample_s=picked["t"],clicked_target_mm=picked["target"],clicked_feedback_mm=picked["feedback"],
                clicked_error_mm=picked["error"],contact_pair=pair,first_observed_s=first,last_observed_s=last,
                simulation_file_switch_during_load=True,last_link_wins=True,reused_window_and_model=True,
                reset_format_fixture={"duplicate_time_uses_last":True,"distinct_zero_time_sections":3,
                                      "analysis_sections_including_event_only":4,"motion_sections":3},
                disabled_reasons=reasons,example_button=True)


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as temp:
        result=run(Path(temp))
    report=json.dumps(result,ensure_ascii=False,indent=2)
    (ROOT/"evidence/analysis-link.json").write_text(report+"\n",encoding="utf8")
    print(report)
