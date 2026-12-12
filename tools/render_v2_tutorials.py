"""录制实际 Qt 控件与 MuJoCo 仿真，只在 V2 工程的临时副本上操作。"""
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
from time import monotonic, sleep

import cv2
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.ui import MainWindow

WIDTH, HEIGHT, IMAGE_H, FPS = 1280, 720, 628, 15
LEFT=C.Qt.MouseButton.LeftButton


def events():
    W.QApplication.processEvents()


def wait_for(condition,message):
    end=monotonic()+18
    while not condition():
        events()
        sleep(.012)
        if monotonic()>end:
            raise TimeoutError(message)


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


class Film:
    def __init__(self,name,ffmpeg,folder):
        self.name=name
        self.path=folder/(name+".mp4")
        self.encoder=subprocess.Popen(
            [str(ffmpeg),"-v","error","-f","rawvideo","-pix_fmt","rgb24","-s",f"{WIDTH}x{HEIGHT}",
             "-r",str(FPS),"-i","pipe:0","-an","-c:v","libx264","-threads","3","-preset","veryfast",
             "-crf","17","-pix_fmt","yuv420p","-movflags","+faststart",str(self.path)],stdin=subprocess.PIPE)
        self.count=0
        self.chapters=[]
        self.parts=[]
        self.pointer=None
        self.annotation=None
        self.poster=0

    def layout(self,*widgets,split=0.70):
        regions=[(0,0,WIDTH,IMAGE_H)]
        if len(widgets)==2:
            edge=round(WIDTH*split)
            regions=[(0,0,edge-3,IMAGE_H),(edge+3,0,WIDTH-edge-3,IMAGE_H)]
        self.parts=list(zip(widgets,regions,strict=True))
        self.pointer=None

    def inset(self,base,tool,width):
        self.layout(base)
        height=round(width*tool.height()/tool.width())
        self.parts.append((tool,(WIDTH-width-14,55,width,height)))

    def caption(self,section,text):
        self.section,self.text=section,text
        self.chapters.append({"frame":self.count,"section":section,"caption":text})

    def point(self,w,pos=None,down=False):
        self.pointer=(w,w.mapToGlobal(pos if pos is not None else w.rect().center()),down)

    def click(self,w):
        assert w.isEnabled() and w.isVisible(),w.objectName()
        self.point(w,down=True)
        self.frames(.32)
        QTest.mouseClick(w,LEFT)
        events()
        self.point(w)

    def frame(self,count=1):
        events()
        out=G.QImage(WIDTH,HEIGHT,G.QImage.Format_RGB888)
        out.fill(G.QColor("#222c37"))
        p=G.QPainter(out)
        p.setRenderHint(G.QPainter.SmoothPixmapTransform)
        p.setRenderHint(G.QPainter.Antialiasing)
        for w,(x,y,width,height) in self.parts:
            shot=w.grab()
            scale=min(width/w.width(),height/w.height())
            rect=C.QRectF(x+(width-scale*w.width())/2,y+(height-scale*w.height())/2,
                          scale*w.width(),scale*w.height())
            p.drawPixmap(rect,shot,C.QRectF(shot.rect()))
            if self.annotation:
                p.save()
                p.translate(rect.topLeft())
                p.scale(scale,scale)
                p.setClipRect(w.rect())
                self.annotation(w,p)
                p.restore()
            if self.pointer:
                widget,here,pressed=self.pointer
                if (widget is w or w.isAncestorOf(widget)) and widget.window() is w.window():
                    at=w.mapFromGlobal(here)
                    if w.rect().contains(at):
                        p.save()
                        p.translate(rect.topLeft()+C.QPointF(at)*scale)
                        p.setBrush(G.QColor(64,144,255,70 if pressed else 24))
                        p.setPen(G.QPen(G.QColor("#1473de"),2))
                        p.drawEllipse(C.QPointF(),14 if pressed else 10,14 if pressed else 10)
                        p.setBrush(G.QColor("#17232e"))
                        p.setPen(G.QPen(G.QColor("white"),1.5))
                        p.drawPolygon(G.QPolygonF([C.QPointF(*xy) for xy in
                                      [(0,0),(2,24),(8,17),(14,26),(18,23),(12,14),(21,13)]]))
                        p.restore()
        p.fillRect(0,IMAGE_H,WIDTH,HEIGHT-IMAGE_H,G.QColor("#f7f8fa"))
        p.fillRect(0,IMAGE_H,6,HEIGHT-IMAGE_H,G.QColor("#0f62fe"))
        font=G.QFont("Microsoft YaHei UI")
        font.setPixelSize(17)
        font.setBold(True)
        p.setFont(font)
        p.setPen(G.QColor("#245582"))
        p.drawText(28,IMAGE_H+29,self.section)
        font.setPixelSize(26)
        font.setBold(False)
        p.setFont(font)
        p.setPen(G.QColor("#172838"))
        assert p.fontMetrics().horizontalAdvance(self.text)<WIDTH-48,self.text
        p.drawText(27,IMAGE_H+71,self.text)
        p.end()
        bits=out.constBits()
        for _ in range(count):
            self.encoder.stdin.write(bits)
        self.count+=count

    def frames(self,seconds):
        self.frame(max(1,round(seconds*FPS)))

    def finish(self):
        self.encoder.stdin.close()
        assert self.encoder.wait(timeout=60)==0
        cap=cv2.VideoCapture(str(self.path))
        count=0
        lo=255
        diffs=[]
        prev=None
        try:
            while True:
                ok,img=cap.read()
                if not ok:
                    break
                assert img.shape==(HEIGHT,WIDTH,3)
                small=cv2.resize(cv2.cvtColor(img[:IMAGE_H],cv2.COLOR_BGR2GRAY),(96,48))
                # Require structure and highlights in the underlying UI, excluding subtitles.
                lo=min(lo,int(small.max()))
                assert small.std()>12 and small.max()>115,("blank",count)
                if prev is not None:
                    diffs.append(float(cv2.absdiff(prev,small).mean()))
                prev=small
                if count==self.poster:
                    ok,data=cv2.imencode(".jpg",img,[cv2.IMWRITE_JPEG_QUALITY,93])
                    assert ok
                    self.path.with_suffix(".jpg").write_bytes(data)
                count+=1
            assert abs(cap.get(cv2.CAP_PROP_FPS)-FPS)<.01
        finally:
            cap.release()
        assert count==self.count and sum(n>.03 for n in diffs)>20
        data=self.path.read_bytes()
        assert 0<data.find(b"moov")<data.find(b"mdat") and b"avc1" in data
        return dict(name=self.name,fps=FPS,frames=count,seconds=count/FPS,decoded=count,
                    content_minimum_frame_peak=lo,changing_frame_pairs=sum(n>.03 for n in diffs),
                    size=[WIDTH,HEIGHT],codec="H.264 / yuv420p / faststart",audio=False,
                    chapters=self.chapters,poster_frame=self.poster,sha256=sha(self.path))

    def abort(self):
        if self.encoder.poll() is None:
            self.encoder.stdin.close()
            self.encoder.wait()


