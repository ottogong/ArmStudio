"""Exercise the installed overlay's normal Qt entry, its native Python child and decoded MP4."""
import argparse
import csv
from hashlib import sha256
import json
from math import ceil
import os
from pathlib import Path
import runpy
import subprocess
import sys
from time import monotonic
from unittest.mock import patch

import cv2
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def wait(condition,msg,seconds=90):
    end=monotonic()+seconds
    while not condition():
        QTest.qWait(15)
        if monotonic()>end:
            raise TimeoutError(msg)


def choose(button,path):
    seen=[]
    def answer():
        dialog=W.QApplication.activeModalWidget()
        if not isinstance(dialog,W.QFileDialog):
            return
        seen.append(dialog.windowTitle())
        dialog.setDirectory(str(path.parent))
        edit=dialog.findChild(W.QLineEdit,"fileNameEdit")
        edit.setText(path.name)
        C.QTimer.singleShot(100,dialog.accept)
        C.QTimer.singleShot(3000,lambda: dialog.reject() if W.QApplication.activeModalWidget() is dialog else None)
    C.QTimer.singleShot(100,answer)
    QTest.mouseClick(button,C.Qt.LeftButton)
    assert len(seen)==1
    return seen[0]


def check(window,record,out):
    def button(label):
        return next(b for b in window.findChildren(W.QPushButton) if b.text()==label)
    before=digest(record)
    with record.open(encoding="utf-8-sig",newline="") as stream:
        rows=list(csv.DictReader(stream))
    ids={r["session"] for r in rows}
    assert len(ids)==1
    chosen=choose(button("选文件…"),record)
    wait(lambda:window.scan is None,"记录扫描")
    assert Path(window.source.text())==record and window.session.currentText() in ids,(window.source.text(),window.session.currentText(),window.status.text(),ids)
    movie=out/"个人双沙盒记录.mp4"
    assert not movie.exists(),"请使用新的输出目录"
    saved=choose(button("另存为…"),movie)
    assert Path(window.output.text())==movie
    def spin(box,value):
        box.lineEdit().selectAll()
        QTest.keyClicks(box.lineEdit(),str(value))
        QTest.keyClick(box,C.Qt.Key_Return)
        assert box.value()==value
    spin(window.speed,1.25)
    spin(window.fps,15)
    duration=(int(rows[-1]["source_ns"])-int(rows[0]["source_ns"]))/1e9
    estimate=window.estimate.text()
    assert f"{len(rows)} 个共同帧" in estimate and f"预计成片 {ceil(duration / 1.25 * 15)+1} 帧" in estimate
    QTest.mouseClick(window.start_button,C.Qt.LeftButton)
    assert window.process is not None
    child=window.process
    wait(lambda:child.processId()!=0,"导出进程")
    pid=child.processId()
    expected=Path(sys.executable).with_name("python.exe")
    assert Path(child.program())==expected
    args=child.arguments()
    assert str(expected.parents[1]/"实验/回放导出/render_paired_demo.py") in args
    assert args[args.index("--record")+1]==str(record)
    wait(lambda:window.process is None,"生成影片")
    assert "影片已保存" in window.status.text(),window.status.text()
    assert window.output.toolTip()==str(movie) and str(movie) in window.status.toolTip()
    assert movie.is_file() and window.progress.value()==100
    font=window.status.font()
    metrics=G.QFontMetrics(font)
    for char in "导出双沙盒影片源记录帧位置":
        assert metrics.inFontUcs4(ord(char)),(font.family(),char)
    picture=window.grab()
    assert picture.save(str(out/"导出窗口.png"))
    cap=cv2.VideoCapture(str(movie))
    n=0
    first=last=None
    try:
        fps=cap.get(cv2.CAP_PROP_FPS)
        while True:
            ok,frame=cap.read()
            if not ok:break
            if n==0:first=frame.copy()
            last=frame
            n+=1
    finally:
        cap.release()
    assert fps==15 and n==ceil(duration/1.25*fps)+1
    assert first is not None and first.shape==last.shape
    left=cv2.absdiff(first,last)[159:463,36:704].max(axis=2)
    right=cv2.absdiff(first,last)[159:463,728:1396].max(axis=2)
    changed=[int((x>12).sum()) for x in (left,right)]
    assert min(changed)>250
    original=digest(movie)
    QTest.mouseClick(window.start_button,C.Qt.LeftButton)
    assert window.process is None and "尚未使用" in window.status.text() and digest(movie)==original
    cancelled=out/"手动取消.mp4"
    choose(button("另存为…"),cancelled)
    spin(window.speed,.125)
    spin(window.fps,60)
    QTest.mouseClick(window.start_button,C.Qt.LeftButton)
    wait(lambda:window.process is not None and window.progress.maximum()>100 and window.progress.value()>0,
         "取消前需要看到真实编码进度")
    progress_at_cancel=window.progress.value()
    QTest.mouseClick(window.cancel_button,C.Qt.LeftButton)
    wait(lambda:window.process is None,"取消导出")
    assert "已取消" in window.status.text() and not cancelled.exists() and not list(out.glob(".paired-movie-*"))
    assert digest(record)==before and digest(movie)==original
    return dict(record=record.name,source_sha256=before,source_session=next(iter(ids)),source_frames=len(rows),
                source_span_s=duration,speed=1.25,fps=fps,estimate=estimate,decoded_frames=n,size=list(reversed(first.shape[:2])),
                screenshot_font=font.family(),device_pixel_ratio=window.devicePixelRatioF(),
                screenshot_size=[picture.width(),picture.height()],
                first_last_changed_view_pixels=changed,mp4_sha256=original,source_and_save_dialogs=[chosen,saved],
                renderer_process_pid=pid,render_launcher=expected.name,existing_output_unchanged=True,
                cancelled_after_progress=progress_at_cancel,cancelled_output_absent=True,temporary_outputs_cleaned=True)


