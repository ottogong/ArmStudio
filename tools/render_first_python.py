"""Record the actual packaged Qt programming workspace, keyboard input, F5 and F9."""
import argparse
from hashlib import sha256
import json
from math import degrees
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

import cv2
import numpy as np
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest

from studio.example_workspace import copy_template
from studio.ui import MainWindow


TITLE="在工作台写第一段Python"
FPS=15
WIDTH,CONTENT_HEIGHT,BAR=1280,720,58
ENTRY="scripts/我的第一段.py"
LINES=[
    "from math import radians, degrees",
    "",
    "arm.reset()",
    'arm.trajectory([(1.8, {"shoulder": radians(35)})])',
    "arm.wait(0.3)",
    'q = arm.joints()["shoulder"]["value"]',
    'print(f"Shoulder = {degrees(q):.1f} deg")',
]


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def render(package,out,ffmpeg):
    assert package==(Path(sys.executable).resolve().parent.parent)
    assert Path(sys.modules["studio.ui"].__file__).resolve()==package/"studio/ui.py"
    manifest=json.loads((package/"portable-manifest.json").read_bytes())
    out.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=out) as temporary:
        tmp=Path(temporary)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(tmp/"个人设置")
        def prepare(project):
            project.data["name"]="教学双轴臂 · 我的第一个程序"
            (project.root/ENTRY).write_bytes(b"")
            project.data["scripts"].insert(0,ENTRY)
        project=copy_template(package/"examples/bench",tmp/"教学臂实验",prepare=prepare)
        host=MainWindow(project)
        host.resize(WIDTH,CONTENT_HEIGHT)
        host.show()
        host.activateWindow()
        QTest.qWait(200)
        clip=tmp/"workspace.mp4"
        writer=cv2.VideoWriter(str(clip),cv2.VideoWriter_fourcc(*"mp4v"),FPS,(WIDTH,CONTENT_HEIGHT+BAR))
        assert writer.isOpened()
        font=G.QFont("Microsoft YaHei",16)
        number=0
        moments={}
        def frame(text):
            nonlocal number
            start=monotonic()
            W.QApplication.processEvents()
            canvas=G.QImage(WIDTH,CONTENT_HEIGHT+BAR,G.QImage.Format_BGR888)
            canvas.fill(G.QColor("#172932"))
            painter=G.QPainter(canvas)
            painter.setRenderHint(G.QPainter.SmoothPixmapTransform)
            painter.drawPixmap(C.QRect(0,0,WIDTH,CONTENT_HEIGHT),host.grab())
            painter.setFont(font)
            painter.setPen(G.QColor("#f1f7f6"))
            painter.drawText(C.QRect(18,CONTENT_HEIGHT,WIDTH-36,BAR),C.Qt.AlignCenter,text)
            painter.end()
            arr=np.frombuffer(canvas.constBits(),np.uint8).reshape(canvas.height(),canvas.bytesPerLine())[:,:WIDTH*3]
            writer.write(arr.reshape(canvas.height(),WIDTH,3))
            number+=1
            QTest.qWait(max(1,round(1000*(1/FPS-monotonic()+start))))
        def hold(seconds,text):
            for _ in range(round(seconds*FPS)):
                frame(text)
        def until(condition,text):
            deadline=monotonic()+18
            while not condition():
                if monotonic()>deadline:
                    raise TimeoutError(text+" / "+host.console.toPlainText()[-450:])
                frame(text)
        K=C.Qt.Key
        try:
            before=degrees(host.session.joints()["shoulder"]["value"])
            hold(1.2,"打开教学双轴臂的个人副本，点「编程」。")
            QTest.mouseClick(host.findChild(W.QToolButton,"layout_program"),C.Qt.LeftButton)
            assert host.workspace.mode=="program"
            editor=host.workbenches["editor"]
            assert host.workspace.embedded(editor) and editor.path==project.root/ENTRY
            editor.code.setFont(G.QFont("Consolas",12))
            editor.output.setFont(G.QFont("Consolas",11))
            editor.code.setFocus()
            moments["editor_open"]=number
            hold(.7,"左边写 Python，右边可以同时看三维机械臂。")
            for i,line in enumerate(LINES):
                if i:
                    QTest.keyClick(editor.code,K.Key_Return)
                for pos in range(0,len(line),4):
                    QTest.keyClicks(editor.code,line[pos:pos+4])
                    frame("写入一条 1.8 秒的肩轴轨迹，目标是 35°。" if i<5 else "读取实际关节角，再打印到控制台。")
            assert editor.code.toPlainText()=="\n".join(LINES),editor.code.toPlainText()
            QTest.keyClick(editor.code,K.Key_F9)
            assert editor.breakpoints()==[len(LINES)]
            moments["breakpoint_set"]=number
            hold(1.6,"光标放在 print 这一行，按 F9 添加断点。")
            moments["first_f5"]=number
            QTest.keyClick(editor.code,K.Key_F5)
            until(lambda:host.runner.debug_pause is not None,"按 F5 运行，观察肩轴朝 35° 转动。")
            pause=host.runner.debug_pause
            assert pause["line"]==len(LINES)
            stopped_at=host.session.clock
            at_pause=degrees(host.session.joints()["shoulder"]["value"])
            assert abs(at_pause-35)<2. and abs(before)<.01
            moments["paused"]=number
            hold(2.3,"程序停在断点。变量 q 是反馈角，单位为弧度。")
            assert host.session.clock==stopped_at
            QTest.keyClick(editor.code,K.Key_F5)
            until(lambda:not host.runner.active,"再按 F5 继续，将反馈角换成度并输出。")
            assert host.runner.last_result=="脚本完成"
            output=editor.output.toPlainText()
            feedback=f"Shoulder = {at_pause:.1f} deg"
            assert feedback in output and (project.root/ENTRY).read_text("utf8").strip()=="\n".join(LINES)
            moments["printed"]=number
            hold(2.5,f"控制台实际输出  {feedback}")
            after=degrees(host.session.joints()["shoulder"]["value"])
        finally:
            writer.release()
            if host.runner.active:
                host.runner.stop()
            host.close()
        codec="mp4v"
        if ffmpeg:
            converted=tmp/"h264.mp4"
            subprocess.run([ffmpeg,"-v","error","-i",str(clip),"-an","-c:v","libx264","-crf","16",
                            "-preset","fast","-pix_fmt","yuv420p","-movflags","+faststart",str(converted)],check=True)
            converted.replace(clip)
            codec="H.264"
        video=cv2.VideoCapture(str(clip))
        decoded=0
        snapshots={}
        try:
            while True:
                ok,pixels=video.read()
                if not ok:
                    break
                assert pixels.shape==(CONTENT_HEIGHT+BAR,WIDTH,3)
                for key,idx in moments.items():
                    if decoded==idx:
                        snapshots[key]=pixels
                decoded+=1
        finally:
            video.release()
        assert decoded==number and len(snapshots)==len(moments)
        # Restrict to the actual three-dimensional view; subtitles and editor output are outside this region.
        left=snapshots["first_f5"][165:540,800:1200]
        right=snapshots["paused"][165:540,800:1200]
        changed=int((cv2.absdiff(left,right).max(axis=2)>18).sum())
        assert changed>700,changed
        final=out/(TITLE+".mp4")
        clip.replace(final)
        result=dict(application_commit=manifest["application_git_commit"],launcher_sha256=digest(package/"ArmStudio.exe"),
                    qt_platform=W.QApplication.platformName(),source="actual Qt MainWindow.grab() + separate subtitle strip",
                    fps=FPS,decoded_frames=number,seconds=number/FPS,size=[WIDTH,CONTENT_HEIGHT+BAR],codec=codec,
                    moments_frames=moments,script=LINES,breakpoint_line=len(LINES),pause_sim_s=stopped_at,
                    initial_shoulder_deg=before,paused_shoulder_deg=at_pause,final_shoulder_deg=after,
                    stdout=feedback,runner_result="脚本完成",changed_3d_view_pixels=changed,mp4_sha256=digest(final))
        (out/(TITLE+".json")).write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
        return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out",type=Path)
    parser.add_argument("--ffmpeg",default=shutil.which("ffmpeg"))
    args=parser.parse_args()
    os.environ["QT_QPA_PLATFORM"]="offscreen"
    os.environ["QT_SCALE_FACTOR"]="1"
    app=W.QApplication([])
    for file in ("msyh.ttc","msyhbd.ttc","consola.ttf"):
        G.QFontDatabase.addApplicationFont(str(Path(os.environ["SystemRoot"])/"Fonts"/file))
    app.setFont(G.QFont("Microsoft YaHei",9))
    print(json.dumps(render(Path(sys.executable).resolve().parents[1],args.out.resolve(),args.ffmpeg),ensure_ascii=False,indent=2))
