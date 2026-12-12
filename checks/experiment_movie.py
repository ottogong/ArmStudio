"""从三维回放的导出窗口录制成片，逐层对照归档和解码像素。"""
import json
from math import ceil
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import cv2 as cv
import numpy as np
from PySide6 import QtCore as C, QtWidgets as W

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.experiment_movie import ExperimentComposer
from studio.project import Project
from studio.workbench_motion_export import MotionExportDialog
from studio.workbench_replay import MotionReplayWindow


def decode(cap, i):
    assert cap.set(cv.CAP_PROP_POS_FRAMES,i)
    ok, image = cap.read()
    assert ok
    return image


def diff(a, b):
    return float(cv.absdiff(a,b).mean())


def choose_signal(dialog, signal):
    for i in range(dialog.signal.count()):
        if tuple(dialog.signal.itemData(i)) == signal:
            dialog.signal.setCurrentIndex(i)
            return
    raise AssertionError(f"缺少曲线 {signal}")


def run(folder):
    source = ROOT/"assets/motion/r2-grip"
    evidence = ROOT/"evidence"
    window = MotionReplayWindow(Project.open(ROOT/"examples/bench").save_as(folder/"实验工程"))
    window.show()
    window.vision_example.click()
    await_condition(lambda:window.replay is not None and window.observations is not None,"找不到视觉夹运")
    window.shots.demo.click()
    assert window.shots.preview.isChecked()
    video = folder/"视觉夹运记录.mp4"
    result, errors = [], []

    def export():
        dialog = W.QApplication.activeModalWidget()
        try:
            assert isinstance(dialog,MotionExportDialog)
            assert dialog.options().experiment is None
            dialog.layout_mode.setCurrentIndex(1)
            assert dialog.observations.isChecked() and dialog.camera_track.isChecked()
            assert not any(dialog.signal.itemData(i)[0]=="force" for i in range(dialog.signal.count()))
            assert not any(dialog.signal.itemData(i)[1]=="jaw_follower" for i in range(dialog.signal.count()))
            choose_signal(dialog,("joint","jaw","slide"))
            dialog.fps.setValue(20)
            dialog.grab().save(str(evidence/"experiment-movie-window.png"))
            result.append(dialog.options())
            dialog.begin(video)
            await_condition(lambda:dialog.proc is None,"记录影片未完成",120)
            assert dialog.published==video,dialog.message.text()
        except BaseException as exc:
            errors.append(exc)
        finally:
            dialog.reject()

    C.QTimer.singleShot(60,export)
    window.findChild(W.QPushButton,"replayExport").click()
    if errors:
        raise errors[0]
    cfg = result[0]
    assert (cfg.width,cfg.height)==(1280,720)
    replay = window.replay
    track = cfg.track
    comp = ExperimentComposer(window.path,replay,cfg,lambda:False)
    cap = cv.VideoCapture(str(video))
    assert round(cap.get(cv.CAP_PROP_FRAME_COUNT))==cfg.frames() and cap.get(cv.CAP_PROP_FPS)==20
    samples = []
    frame_at = lambda t: min(cfg.frames()-1,ceil((t-cfg.start)*cfg.fps/cfg.speed-1e-9))
    def stamp(i):
        return min(cfg.end,cfg.start+i*cfg.speed/cfg.fps)

    def slice_image(name):
        original = cv.imdecode(np.fromfile(source/"vision-frames"/name,np.uint8),cv.IMREAD_COLOR)
        return cv.resize(original,(286,214),interpolation=cv.INTER_AREA)

    for i, name in [(frame_at(.2),"initial.png"),(frame_at(6.64)-1,"initial.png"),
                    (frame_at(6.64),"after-first.png"),(frame_at(9.74),"after-first.png"),
                    (frame_at(13.08),"after-second.png"),(cfg.frames()-1,"final.png")]:
        frame = decode(cap,i)
        assert frame.shape==(720,1280,3)
        # Straight from the original PNG, independently of the Qt compositor.
        observed = frame[155:369,825:1111]
        color_mae = diff(observed[3:-3,3:-3],slice_image(name)[3:-3,3:-3])
        t = stamp(i)
        cursor = replay.seek(1,t,cfg.interpolate)
        v = track.evaluate(replay,t,cfg.view)
        rgb = replay.render(*comp.viewport_size,v.azimuth,v.elevation,v.distance,v.center,
                            collision=v.collision,axes=v.axes,trail=v.trail)
        stage_mae = diff(frame[101:448,26:788],rgb[2:-2,2:-2,::-1].copy())
        cursor_x = round(85+676*(t-cfg.start)/(cfg.end-cfg.start))
        assert (frame[558:651,max(0,cursor_x-2):cursor_x+3].mean(axis=2)>185).sum()>75
        assert max(color_mae,stage_mae)<6,(name,color_mae,stage_mae)
        samples.append(dict(i=i,sim_s=t,source=name,color_mae=color_mae,stage_mae=stage_mae,
                            pose_interpolated=cursor["interpolated"]))
    before = decode(cap,frame_at(6.64)-1)
    after = decode(cap,frame_at(6.64))
    held = decode(cap,frame_at(3.30))
    waiting = decode(cap,0)
    assert diff(waiting[155:369,825:1111],held[155:369,825:1111])>15
    assert diff(held[155:369,825:1111],before[155:369,825:1111])<1.5
    event_change = diff(before[507:688,825:1237], after[507:688,825:1237])
    assert event_change>4
    # The second depth map has a different cube silhouette. Verify the actual colormap too.
    with np.load(source/"vision-frames/depth.npz",allow_pickle=False) as z:
        d = cv.resize(z["after-first"],(286,214),interpolation=cv.INTER_NEAREST)
        low, high = comp.depth_range
        ok = np.isfinite(d) & (d>0)
        u = np.zeros(d.shape,np.uint8)
        u[ok] = np.clip((d[ok]-low)*255/(high-low),0,255).astype(np.uint8)
        cmap = cv.applyColorMap(u,cv.COLORMAP_VIRIDIS)
        cmap[~ok] = (47,40,32)
        expected = cv.resize(cmap,(118,88),interpolation=cv.INTER_AREA)
    depth_mae = diff(after[154:242,1122:1240][3:-3,3:-3],expected[3:-3,3:-3])
    assert depth_mae<9,depth_mae
    shot = decode(cap,frame_at(6.64))
    (evidence/"r2-experiment-regrip.png").write_bytes(cv.imencode(".png",shot)[1].tobytes())
    cap.release()
    (evidence/"r2-experiment-film.mp4").write_bytes(video.read_bytes())
    # The non-vision force-aware log is adjacent to the sidecar, but refers to a different run.
    window.load(source/"contact-transfer.jsonl")
    await_condition(lambda:window.replay is not None and window.path.name=="contact-transfer.jsonl"
                    and window.loader is None,"含力样例未就绪")
    dlg = MotionExportDialog(window)
    dlg.layout_mode.setCurrentIndex(1)
    assert not dlg.observations.isEnabled() and not dlg.observations.isChecked()
    choose_signal(dlg,("force","cube","left_pad"))
    dlg.start_time.setValue(1.2)
    dlg.end_time.setValue(2.2)
    dlg.fps.setValue(10)
    dlg.speed.setCurrentIndex(dlg.speed.findData(2.))
    dlg.size.setCurrentIndex(0)
    force_video = folder/"夹指力.avi"
    dlg.begin(force_video)
    await_condition(lambda:dlg.proc is None,"接触片段未结束",45)
    assert dlg.published==force_video,dlg.message.text()
    cap = cv.VideoCapture(str(force_video))
    assert round(cap.get(cv.CAP_PROP_FRAME_COUNT))==6
    first, final = decode(cap,0),decode(cap,5)
    assert first.shape==(540,960,3) and diff(first[410:495],final[410:495])>.15
    cap.release()
    original = force_video.read_bytes()
    dlg.start_time.setValue(dlg.start_time.minimum())
    dlg.end_time.setValue(dlg.end_time.maximum())
    dlg.fps.setValue(60)
    dlg.begin(force_video)
    await_condition(lambda:dlg.progress.value()>0 or dlg.proc is None,"取消前无编码进展",30)
    assert dlg.proc is not None
    dlg.reject()
    await_condition(lambda:dlg.proc is None,"取消未结束")
    assert force_video.read_bytes()==original and not list(folder.glob(".armstudio-video-*"))
    dlg.close()
    window.close()
    comp.close()
    return dict(source="assets/motion/r2-grip/vision-transfer.jsonl", segment=1, video_bytes=video.stat().st_size,
                size=[1280,720],fps=20,frames=cfg.frames(),sim_seconds=[cfg.start,cfg.end],
                recorded_observations_s=list(comp.frame_times),encoded_frames=samples,
                event_text_change_mean_pixel_difference=event_change,
                archived_depth_mean_absolute_pixel_error=depth_mae,font=comp.family,force_clip_frames=6,
                disabled_absent_camera=True,unrecorded_force_not_offered=True,cancel_preserves_video=True)


if __name__=="__main__":
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory(prefix="armstudio-film-") as name:
        report = run(Path(name))
    text = json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/experiment-movie.json").write_text(text+"\n",encoding="utf8")
    print(text)