def run(record,out):
    root=Path(sys.executable).resolve().parents[1]
    overlay=root/"实验/回放导出"
    tool=overlay/"paired_movie_picker.py"
    assert (root/"portable-manifest.json").is_file() and tool.is_file()
    # Resolve the actual PowerShell launcher's normal (no -InstallRoot) arguments without opening
    # a second unattended window. The selected picker entry point itself runs below.
    cmd=("function Start-Process {param($FilePath,$ArgumentList,$WorkingDirectory) "
         "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
         "[pscustomobject]@{exe=$FilePath;args=$ArgumentList;cwd=$WorkingDirectory}|ConvertTo-Json -Compress};"
         "& (Join-Path $env:MOVIE_CHECK_DIRECTORY 'launch_paired_movie.ps1')")
    env={**os.environ,"MOVIE_CHECK_DIRECTORY":str(overlay)}
    ps=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    probe=subprocess.run([str(ps),"-NoProfile","-NonInteractive","-ExecutionPolicy","Bypass","-Command",cmd],
                         env=env,cwd=out,check=True,capture_output=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
    launch=json.loads(probe.stdout)
    assert Path(launch["exe"])==root/"runtime/pythonw.exe" and Path(launch["cwd"])==overlay
    assert str(tool) in " ".join(launch["args"])
    result={}
    errors=[]
    class CaptureApp(W.QApplication):
        def __init__(self,argv):
            super().__init__(argv)
            C.QTimer.singleShot(0,self.exercise)
        def exercise(self):
            window=next(w for w in self.topLevelWidgets() if w.windowTitle()=="导出双沙盒影片")
            try:
                result["qt_platform"]=self.platformName()
                result.update(check(window,record,out))
            except Exception as exc:
                errors.append(exc)
            finally:
                window.close()
                if window.isVisible():
                    wait(lambda:not window.isVisible(),"导出窗口停止")
                self.quit()
    W.QApplication.setAttribute(C.Qt.AA_DontUseNativeDialogs,True)
    with patch.object(W,"QApplication",CaptureApp):
        try:
            runpy.run_path(str(tool),run_name="__main__")
        except SystemExit as exc:
            assert exc.code==0
    if errors:
        raise errors[0]
    ctx=json.loads((root/"portable-manifest.json").read_bytes())
    result.update(application_commit=ctx["application_git_commit"],
                  overlay="ArmStudio/实验/回放导出",entry="paired_movie_picker.py (__main__)",
                  launch_resolution="actual PS1 resolved this QA runtime/pythonw.exe; Start-Process captured",
                  files={p.name:digest(p) for p in overlay.iterdir() if p.is_file() and p.suffix in (".cmd",".py",".ps1")})
    (out/"窗口验收.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record",type=Path)
    parser.add_argument("out",type=Path)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
    print(json.dumps(run(args.record.resolve(),args.out.resolve()),ensure_ascii=False,indent=2))
