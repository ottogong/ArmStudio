"""Independent Pocket3 board points, simulated desk truth and the real Vision lab workflow."""
from copy import deepcopy
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtTest as T, QtWidgets as W

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
from studio.calibration import Board,detect_views,fit
from studio.control import Session
from studio.plane_registration import chess_rows,desk_rows,load_reference,load_registration,solve
from studio.project import Project
from studio.ui import MainWindow
from studio.vision import read_image,save_image

REAL=APP.parent/"Pocket3/images/calibration_1796465028312"


def wait_for(fn,secs=12):
    end=monotonic()+secs
    while monotonic()<end:
        W.QApplication.processEvents()
        if fn():
            return
        sleep(.01)
    raise AssertionError("等待视觉实验室超时")


def rejects(fn,text):
    try:
        fn()
    except ValueError as exc:
        assert text in str(exc),str(exc)
    else:
        raise AssertionError("未拒绝 "+text)


def fit_real(report,temp,dataset,write_example):
    picked="pose_08.png"
    source="Pocket 3 USB · pose_08.png"
    if dataset is not None:
        prior=json.loads((dataset/"intrinsics.json").read_text(encoding="utf8"))
        # The complete validation photo and three other held-out photos are absent from the lens fit.
        omitted=set(prior["holdout_rms_px_before_final_refit"])
        training=[n for n in prior["used_images"] if n not in omitted]
        board=Board("chessboard",*prior["pattern_inner_corners"],prior["square_mm"])
        assert picked in omitted and board.square_mm==25
        views=detect_views([dataset/name for name in training],board)
        lens=fit(views,["fit"]*len(views),board,prior["mode"])
        ref=dataset/picked
        raw=read_image(ref)
        mode=prior["mode"]
    else:
        saved=APP/"examples/vision_table/vision/planes/pocket3-board-337d453ae63b.json"
        raw,archived=load_reference(saved)
        lens=archived.lens
        assert lens and archived.identity["source"]==source
        ref=saved.parent/json.loads(saved.read_bytes())["reference"]
        training,omitted=[],set()
        board=Board("chessboard",9,6,25.)
        mode="随工程的 Pocket3 参考原帧；使用既有镜头参数，本次重新检测角点和拟合平面"
    rows=chess_rows(raw,board.cols,board.rows,board.square_mm)
    name="棋盘局部 · 本帧首内角为原点，列递增 +X、行递增 +Y"
    m=solve(raw,source,name,rows,.5,lens=lens)
    assert (m.metrics["fit"]["count"],m.metrics["check"]["count"])==(26,28)
    assert m.metrics["check"]["max_mm"]<.5
    lookup={tuple(r[3:]):r for r in rows}
    a,b=(lookup[(50,50)],lookup[(150,50)])
    assert a[0]==b[0]=="check"
    mm=m.xy_mm([a[1:3],b[1:3]])
    distance=float(np.linalg.norm(mm[0]-mm[1]))
    assert abs(distance-100)<.4
    xy=[[90.,59.],[127.,87.]]
    cycle=float(np.max(np.abs(m.xy_mm(m.pixels(xy))-xy)))
    assert cycle < 1e-4
    path=m.save(temp,raw)
    restored,m2=load_reference(path)
    assert np.array_equal(raw,restored) and m2.identity==m.identity
    assert load_registration(path,raw.copy(),source).metrics==m.metrics
    rejects(lambda:load_registration(path,np.roll(raw,1,axis=1),source),"不匹配")
    rejects(lambda:load_registration(path,raw[::2,::2],source),"不匹配")
    rejects(lambda:load_registration(path,raw,"another camera"),"不匹配")
    rejects(lambda:m.xy_mm([[0.,0.]]),"有效区域")
    rejects(lambda:m.pixels([[500.,-160.]]),"有效区域")
    rejects(lambda:solve(raw,source,name,rows,.5,-m.sign,lens),"取向相反")
    dup=deepcopy(rows)
    dup[-1]=["check",*rows[0][1:]]
    rejects(lambda:solve(raw,source,name,dup,.5),"不同")
    error=deepcopy(rows)
    next(r for r in error if r[0]=="check")[3]+=15
    rejects(lambda:solve(raw,source,name,error,1.,lens=lens),"超过")
    line=[["fit",20+i*30,30+i*10,i*25.,i*25.] for i in range(4)]+[["check",40,44,30,8]]
    rejects(lambda:solve(raw,source,name,line),"共线")
    wrong=dict(lens,image_size=[640,360])
    rejects(lambda:solve(raw,source,name,rows,1.,lens=wrong),"原始尺寸")
    if write_example and dataset is not None:
        example=m.save(APP/"examples/vision_table/vision/planes",raw,"pocket3-board")
        print("sample",example)
    report["pocket3"]=dict(source=picked,reference_file_sha256=sha256(ref.read_bytes()).hexdigest(),
        source_mode=mode, lens_refitted_this_run=dataset is not None, lens_train=training, omitted_from_lens=sorted(omitted), fit=m.metrics["fit"],
        holdout=m.metrics["check"], square_mm=board.square_mm, orientation=m.sign,
        independent_100_mm_distance=distance,roundtrip_max_mm=cycle,ref_is_board_xy=True)
    return raw,lens,rows,source


