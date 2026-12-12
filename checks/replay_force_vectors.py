"""台架重力、R2 原始夹指读数、150% Qt 回放及影片解码交叉检查。"""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2 as cv
import numpy as np
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.control import Session
from studio.experiment_movie import ExperimentComposer
from studio.motion_replay import start_metadata
from studio.project import Project
from studio.replay_forces import force_sample, color_for
from studio.teach import write_event, sample_fields
from studio.ui import MainWindow
from studio.workbench_motion_export import MotionExportDialog
from studio.workbench_replay_forces import FORCE_LOG, FORCE_MOVIE


def bench_run(project):
    file = project.root/"runs/support.jsonl"
    file.parent.mkdir(exist_ok=True)
    with Session(project) as arm, file.open("x",encoding="utf8") as stream:
        write_event(stream,arm.clock,"start",script="台架静置",**start_metadata(arm.engine,file))
        for _ in range(10):
            arm.wait(.05)
            write_event(stream,arm.clock,"sample",**sample_fields(arm))
        write_event(stream,arm.clock,"end")
        mass = float(arm.engine.model.body_mass[arm.engine._objects["cube"]])
        assert mass == .07
    return file


def test_bench(w, path):
    w.load(path)
    await_condition(lambda: w.replay is not None,"台架加载",35)
    w.info_tabs.setCurrentWidget(w.forces)
    w.seek_time(w.times[-1])
    w.forces.enabled.click()
    w.forces.focus.click()
    w._tick()
    assert w.replay is not None, w.message.text()
    raw = w.replay.state()
    support = force_sample(raw,"cube")
    table = force_sample(raw,"table")
    vectors = np.array([p.force for p in support.points])
    assert len(support.points)==4 and support.unknown==0 and support.inactive==0
    assert np.allclose(vectors,-np.array([p.force for p in table.points]))
    assert np.allclose(vectors.sum(axis=0),[0,0,.07*9.81],atol=1e-6)
    corners = np.array([point.position for point in support.points])
    assert np.allclose(np.ptp(corners,axis=0),[.05,.05,0],atol=1e-5)
    w.forces.target.setCurrentText("table")
    assert "cube → table" in w.forces.detail.toPlainText() and "-0.1717" in w.forces.detail.toPlainText()
    w.forces.target.setCurrentText("cube")
    w._tick()
    assert w.grab().save(str(ROOT/"evidence/replay-force-support.png"))
    return dict(mass_kg=.07,support_N=vectors.sum(axis=0).tolist(),force_per_point_N=vectors.tolist(),
                world_points_m=corners.tolist(),opposite_target_negated=True)