def set_camera(host):
    view=host.viewport
    view.azimuth,view.elevation=315.,-57.
    view.center=[.075,.10,.10]
    view.distance=.83
    view.dirty=True
    host._display()


def waypoint_film(host,film):
    t,v=host.tip_drag,host.viewport
    panel=host.workspace.view
    qpos=host.session.engine.data.qpos.copy()
    ctrl=host.session.engine.data.ctrl.copy()
    film.layout(panel)
    def show():
        events()
        host._display()
        assert not host._render_failed,host.console.toPlainText()
    def on_screen(point):
        a,b=v.tools.frame.project(point)
        pos=C.QPoint(round(a*v.width()),round(b*v.height()))
        assert v.rect().contains(pos)
        return pos
    def drag(angles,frames=24):
        start=on_screen(host.session.pose()["pos"])
        end=on_screen(t.arm.point(np.deg2rad(angles)))
        film.point(v,start)
        film.frames(.75)
        QTest.mousePress(v,LEFT,pos=start)
        assert t.dragging
        for fraction in np.linspace(0,1,frames):
            pos=start+(end-start)*(fraction*fraction*(3-2*fraction))
            QTest.mouseMove(v,pos)
            film.point(v,pos,True)
            show()
            film.frame()
        QTest.mouseRelease(v,LEFT,pos=end)
        show()
        film.point(v,end)
        assert t.preview.valid,t.preview.message
        return t.preview
    film.caption("V2   /   拖动末端","抓住末端的白色圆环，拖到第一个位置。")
    drag([59,85])
    film.caption("V2   /   第一个路点","绿色是预览姿态。点「存路点」，实体留在原位。")
    film.frames(1.55)
    film.click(t.save)
    show()
    assert len(t.strip.points)==1
    film.frames(1)
    film.caption("V2   /   世界坐标","在「拖动末端」右侧展开箭头，选择「末端精确定位」。")
    arrow=C.QPoint(t.button.width()-4,t.button.height()//2)
    film.point(t.button,arrow)
    film.frames(1.8)
    def select_precision():
        menu=t.precision_menu
        QTest.mouseClick(menu,LEFT,pos=menu.actionGeometry(t.precision_action).center())
    C.QTimer.singleShot(60,select_precision)
    QTest.mousePress(t.button,LEFT,pos=arrow)
    QTest.mouseRelease(t.button,LEFT,pos=arrow)
    wait_for(lambda:t.precision and t.precision.isVisible(),"毫米定位菜单")
    box=t.precision
    assert box and box.isVisible()
    film.inset(panel,box,468)
    film.caption("V2   /   输入第二点","输入世界 XYZ 毫米坐标，在最后一个输入框按 Enter 预览。")
    target=t.arm.point(np.deg2rad([65,100]))
    for edit,val in zip(box.fields,target):
        edit.setFocus()
        edit.selectAll()
        QTest.keyClicks(edit,f"{val*1000:.3f}")
        film.point(edit)
        film.frames(.5)
    QTest.keyClick(box.fields[-1],C.Qt.Key_Return)
    show()
    assert t.preview.valid,t.preview.message
    film.frames(.85)
    film.caption("V2   /   毫米微调","选 5 mm，点 U+。目标沿运动平面精确平移 5 mm。")
    box.step.setFocus()
    QTest.keyClick(box.step,C.Qt.Key_End)
    assert box.step.currentData()==5.
    before=t.preview.point.copy()
    film.click(box.buttons[1])
    show()
    delta=np.linalg.norm(t.preview.point-before)*1000
    assert abs(delta-5)<1e-9
    film.poster=film.count
    film.frames(1.9)
    QTest.keyClick(box,C.Qt.Key_Escape)
    film.layout(panel)
    film.caption("V2   /   第二个路点","点「存路点」。视口底部可以选择、替换或试走路点。")
    film.click(t.save)
    show()
    assert len(t.strip.points)==2
    film.point(t.strip.pick)
    film.frames(1.6)
    original=t.strip.table.plan().points[-1][1].copy()
    film.caption("V2   /   替换路点","第二点已选中。再拖一次圆环，点「替换所选」调整第二点。")
    assert t.strip.pick.currentIndex()==1,t.strip.pick.currentText()
    drag([64,108],16)
    film.click(t.strip.replace)
    show()
    rows=t.strip.table.plan().points
    assert len(rows)==2 and rows[-1][1]!=original
    film.frames(1.1)
    film.caption("V2   /   整段试走","点「整段试走」，工作台从当前姿态在仿真副本里执行这两个点。")
    film.point(t.strip.run)
    film.frames(1.4)
    film.click(t.strip.run)
    wait_for(lambda:t.trial.result is not None or t.trial.failed,"试走未返回")
    assert t.trial.result.ok,t.trial.summary.text()
    film.layout(panel)
    show()
    film.frames(1)
    film.caption("V2   /   检查反馈","沿时间轴查看蓝色副本的实际运动、峰值偏差和末帧误差。")
    trial=t.trial.result
    for i in np.linspace(0,t.trial.slider.maximum(),48):
        t.trial.slider.setValue(round(i))
        film.point(t.trial.slider,C.QPoint(round(7+(t.trial.slider.width()-14)*i/t.trial.slider.maximum()),
                                           t.trial.slider.height()//2))
        show()
        film.frame()
    film.frames(1)
    assert np.array_equal(host.session.engine.data.qpos,qpos) and np.array_equal(host.session.engine.data.ctrl,ctrl)
    assert t.strip.table.save_path(host.project.root/"motions"/"三维试走.waypoints.json")
    return dict(waypoints=rows,replaced_previous=original,nudge_mm=delta,trial_samples=len(trial.samples),
                elapsed_sim_s=trial.elapsed,trial_peak_tracking_mm=trial.peak_tip_error*1000,
                live_state_unchanged=True)


def gamepad_film(host,film):
    s=host.session
    panel=host.workspace.view
    film.layout(host)
    film.caption("V2   /   屏幕手柄","点工具栏上的「录制示教」，再点「手柄面板」。")
    teach=next(b for b in host.transport_buttons if b.defaultAction() is host.teach_action)
    film.point(teach)
    film.frames(1.5)
    film.click(teach)
    assert s.teach.active
    film.click(host.workspace.pad_button)
    pad=host.workbenches["gamepad"]
    wait_for(lambda:pad.gap.enough and pad.keyboard.isVisible(),"手柄停靠面板")
    if not pad.gap.enabled.isChecked():
        film.click(pad.gap.enabled)
    film.layout(panel,pad,split=.705)
    film.caption("V2   /   启用控制","输入选「屏幕摇杆 / 本地键盘」。先回中，再点「启用并运行」。")
    film.point(pad.start_button)
    film.frames(1.8)
    film.click(pad.start_button)
    pad.frequency.stop()
    pad.poll()
    assert pad.jog.phase=="ready",pad.jog.phase
    before=s.joints()["J1"]["value"]
    stick=pad.keyboard
    center,r=stick.geometry_for(0)
    center=center.toPoint()
    pad.scene_view.follow.setChecked(False)
    def update():
        host._display()
        pad.local_feedback()
        pad._sample_trace()
        assert not host._render_failed
    def step():
        goal=round(1/(FPS*s.dt))
        while goal:
            n=min(goal,max(1,round(.016/s.dt)))
            s.advance(n)
            pad.poll()
            goal-=n
        update()
    def motion(x,y,n,transition):
        nonlocal previous
        for i in range(n):
            f=min(1,(i+1)/transition)
            px=previous[0]+f*(x-previous[0])
            py=previous[1]+f*(y-previous[1])
            at=center+C.QPoint(round(r*px),round(-r*py))
            QTest.mouseMove(stick,pos=at)
            film.point(stick,at,True)
            step()
            film.frame()
        previous=(x,y)
        return at
    previous=(0,0)
    film.caption("V2   /   点动两个关节","按住左摇杆中心往右上拖。虚线围出可达范围，箭头显示预计方向。")
    film.point(stick,center)
    film.frames(1)
    QTest.mousePress(stick,LEFT,pos=center)
    motion(.76,.38,19,9)
    assert pad.jog.moving and host.tip_drag.jog is pad.jog
    film.poster=film.count
    film.frames(.75)
    film.caption("V2   /   改变方向","保持按下，改变方向。摇杆横轴驱动 J1，纵轴驱动 J2。")
    at=motion(.22,-.75,18,11)
    assert s.joints()["J1"]["value"]>before
    axes=dict(stick.state().axes)
    while_active=s.joints()
    film.frames(.55)
    film.caption("V2   /   放手回中","松开鼠标后摇杆回中，点动结束。右下角可以查看跟踪滞后。")
    QTest.mouseRelease(stick,LEFT,pos=at)
    film.point(stick,at)
    pad.poll()
    assert not stick.state().enable and not pad.jog.moving
    held=[j["target"] for j in s.joints().values()]
    for _ in range(8):
        step()
        film.frame()
    assert held==[j["target"] for j in s.joints().values()]
    plot=pad.gap
    trace=list(plot.points)
    lag=max(abs(row["J1"][0]-row["J1"][1]) for _,row in trace)
    assert len(trace)>16 and lag>.5,(len(trace),lag)
    film.caption("V2   /   目标与反馈",f"灰虚线是目标，蓝实线是反馈。这次点动中，J1 最大差值为 {lag:.1f}°。")
    film.layout(panel,plot,split=.52)
    film.frames(2.75)
    film.layout(panel,pad)
    film.caption("V2   /   保存示教","点「释放控制」，再点工具栏的「结束示教」。")
    film.click(pad.stop_button)
    film.layout(host)
    film.point(teach)
    film.frames(1.)
    film.click(teach)
    assert not s.teach.active
    source=s.teach.last_record
    commands=sum(json.loads(line).get("event")=="target" for line in source.read_bytes().splitlines())
    assert commands>10
    host._transport("pause")
    action=host.findChild(G.QAction,"action_export_teach")
    menu=next(w for w in action.associatedObjects() if isinstance(w,W.QMenu))
    menu.popup(host.menuBar().mapToGlobal(host.menuBar().actionGeometry(menu.menuAction()).bottomLeft()))
    events()
    film.caption("V2   /   从示教提取关键帧","在「工具」菜单里选择「示教转路点 / Python」。")
    film.inset(host,menu,320)
    film.point(menu,menu.actionGeometry(action).center())
    film.frames(1.2)
    keys=0
    failure=[]
    def accept_recording():
        nonlocal keys
        dialog=W.QApplication.activeModalWidget()
        try:
            assert dialog is not None and hasattr(dialog,"fit")
            dialog.resize(875,670)
            wait_for(lambda:dialog.fit.generate.isEnabled(),"本次示教的关键帧")
            fit=dialog.fit
            assert dialog.path==source
            keys=len(fit.preview.keys)
            film.caption("V2   /   原始与拟合曲线","打开刚结束的记录，查看原始目标与提取出的关键帧。")
            film.layout(dialog)
            film.point(fit.plot)
            film.frames(2.6)
            film.caption("V2   /   生成 Python",f"本段提取了 {keys} 个关键帧。点「生成并打开 Python（F5）」。")
            film.point(fit.generate)
            film.frames(1.65)
            film.click(fit.generate)
        except BaseException as exc:
            failure.append(exc)
            if dialog:
                dialog.reject()
    C.QTimer.singleShot(50,accept_recording)
    QTest.mouseClick(menu,LEFT,pos=menu.actionGeometry(action).center())
    if failure:
        raise failure[0]
    editor=host.workbenches["editor"]
    assert editor.path.is_file() and editor.path.is_relative_to(host.project.root)
    host.script_clock.setChecked(True)
    film.layout(editor)
    film.caption("V2   /   F5 复演","按 F5 运行刚生成的脚本，重新执行这次示教的关节目标。")
    film.frames(1.5)
    editor.activateWindow()
    editor.code.setFocus()
    QTest.keyClick(editor.code,C.Qt.Key_F5)
    assert host.runner.active,host.console.toPlainText()
    film.layout(panel,editor,split=.5)
    for _ in range(450):
        host.runner.poll()
        host.runner.advance_clock(18)
        if host.runner.active and _%2==0 and _<75:
            host._display()
            film.frame()
        if not host.runner.active:
            break
        events()
        sleep(.008)
    assert host.runner.last_result=="脚本完成",host.console.toPlainText()[-300:]
    film.caption("V2   /   复演完成","本次 F5 已完成。返回编辑器，可以调整路点时间和关节角度。")
    host._display()
    film.frames(1.75)
    return dict(source="Qt mouse / simulated sticks",axes_at_hold=axes,
                start_J1_deg=degrees(before),end_held_J1_deg=degrees(while_active["J1"]["value"]),
                trace_samples=len(trace),peak_J1_tracking_error_deg=lag,release_holds=True,
                teach_target_commands=commands,keyframes=keys,generated=editor.path.name,
                f5=host.runner.last_result,physical_devices=False)


def run(args):
    from tools.tutorial_cspace import record as cspace_film
    from tools.tutorial_compare import record as compare_film
    from tools.tutorial_tangent import record as tangent_film
    from tools.tutorial_recovery import record as recovery_film
    recordings={}
    args.out.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory() as temp:
        root=Path(temp)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(root/"settings")
        for name,record in (("v2-waypoints",waypoint_film),("v2-gamepad",gamepad_film),
                            ("v2-cspace",cspace_film),("v2-compare",compare_film),("v2-tangent",tangent_film),
                            ("v2-recovery",recovery_film)):
            if args.only and args.only!=name:
                continue
            if name=="v2-recovery" and not args.only and W.QApplication.platformName()!="windows":
                continue
            destinations=[args.out/(name+ext) for ext in (".mp4",".jpg",".json")]
            if name=="v2-cspace":
                destinations.append(args.out/"v2-cspace-path.csv")
            if not args.replace and any(p.exists() for p in destinations):
                raise FileExistsError(f"目标已存在，请使用其他目录或 --replace：{name}")
            project=Project.open(ROOT/"examples"/"V2_J1_J2").save_as(root/name)
            host=MainWindow(project)
            host.physics_timer.stop()
            host.display_timer.stop()
            host.resize(1280,800)
            host.show()
            host.workspace.select("observe")
            QTest.qWait(90)
            set_camera(host)
            film=Film(name,args.ffmpeg,root)
            try:
                facts=record(host,film)
                result=film.finish()
                result.update(project="V2_J1_J2",platform=W.QApplication.platformName(),
                              capture="Qt widget grabs, real simulation, manual cursor annotation; short holds and cuts",
                              operation=facts)
                film.path.with_suffix(".json").write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n","utf8")
                for destination in destinations:
                    shutil.copyfile(root/destination.name,destination)
                recordings[name]=(result["frames"],result["seconds"])
            finally:
                film.abort()
                if wp:=host.workbenches.get("waypoints"):
                    wp.dirty=False
                host.close()
                events()
    return recordings


def native(args):
    """在独立 Windows 桌面录制，可重现原生控件且不捕获个人桌面。"""
    import ctypes
    from ctypes.wintypes import DWORD
    sys.path.insert(0,str(ROOT/"checks"))
    from portable_gui_launcher import PrivateDesktop
    with TemporaryDirectory(prefix="ArmStudio 操作实录 ") as temp, PrivateDesktop() as desk:
        report=Path(temp)/"result.json"
        argv=["-B","-X","utf8",Path(__file__).resolve(),"--native-worker",report,
              "--ffmpeg",args.ffmpeg.resolve(),"--out",args.out.resolve()]
        if args.only:
            argv.extend(["--only",args.only])
        if args.replace:
            argv.append("--replace")
        desk.start(Path(sys.executable).with_name("pythonw.exe"),argv,temp,dict(os.environ))
        deadline=monotonic()+120*(1 if args.only else 5)
        while desk.kernel.WaitForSingleObject(desk.proc,100)!=0:
            if monotonic()>deadline:
                raise TimeoutError("原生窗口录制超时")
        code=DWORD()
        desk.kernel.GetExitCodeProcess(desk.proc,ctypes.byref(code))
        if not report.is_file():
            raise RuntimeError(f"原生录制进程提前结束 · {code.value}")
        result=json.loads(report.read_bytes())
        if code.value or "error" in result:
            raise RuntimeError(result.get("error",str(code.value)))
        return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=ROOT/"assets"/"tutorials")
    parser.add_argument("--ffmpeg",type=Path,required=True)
    parser.add_argument("--only",choices=["v2-waypoints","v2-gamepad","v2-cspace","v2-compare","v2-tangent","v2-recovery"])
    parser.add_argument("--private-windows",action="store_true",help="在 Windows 私有桌面用原生 Qt 录制")
    parser.add_argument("--native-worker",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--replace",action="store_true")
    args=parser.parse_args()
    if args.private_windows:
        print(json.dumps(native(args)))
        sys.exit(0)
    os.environ["QT_QPA_PLATFORM"]="windows" if args.native_worker else "offscreen"
    os.environ["QT_SCALE_FACTOR"]="1"
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    if os.name=="nt":
        for font in ("msyh.ttc","msyhbd.ttc","consola.ttf"):
            G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"])/"Fonts"/font))
        app.setFont(G.QFont("Microsoft YaHei UI",10))
    try:
        result=run(args)
    except BaseException:
        if args.native_worker:
            import traceback
            args.native_worker.write_text(json.dumps({"error":traceback.format_exc()}),"utf8")
        raise
    if args.native_worker:
        args.native_worker.write_text(json.dumps(result),"utf8")
    else:
        print(json.dumps(result,ensure_ascii=True))