def simulated(report):
    with Session(Project.open(APP/"examples/vision_table")) as s:
        frame=s.capture("overhead")
    raw=frame["bgr"]
    rows=desk_rows(raw)
    assert len(rows)==4
    K=np.asarray(frame["K"])
    w2c=np.asarray(frame["T_camera_world"])
    xy=np.array([[-120,60],[-60,200],[0,125],[70,50],[126,240]],float)
    xyz=np.column_stack((xy/1000.,np.zeros(len(xy)),np.ones(len(xy))))
    camera=(xyz@w2c.T)[:,:3]
    homogeneous=camera@K.T
    uv=homogeneous[:,:2]/homogeneous[:,2,None]
    for p,q in zip(uv,xy):
        rows.append(["check",*p,*q])
    m=solve(raw,"simulation:overhead","仿真桌面世界 XY",rows,2.,-1)
    measured=m.xy_mm(uv)
    assert np.max(np.linalg.norm(measured-xy,axis=1))<2.
    report["simulated"]=dict(K=K.tolist(),source="MuJoCo overhead world Z=0",
        fit=m.metrics["fit"],held_out=m.metrics["check"],truth_mm=xy.tolist(),observed_mm=measured.tolist(),orientation=m.sign)


def gui(report,temp,raw,lens,source,dataset,screenshot):
    app=W.QApplication.instance() or W.QApplication([])
    project=Project.open(APP/"examples/bench").save_as(temp/"project")
    host=MainWindow(project)
    host.show()
    app.processEvents()
    host.physics_timer.stop()
    host.display_timer.stop()
    host.findChild(G.QAction,"action_vision").trigger()
    lab=host.workbenches["vision"]
    first=dataset/"pose_08.png" if dataset else temp/"pose_08.png"
    second=dataset/"pose_13.png" if dataset else temp/"shifted.png"
    if dataset is None:
        save_image(first,raw)
        save_image(second,np.roll(raw,13,axis=1))
    lab.open_source("image",str(first),"markers")
    wait_for(lambda:lab.index==0 and not lab.pending)
    lab.plane_btn.click()
    wait_for(lambda:lab.plane_window is not None)
    dlg=lab.plane_window
    assert np.array_equal(dlg.image,raw) and dlg.canvas.original.width()==1280
    assert dlg.source.text()=="image:pose_08.png"
    dlg.zoom.setCurrentIndex(dlg.zoom.findData(2))
    assert dlg.canvas.width()==2560
    dlg.zoom.setCurrentIndex(dlg.zoom.findData(0))
    app.processEvents()
    # Manual click on the original pixels, not the resized/annotated source preview.
    dlg.X.setValue(12.5)
    dlg.Y.setValue(-5)
    pix=dlg.canvas.pixmap()
    h,w=dlg.image.shape[:2]
    left=(dlg.canvas.width()-pix.width())/2
    top=(dlg.canvas.height()-pix.height())/2
    pt=C.QPoint(round(left+pix.width()*.53),round(top+pix.height()*.49))
    T.QTest.mouseClick(dlg.canvas,C.Qt.LeftButton,pos=pt)
    record=dlg.values()[0]
    assert record[0]=="fit" and record[3:]==[12.5,-5] and abs(record[1]-.53*w)<5
    dlg.table.selectRow(0)
    dlg.remove()
    dlg.set_lens(lens)
    dlg.source.setText(source)
    dlg.chess()
    assert len(dlg.values())==54
    dlg.tolerance.setValue(.5)
    dlg.solve_btn.click()
    assert dlg.mapping and "留出 28 点" in dlg.metrics.text(),dlg.note.text()
    assert not dlg.mapping.sign==-1
    dlg.X.setValue(75.)
    dlg.Y.setValue(50.)
    dlg.inverse_btn.click()
    u,v=dlg.cross
    assert "px" in dlg.note.text() and np.allclose(dlg.mapping.xy_mm([[u,v]])[0],[75,50],atol=1e-4)
    dlg.click_image((u+.5)/w,(v+.5)/h)
    assert "mm" in dlg.note.text()
    assert dlg.grab().save(str(screenshot))
    dlg.save_btn.click()
    saved=dlg.last_saved
    assert saved and saved.is_file()
    dlg.reject()
    wait_for(lambda:lab.plane_window is None)
    lab.open_source("image",str(second),"raw")
    wait_for(lambda:lab.index==0 and not lab.pending)
    lab.plane_btn.click()
    wait_for(lambda:lab.plane_window is not None)
    changed=lab.plane_window
    assert not changed.open_saved(saved,False) and changed.mapping is None and "不匹配" in changed.note.text()
    assert changed.open_saved(saved,True) and np.array_equal(changed.image,raw)
    assert changed.mapping.metrics["check"]["count"]==28
    changed.reject()
    wait_for(lambda:lab.plane_window is None)
    lab.replay_sample()
    wait_for(lambda:lab.index==0 and not lab.pending)
    lab.plane_btn.click()
    wait_for(lambda:lab.plane_window is not None)
    sim=lab.plane_window
    assert sim.lens["image_size"]==list(sim.image.shape[1::-1]) and sim.lens["dist_coeffs"]==[0.]*5
    sim.reject()
    lab.close()
    script=project.root/"scripts/measure_plane.py"
    script.write_text("from pathlib import Path\nfrom studio.plane_registration import load_reference\n"
        +f"_, plane = load_reference(Path(arm.project_dir()) / {saved.relative_to(project.root).as_posix()!r})\n"
        +"uv = plane.pixels([[75., 50.]])\nprint('plane-mm', plane.xy_mm(uv).round(3).tolist())\n",encoding="utf8")
    host.physics_timer.start()
    host.run_script(script)
    wait_for(lambda:not host.runner.active)
    log=host.runner.last_record.read_text(encoding="utf8")
    assert "plane-mm [[75.0, 50.0]]" in log and "脚本完成" in log
    host.close()
    report["qt"]=dict(manual_click=record,freeze_full_resolution=raw.shape[1::-1],switch_source_rejected=True,
        project_reference_reopens=True,desktop_used_annotated_processor_but_original_pixels=True,
        dataset_camera_K_transferred=True,project_script_roundtrip_mm=[75.,50.],
        source_switch_input="different original photo" if dataset else "synthetic shifted same-size copy")


def main():
    parser=argparse.ArgumentParser(description="复验 Pocket3 参考图、仿真平面和视觉实验室")
    inputs=parser.add_mutually_exclusive_group()
    inputs.add_argument("--dataset",type=Path,help="含原始 intrinsics.json、pose_01.png 至 pose_18.png 的目录")
    inputs.add_argument("--bundled-only",action="store_true",help="仅使用工程随附的冻结原图及既有镜头参数")
    parser.add_argument("--report",type=Path,default=APP/"evidence/plane-registration.json")
    parser.add_argument("--write-example",action="store_true")
    args=parser.parse_args()
    dataset=args.dataset
    if dataset is None and not args.bundled_only and (REAL/"intrinsics.json").is_file():
        dataset=REAL
    if args.write_example and dataset is None:
        parser.error("重建正式样例需提供原始相机标定目录")
    report={}
    args.report.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory() as temp:
        temp=Path(temp)
        raw,lens,rows,source=fit_real(report,temp/"archive",dataset,args.write_example)
        simulated(report)
        gui(report,temp,raw,lens,source,dataset,args.report.with_name(args.report.stem+"-window.png"))
    args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(report,ensure_ascii=False))


if __name__=="__main__":
    main()