def verify_encoded(w, path, cfg):
    cap = cv.VideoCapture(str(path))
    try:
        n = round(cap.get(cv.CAP_PROP_FRAME_COUNT))
        assert n==cfg.frames() and n>40
        errors = []
        h, width = cfg.height,cfg.width
        # 首帧、双侧夹持、帧间保持、释放以及末帧。
        for i in (0, min(n-1, int(1.5*cfg.fps)),n//2,n-4,n-1):
            cap.set(cv.CAP_PROP_POS_FRAMES,i)
            ok,bgr = cap.read()
            assert ok and bgr.shape == (h,width,3)
            t = min(cfg.end,cfg.start+i*cfg.speed/cfg.fps)
            w.replay.seek(cfg.segment,t,cfg.interpolate)
            v = cfg.view
            expected = w.replay.render(width,h,v.azimuth,v.elevation,v.distance,v.center,
                                       v.collision,v.axes,v.trail)
            delta = cv.absdiff(bgr,cv.cvtColor(expected,cv.COLOR_RGB2BGR))
            mae = float(delta.mean())
            assert mae < 5,(i,mae,cfg,w.replay.force_overlay,delta[:h//2].mean(),delta[h//2:].mean())
            errors.append(dict(frame=i,playback_s=t,pose_force_s=w.replay.state()["time"],mae=mae))
        return dict(frames=n,fps=cfg.fps,size=[width,h],sampled_frames=errors)
    finally:
        cap.release()


def export(w, temp):
    file = temp/"方块世界受力.mp4"
    settings,errors = [],[]
    def drive():
        dlg = W.QApplication.activeModalWidget()
        try:
            assert isinstance(dlg,MotionExportDialog) and "世界受力" in dlg.message.text()
            dlg.start_time.setValue(2.5)
            dlg.end_time.setValue(7.0)
            dlg.fps.setValue(20)
            with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(file),"MPEG-4 视频 (*.mp4)")):
                dlg.export.click()
            await_condition(lambda: dlg.proc is None,dlg.message.text(),90)
            assert dlg.published==file,dlg.message.text()
            settings.append(dlg.options())
        except BaseException as exc:
            errors.append(exc)
        finally:
            if dlg: dlg.close()
    C.QTimer.singleShot(30,drive)
    w.export.click()
    if errors: raise errors[0]
    return file,verify_encoded(w,file,settings[0])


def check_report(w,temp):
    dialog = MotionExportDialog(w)
    dialog.layout_mode.setCurrentIndex(1)
    dialog.start_time.setValue(4.097)
    dialog.end_time.setValue(4.147)
    cfg = dialog.options()
    assert cfg.experiment and cfg.force_overlay == w.replay.force_overlay
    file = temp/"力图和记录曲线.mp4"
    dialog.begin(file)
    await_condition(lambda: dialog.proc is None,"实验影片渲染",40)
    assert dialog.published == file, dialog.message.text()
    dialog.close()
    cap = cv.VideoCapture(str(file))
    composer = ExperimentComposer(w.path,w.replay,cfg,lambda:False)
    try:
        ok,bgr = cap.read()
        assert ok
        cursor = w.replay.seek(w.segment,cfg.start,cfg.interpolate)
        v = cfg.view
        rgb = w.replay.render(*composer.viewport_size,v.azimuth,v.elevation,v.distance,v.center,
                              v.collision,v.axes,v.trail)
        expected = composer.compose(rgb,cfg.start,cursor)
        mae = float(cv.absdiff(bgr,expected).mean())
        assert mae < 5
        return dict(frames=cfg.frames(),first_frame_mean_error=mae)
    finally:
        composer.close()
        cap.release()


def check_projection(w, sample):
    # 取几何投影坐标，以独立像素邻域核对两侧指垫和桌面各自的箭尾、箭身。
    r = w.replay
    view = w.viewport
    width, height = 704,416
    rgb = r.render(width,height,view.azimuth,view.elevation,view.distance,view.center,False,False,False)
    camera = r.pick_frame(None,False)
    rows = []
    for point in sample.points:
        start = np.array(camera.project(point.position))*[width,height]
        tip = np.array(camera.project(point.end(w.forces.scale.value())))*[width,height]
        length = np.linalg.norm(start-tip)
        color = np.array(list(bytes.fromhex(color_for(point.other)[1:])),dtype=float)
        def found(xy):
            x,y = np.rint(xy).astype(int)
            assert 3<=x<width-3 and 3<=y<height-3
            patch = rgb[y-3:y+4,x-3:x+4].astype(float)
            return bool(np.linalg.norm(patch-color,axis=2).min()<65)
        rows.append((point.other,float(length),found(start),found(.55*start+.45*tip)))
    for name in ("left_pad","right_pad","table"):
        group = [x for x in rows if x[0]==name]
        assert any(x[2] and x[3] and x[1]>8 for x in group),group
    return rows


def run(temp,publish):
    project = Project.open(ROOT/"examples/bench").save_as(temp/"受力试验")
    host = MainWindow(project)
    host.show()
    w = host.show_tool("replay")
    try:
        w.resize(1010,610)
        support = test_bench(w,bench_run(project))
        w.forces.sample.click()
        await_condition(lambda: w.replay is not None and w.path==FORCE_LOG and w.time_s==3.512,"R2 原始受力样例",35)
        assert w.info_tabs.currentWidget() is w.forces and "left_pad → cube" in w.forces.detail.toPlainText()
        w.seek_time(4.097)
        measured = w.replay.state()
        assert measured["time"] < w.time_s and not measured["interpolated"]
        assert np.array_equal(w.replay._engine.data.qpos,measured["qpos"])
        assert f"{measured['time']:.3f}" in w.message.text() and "4.097" in w.message.text()
        w.forces.enabled.click()
        assert w.replay.state()["interpolated"] and not np.array_equal(w.replay._engine.data.qpos,measured["qpos"])
        w.forces.enabled.click()
        assert not w.replay.state()["interpolated"] and np.array_equal(w.replay._engine.data.qpos,measured["qpos"])
        w.axes.setChecked(False)
        w.trail.setChecked(False)
        w.viewport.azimuth,w.viewport.elevation = 260,-28
        w.viewport.center,w.viewport.distance = [.086,.144,.028],.25
        w.forces.scale.setValue(68)
        w._tick()
        samples = force_sample(measured,"cube")
        assert len(samples.points)>=8
        forces = {}
        for side in ("left_pad","right_pad"):
            selected = [p for p in samples.points if p.other==side]
            opposite = [p for p in force_sample(measured,side).points if p.other=="cube"]
            assert len(selected)==len(opposite)==4
            assert np.allclose([p.force for p in selected],-np.array([p.force for p in opposite]))
            forces[side] = np.sum([p.force for p in selected],axis=0).tolist()
        assert forces["left_pad"][0] >1 and forces["right_pad"][0] < -1
        projected = check_projection(w,samples)
        QTest.qWait(70)
        assert w.grab().save(str(ROOT/"evidence/replay-force-grip.png"))
        path,video = export(w,temp)
        experiment = check_report(w,temp)
        if publish:
            shutil.copyfile(path,FORCE_MOVIE)
        assert FORCE_MOVIE.is_file()
        w.forces.film.click()
        viewer = w.forces.viewer
        await_condition(lambda: viewer.index>=0,"影片首帧解码",30)
        assert int(viewer.count)==video["frames"]
        viewer.play.click()
        await_condition(lambda: viewer.index>=2,"影片播放",20)
        viewer.close()
        assert viewer.proc is None
        w.load(FORCE_LOG.with_name("transfer.jsonl"))
        await_condition(lambda: w.replay is not None and w.loader is None,"旧记录载入",35)
        w.seek_time(4.097)
        previous = force_sample(w.replay.state(),"cube")
        assert previous.unknown and not previous.points and "缺少力或位置" in w.forces.detail.toPlainText()
        no_data = force_sample({},"cube")
        no_contact = force_sample(dict(contacts=[]),"cube")
        assert no_data.status()=="缺少接触记录" and no_contact.status()=="所选几何无接触"
        return dict(bench=support,R2=dict(playback_s=4.097,pose_and_force_s=measured["time"],
                    per_finger_world_resultant_N=forces,normalized_pixel_checks=projected,scale_mm_per_N=68),
                    exported_clip=video, experiment_clip=experiment, legacy_unknown_points=previous.unknown,
                    annotated_movie_opened_and_played=True,qt_platform=W.QApplication.platformName(),
                    qt_scale=os.environ.get("QT_SCALE_FACTOR","system"))
    finally:
        w.close()
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--publish", action="store_true", help="更新内置的已解码核对样片")
    args=parser.parse_args()
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as folder:
        report=run(Path(folder),args.publish)
    (ROOT/"evidence/replay-force-vectors.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(report,ensure_ascii=True))
