"""用真实 Qt 鼠标、V1 动力学和当前视口核对操控画面。"""
import argparse
from hashlib import sha256
import json
from math import degrees, dist
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.ui import MainWindow


def bgr(image):
    img = image.convertToFormat(G.QImage.Format.Format_BGR888)
    rows = np.frombuffer(img.constBits(),np.uint8).reshape(img.height(),img.bytesPerLine())
    return rows[:,:img.width()*3].reshape(img.height(),img.width(),3).copy()


def exercise(folder, screenshot, movie):
    project = Project.open(ROOT/"examples/V1_B125").save_as(folder/"个人 B125")
    host = MainWindow(project)
    host.show()
    pad = host.show_tool("gamepad")
    pad.resize(640,615)
    QTest.qWait(100)
    host.physics_timer.stop()
    host.display_timer.stop()
    sim = host.session
    video = None
    try:
        QTest.mouseClick(pad.view_button,C.Qt.LeftButton)
        assert pad.scene_view.isVisible() and not pad.details_scroll.isVisible()
        assert not sim.clock and pad.jog.phase=="off"
        # 主窗口窄屏切到日志的情形也需要正常的操控画面。
        host.viewport.hide()
        frames = 71
        start = sim.pose()["pos"]
        with patch.object(sim.engine,"render",wraps=sim.engine.render) as renderer:
            host._display()
            view = pad.scene_view
            initial = bgr(view.frame.image)
            assert view.frame.image.cacheKey()==host.viewport.image.cacheKey()
            pad.arm()
            pad.frequency.stop()
            assert pad.jog.phase=="ready"
            stick=pad.keyboard
            center,radius=stick.geometry_for(0)
            center=center.toPoint()
            right=center+C.QPoint(round(.76*radius),round(.45*radius))
            left=center+C.QPoint(round(-.52*radius),round(-.66*radius))
            for i in range(frames):
                if i==40:
                    old_center=list(host.viewport.center)
                    old_distance=host.viewport.distance
                    view.follow.setChecked(True)
                    view.zoom(.7)
                if 40<=i<=46:
                    phase=host.viewport.tools.phase
                    phase.setCurrentTime(round(phase.duration()*(i-40)/6))
                if i in (6,43):
                    QTest.mousePress(stick,C.Qt.LeftButton,pos=center)
                    QTest.mouseMove(stick,pos=right if i==6 else left)
                if i in (36,64):
                    QTest.mouseRelease(stick,C.Qt.LeftButton,pos=right if i==36 else left)
                sim.advance(25)
                pad.poll()
                pad.local_feedback()
                host._display()
                assert view.frame.image.cacheKey()==host.viewport.image.cacheKey()
                if i>=40:
                    assert np.allclose(host.viewport.center,sim.pose()["pos"],rtol=0,atol=1e-12)
                if i==46:
                    assert abs(host.viewport.distance-old_distance*.7)<1e-10
                assert f"{sim.clock:.3f} s" in view.readout.text()
                if i==32:
                    tip=sim.pose()["pos"]
                    movement=1000*dist(start,tip)
                    joints={n:degrees(j["value"]) for n,j in sim.joints().items()}
                    assert movement>10 and joints["J1"]>6 and joints["J2"]< -4
                    difference=float(np.abs(initial.astype(float)-bgr(view.frame.image)).mean())
                    assert difference>.1
                    if screenshot:
                        assert pad.grab().save(str(screenshot))
                if movie:
                    pixels=bgr(pad.grab().toImage())
                    height,width=pixels.shape[:2]
                    size=(width-width%2,height-height%2)
                    if video is None:
                        video=cv2.VideoWriter(str(movie),cv2.VideoWriter_fourcc(*"mp4v"),20.,size)
                        assert video.isOpened()
                    video.write(pixels[:size[1],:size[0]])
            assert renderer.call_count==frames+1,renderer.call_count
        pad.release_control()
        sim.pause()
        if video:
            video.release()
            video=None
            capture=cv2.VideoCapture(str(movie))
            try:
                assert int(capture.get(cv2.CAP_PROP_FRAME_COUNT))==frames
                for index in (0,32,70):
                    capture.set(cv2.CAP_PROP_POS_FRAMES,index)
                    success,frame=capture.read()
                    assert success and frame.shape[:2]==(size[1],size[0])
            finally:
                capture.release()
        pose=sim.engine.data.qpos.copy()
        clock=sim.clock
        original_frame=view.frame.image.cacheKey()
        view.camera.menu().actions()[0].trigger()
        phase=host.viewport.tools.phase
        phase.setCurrentTime(phase.duration())
        host._display()
        assert view.frame.image.cacheKey()!=original_frame
        assert host.viewport.elevation==-90. and sim.clock==clock and np.array_equal(sim.engine.data.qpos,pose)
        pad.view_button.click()
        assert not view.follow.isChecked() and host.viewport.center==old_center
        pad.resize(438,445)
        W.QApplication.processEvents()
        assert pad.details_scroll.isVisible() and not view.isVisible()
        assert pad.height()<=470 and pad.width()<=455,(pad.size(),pad.minimumSizeHint())
        assert pad.rect().contains(pad.stop_button.mapTo(pad,pad.stop_button.rect().center()))
        return dict(platform=W.QApplication.platformName(),samples=frames,physics_steps_per_frame=25,
                    sim_step_s=sim.dt,one_render_each=True,hidden_main_view_works=True,
                    hud_matches_sim_clock=True,TCP_displacement_mm=movement,
                    observed_joint_degrees=joints,mean_pixel_difference=difference,
                    stationary_view_switch=True,followed_frames=frames-40,restored_view_center=True,
                    source="Qt 鼠标和 MuJoCo",physical_pad=False,
                    decoded_movie_frames=frames if movie else None,
                    movie_sha256=sha256(movie.read_bytes()).hexdigest() if movie else None)
    finally:
        if video:
            video.release()
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--screenshot",type=Path)
    parser.add_argument("--movie",type=Path)
    args=parser.parse_args()
    app=W.QApplication([])
    with TemporaryDirectory() as tmp:
        report=exercise(Path(tmp),args.screenshot,args.movie)
    out=json.dumps(report,ensure_ascii=False,indent=2)+"\n"
    if args.report:
        args.report.write_text(out,encoding="utf8")
    print(out,end="")
