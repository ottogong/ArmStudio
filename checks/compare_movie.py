"""从对照 GUI 输出首触对齐的 MP4，再从原样本与独立模型复核解码帧。"""
import json
from dataclasses import replace
from math import degrees
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
os.environ.setdefault("QT_SCALE_FACTOR","1.5")
import cv2 as cv
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.experiment_movie import _film_font
from studio.motion_replay import MotionReplay
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_compare_export import CompareExportDialog


def check_text(image,rect,text,size,bold,ink,bg):
    x,y,w,h=rect
    ref=G.QImage(w,h,G.QImage.Format.Format_RGB888)
    ref.fill(G.QColor(bg))
    p=G.QPainter(ref)
    p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
    f=G.QFont(_film_font(W.QApplication.instance()))
    f.setPixelSize(size);f.setBold(bold)
    p.setFont(f);p.setPen(G.QColor(ink))
    p.drawText(C.QRect(0,0,w,h),C.Qt.AlignmentFlag.AlignLeft|C.Qt.AlignmentFlag.AlignVCenter,text)
    p.end()
    packed=np.frombuffer(ref.bits(),np.uint8).reshape(h,ref.bytesPerLine())[:,:w*3].reshape(h,w,3)
    contrast=np.linalg.norm(packed.astype(float)-np.array(G.QColor(bg).getRgb()[:3]),axis=2)>55
    assert contrast.sum()>50
    # Qt aligns glyphs to device pixels; layouts at absolute Y can differ by one raster row.
    mae=min(float(abs(image[y+dy:y+h+dy,x+dx:x+w+dx,::-1].astype(float)-packed).mean(axis=2)[contrast].mean())
            for dx in (-1,0,1) for dy in (-1,0,1))
    assert mae<22,(text,mae)
    return round(mae,3)


def verify(tmp):
    host=MainWindow(Project.create(tmp/"现场工程"))
    host.show()
    lab=host.show_tool("runs")
    lab.compare_button.click()
    panel=lab.comparison
    assert not panel.film.isEnabled()
    panel.demo.click()
    await_condition(lambda:panel.result is not None,"示例对照")
    start_result=panel.result
    assert start_result.alignment=="start" and start_result.anchors==(0.,0.)
    panel.alignment.setCurrentIndex(panel.alignment.findData("contact"))
    await_condition(lambda:panel.result is not None,"接触对齐")
    panel.contact.setCurrentText("cube ↔ paddle")
    await_condition(lambda:panel.result is not None,"指定接触对")
    compared=panel.result
    assert compared.signal=="joint:shoulder" and np.allclose(compared.anchors,(.38,.4))
    path=tmp/"首触对齐.mp4"
    captured,errors=[],[]
    def dialog_ready():
        d=W.QApplication.activeModalWidget()
        if not isinstance(d,CompareExportDialog):
            C.QTimer.singleShot(25,dialog_ready)
            return
        try:
            d.start_time.setValue(-.36)
            d.end_time.setValue(1.24)
            d.fps.setValue(25)
            d.speed.setCurrentIndex(d.speed.findData(.25))
            d.size.setCurrentIndex(1)
            with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(path),"MPEG-4 视频 (*.mp4)")):
                d.export.click()
            await_condition(lambda:d.proc is None,"对照 MP4 编码超时",110)
            assert d.published==path,d.message.text()
            captured.append(d.options())
            assert d.grab().save(str(ROOT/"evidence/compare-movie-window.png"))
        except BaseException as exc:
            errors.append(exc)
        finally:
            d.reject()
    C.QTimer.singleShot(20,dialog_ready)
    QTest.mouseClick(panel.film,C.Qt.MouseButton.LeftButton)
    await_condition(lambda:bool(captured or errors),"未从运行对照打开影片对话框",120)
    if errors: raise errors[0]
    settings=captured[0]
    pair=panel.paired
    records=[]
    for f in compared.paths:
        raw=[json.loads(s) for s in Path(f).read_text("utf8").splitlines()]
        rows={round(r["t"],10):r for r in raw if r.get("event")=="sample"}
        records.append(rows)
    cap=cv.VideoCapture(str(path))
    expected_count=settings.frames()
    assert round(cap.get(cv.CAP_PROP_FRAME_COUNT))==expected_count and cap.get(cv.CAP_PROP_FPS)==25
    checks=[]
    replays=[MotionReplay(p) for p in compared.paths]
    try:
        for frame_index in (0,36,96,160):
            assert cap.set(cv.CAP_PROP_POS_FRAMES,frame_index)
            ok,image=cap.read()
            assert ok and image.shape==(720,1280,3)
            relative=settings.start+frame_index*settings.speed/settings.fps
            original_times=[round(relative+anchor,10) for anchor in compared.anchors]
            values,maes,text_maes=[],[],[]
            for i,(replay,stamp,rows) in enumerate(zip(replays,original_times,records)):
                raw=rows[stamp]
                if frame_index==36:
                    assert any({c["a"],c["b"]}=={"cube","paddle"} for c in raw["contacts"])
                feedback=degrees(raw["joints"]["shoulder"]["value"])
                values.append(feedback)
                replay.seek(settings.segments[i],stamp,False)
                v=settings.views[i]
                rgb=replay.render(604,326,v.azimuth,v.elevation,v.distance,v.center,
                                  collision=False,axes=True,trail=False)
                x=24+628*i
                maes.append(float(cv.absdiff(image[149:475,x:x+604],rgb[:,:,::-1]).mean()))
                assert maes[-1]<5,maes
                text_maes.append(check_text(image,(x+14,481,580,48),f"仿真时间  {stamp:.3f} s     ·     采样姿态",
                                            19,False,"#cbdae2","#203440"))
                text_maes.append(check_text(image,(24,596+i*47,350,38),
                                     f"{'AB'[i]}    {feedback:.3f} °    ·    采样",
                                     21,True,("#70dfc6","#ffd28c")[i],"#10212c"))
            text_maes.append(check_text(image,(829,548,423,40),f"B − A    {values[1]-values[0]:+.3f} °",
                                        27,True,"#e3f0ff","#10212c"))
            checks.append(dict(index=frame_index,aligned_s=round(relative,3),source_s=original_times,
                               feedback_deg=values,delta_deg=values[1]-values[0],viewport_mae=maes,text_ink_mae=text_maes))
            if frame_index==36:
                okay,data=cv.imencode(".png",image)
                assert okay
                (ROOT/"evidence/compare-movie-contact.png").write_bytes(data.tobytes())
    finally:
        cap.release()
        for r in replays:r.close()
    (ROOT/"evidence/bench-gain-comparison.mp4").write_bytes(path.read_bytes())
    # Use a second alignment, separate camera positions, and cancel an active worker.
    pair.close()
    await_condition(lambda:panel.paired is None,"首触窗口关闭")
    panel.alignment.setCurrentIndex(panel.alignment.findData("start"))
    await_condition(lambda:panel.result is not None,"返回起点对齐")
    panel.pair_button.click()
    pair=panel.paired
    await_condition(lambda:pair.loader is None and len(pair.pair)==2,"段起点双回放",40)
    pair.link.setChecked(False)
    pair.views[1].azimuth+=30.
    dlg=CompareExportDialog(pair)
    dlg.show()
    dlg.speed.setCurrentIndex(dlg.speed.findData(2.))
    dlg.fps.setValue(10)
    dlg.start_time.setValue(.1)
    dlg.end_time.setValue(.5)
    alt=tmp/"段首.avi"
    dlg.begin(alt)
    await_condition(lambda:dlg.proc is None,"短片导出")
    assert dlg.published==alt
    config=dlg.options()
    assert config.views[0].azimuth!=config.views[1].azimuth and config.frames()==3
    try:
        replace(config,start=config.overlap[0]-1).frames()
        raise AssertionError("接受了共同区间以外的片段")
    except ValueError:
        pass
    invalid=tmp/"坐标不兼容.mp4"
    invalid.write_bytes(b"old movie")
    with patch.object(dlg,"options",return_value=replace(config,signal="object:other_reference:x")):
        dlg.begin(invalid)
        await_condition(lambda:dlg.proc is None,"无共同信号的任务未返回")
    assert dlg.published is None and "不兼容" in dlg.message.text() and invalid.read_bytes()==b"old movie"
    old=tmp/"原文件.mp4"
    old.write_bytes(b"keep original")
    dlg.start_time.setValue(0);dlg.end_time.setValue(1.8)
    dlg.fps.setValue(60);dlg.speed.setCurrentIndex(0)
    dlg.begin(old)
    await_condition(lambda:dlg.progress.value()>0 or dlg.proc is None,"等待编码开始")
    assert dlg.proc is not None
    dlg.dismiss.click()
    await_condition(lambda:dlg.proc is None,"取消影片")
    assert old.read_bytes()==b"keep original" and not list(tmp.glob(".armstudio-video-*"))
    dlg.close()
    host.close()
    return dict(source=[p.name for p in compared.paths],contact=["cube","paddle"],anchor_s=compared.anchors,
                export_s=[settings.start,settings.end],speed=settings.speed,fps=settings.fps,frames=expected_count,
                checks=checks,start_aligned_independent_camera_clip_frames=config.frames(),cancel_kept_destination=True,
                incompatible_signal_and_out_of_interval_rejected=True)


if __name__=="__main__":
    app=W.QApplication([]);app.setQuitOnLastWindowClosed(False)
    app.setFont(G.QFont(_film_font(app),9))
    with TemporaryDirectory() as temp:
        result=verify(Path(temp))
    (ROOT/"evidence/compare-movie.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(result,ensure_ascii=True))
