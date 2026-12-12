"""Windows 私有桌面实测原生视口、RGB-D、只计算现场和多线程冻结查询的共同生命周期。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes as ct
from ctypes import wintypes as wt
from hashlib import sha256
import json
from math import radians
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier,Event,get_ident
from time import perf_counter
from unittest.mock import patch
from weakref import ref
import traceback


HERE=Path(__file__).resolve()
ROOT=HERE.parents[1]
sys.path[:0]=[str(ROOT),str(HERE.parent)]


def queries(space,index,count):
    q0=(radians(index),radians(80))
    q1=(radians(60-index),radians(80))
    if index%2:
        q0,q1=q1,q0
    result=space.line(q0,q1,count)
    hits=sum(p["blocked"] for p in result["samples"])
    assert 0<hits<count
    body=json.dumps(result,sort_keys=True,separators=(",",":")).encode()
    return sha256(body).hexdigest(),hits


def read_thread(space,index,ready,go,count):
    # 只跨线程分享冻结的场景；记录原生对象的弱引用，查询结束后检查其实际释放。
    cursor=space._cursor()
    data=ref(cursor.data)
    ready.wait(10)
    assert go.wait(10)
    digest,hits=queries(space,index,count)
    assert cursor is space._cursor()
    return dict(thread=get_ident(),data=data,data_id=id(cursor.data),model_id=id(cursor.model),
                digest=digest,hits=hits)


def start_queries(pool,space,count):
    ready=Barrier(4)
    go=Event()
    jobs=[pool.submit(read_thread,space,i,ready,go,count) for i in range(3)]
    ready.wait(10)
    return jobs,go


def pixels(host):
    image=host.viewport.image
    return sha256(image.constBits()).hexdigest()


def native_gl():
    lib=ct.WinDLL("opengl32")
    lib.wglGetCurrentContext.restype=wt.HANDLE
    assert lib.wglGetCurrentContext(),"渲染后未取得当前 WGL 上下文"
    lib.glGetString.argtypes=[wt.UINT]
    lib.glGetString.restype=ct.c_char_p
    return {name:lib.glGetString(token).decode("ascii","replace")
            for name,token in (("vendor",0x1F00),("renderer",0x1F01),("version",0x1F02))}


def notebook_batch(host,project,await_condition):
    from PySide6 import QtCore as C
    import numpy as np
    from studio import headless as api
    # 活动会话的构造、物理计算和关闭全部在这个工作线程。显示用的会话仍由主线程持有。
    running=Event()
    def compute():
        with api.open_project(project.root) as local:
            local.set_target("J1",radians(18))
            start=perf_counter()
            running.set()
            api.advance_batch(local,12000)
            end=perf_counter()
            assert not local.engine.render_enabled and local.engine._renderer is None
            return start,end,get_ident(),api.snapshot(local)
    stamps=[]
    timer=C.QTimer(interval=15,timerType=C.Qt.PreciseTimer)
    timer.timeout.connect(lambda:stamps.append(perf_counter()))
    timer.start()
    initial=host.session.capture("overhead")["bgr"]
    initial_clock=host.session.clock
    initial_view=pixels(host)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            job=pool.submit(compute)
            await_condition(running.is_set,"后台未开始推进物理步")
            host.viewport.azimuth+=18
            host.viewport.dirty=True
            await_condition(lambda:pixels(host)!=initial_view,"后台步进时无法转动前台视口")
            changed_at=perf_counter()
            during=host.session.capture("overhead")["bgr"]
            await_condition(job.done,"后台动力学未完成",30)
            start,end,owner,pose=job.result()
    finally:
        timer.stop()
    measured=[s for s in stamps if start<=s<=end]
    assert start<=changed_at<=end and len(measured)>=5 and owner!=get_ident()
    assert np.array_equal(initial,during) and initial_clock==host.session.clock
    return dict(steps=12000,sim_s=pose["time_s"],wall_s=round(end-start,3),
                gui_timer_callbacks=len(measured),largest_interval_ms=round(1000*max(b-a for a,b in zip(measured,measured[1:])),2),
                navigated_while_computing=True,unchanged_named_camera=True)


def exercise(folder,baseline):
    import mujoco as mj
    import numpy as np
    from PySide6 import QtWidgets as W
    from studio.ui import MainWindow
    from studio import headless as api
    from studio.example_workspace import copy_template
    from cspace_headless import fixture
    from teach_frame_edit import await_condition

    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    assert app.platformName()=="windows"
    env_before={k:os.environ.get(k) for k in ("MUJOCO_GL","ARMSTUDIO_NO_RENDER","QT_QPA_PLATFORM")}
    project=copy_template(ROOT/"examples/V2_J1_J2",folder/"桌面和批量同工程",prepare=fixture)
    result=[]
    for close_first in ("batch","desktop"):
        initialized=[]
        real=mj.Renderer
        def observed(model,*args,**kw):
            renderer=real(model,*args,**kw)
            initialized.append((id(model),get_ident()))
            return renderer
        with patch.object(mj,"Renderer",new=observed):
            host=MainWindow(project)
            host.resize(1080,660)
            host.show()
            a=host.session
            b=None
            try:
                await_condition(lambda:not host.viewport.image.isNull() and a.engine._renderer is not None,
                                "真实桌面视口未能开始渲染")
                first_image=pixels(host)
                camera=a.capture("overhead",depth=True)
                gl=native_gl()
                assert camera["bgr"].std()>3 and np.isfinite(camera["depth"]).any()
                clock=a.clock
                allowed=id(a.engine.model)
                b=api.open_project(project.root)
                assert a.engine.model is not b.engine.model and id(b.engine.data)!=id(a.engine.data)
                initial=api.snapshot(b)
                b.set_target("J1",radians(12))
                api.advance_steps(b,100)
                assert api.snapshot(b)!=initial and clock==a.clock
                errors=[]
                with (patch.object(mj,"MjData",wraps=mj.MjData) as allocate,
                      patch.object(mj,"mj_copyData",wraps=mj.mj_copyData) as copy_data):
                    for action in (lambda:b.capture("overhead"),lambda:b.capture_set(["overhead"],True),
                                   lambda:b.start_recording("overhead"),lambda:b.engine.render(160,120,0.,-40.,1.,[0,0,0])):
                        try:
                            action()
                        except RuntimeError as exc:
                            assert "无渲染" in str(exc)
                            errors.append(str(exc))
                        else:
                            raise AssertionError("只计算会话提供了图像")
                extra=b.engine._camera_snapshot
                temp_bytes=dict(buffer=int(extra.nbuffer),arena=int(extra.narena)) if extra is not None else None
                del extra
                if not baseline:
                    assert not (temp_bytes or allocate.call_count or copy_data.call_count),"拒绝采集时分配或复制了 MjData"
                assert not b.engine._camera_renderers and b.engine._renderer is None
                assert not (project.root/"recordings").exists()
                space=api.freeze(a)
                second=api.freeze(b)
                assert space.start!=second.start
                # 两线程用不同方向扫过同一障碍，另一线程使用稍有偏移的区间。
                references=[queries(space,i,651) for i in range(3)]
                with ThreadPoolExecutor(max_workers=3) as pool:
                    drop,release=start_queries(pool,second,41)
                    release.set()
                    rows=[f.result(10) for f in drop]
                    assert all(r["data"]() is not None for r in rows)
                    temporary_model=ref(second._scene.model)
                    del second
                    await_condition(lambda:temporary_model() is None and all(r["data"]() is None for r in rows),
                                    "长期线程池仍持有已释放快照的私有数据",3)
                    jobs,go=start_queries(pool,space,651)
                    if close_first=="batch":
                        b.close()
                        before=a.capture_set(["overhead"],True)["frames"]["overhead"]
                        assert np.array_equal(before["bgr"],camera["bgr"])
                        assert np.array_equal(before["depth"],camera["depth"],equal_nan=True)
                        assert pixels(host)==first_image
                    else:
                        host.close()
                        assert not host.isVisible() and a.engine._renderer is None and not a.engine._camera_renderers
                    go.set()
                    if close_first=="batch":
                        a.set_target("J1",radians(62))
                        api.advance_steps(a,230)
                        host.viewport.dirty=True
                        await_condition(lambda:pixels(host)!=first_image,"桌面幸存后未绘制运动")
                        changed=a.capture("overhead",depth=True)
                        color=int(np.any(changed["bgr"]!=camera["bgr"],axis=2).sum())
                        depth=int(np.count_nonzero(abs(changed["depth"]-camera["depth"])>.0005))
                        assert color>200 and depth>100
                        survivor=dict(time_s=a.clock,bgr_changed_pixels=color,depth_changed_pixels=depth)
                    else:
                        held=b.clock
                        api.advance_steps(b,230)
                        assert abs(b.clock-held-230*b.dt)<1e-12
                        survivor=dict(time_s=b.clock,joints=api.snapshot(b)["joints_rad"])
                    await_condition(lambda:all(f.done() for f in jobs),"并行计算未结束")
                    readers=[f.result() for f in jobs]
                    assert [(r["digest"],r["hits"]) for r in readers]==references
                    assert len({r["data_id"] for r in readers})==len({r["thread"] for r in readers})==3
                    assert {r["model_id"] for r in readers}=={id(space._scene.model)}
                    assert all(r["data"]() is not None for r in readers)
                assert all(r["data"]() is None for r in readers)
                background=notebook_batch(host,project,await_condition) if close_first=="batch" else None
                host.close()
                b.close()
                assert queries(space,1,651)==references[1]
                assert initialized and all(m==allowed and t==get_ident() for m,t in initialized)
                result.append(dict(closed_first=close_first,gl=gl,renderer_count=len(initialized),
                                   image_size=[int(camera["bgr"].shape[1]),int(camera["bgr"].shape[0])],
                                   bgr_sha256=sha256(camera["bgr"].tobytes()).hexdigest(),survivor=survivor,
                                   blocked_calls=len(errors),extra_MjData_before_rejection=temp_bytes,
                                   rejected_native_allocations=allocate.call_count,rejected_native_copies=copy_data.call_count,
                                   background_dynamics=background,
                                   samples_per_reader=651,readers=3,contact_samples=[r["hits"] for r in readers],
                                   thread_data_released=True,cache_released_while_pool_alive=True))
            finally:
                if b is not None:
                    b.close()
                host.close()
                app.processEvents()
    assert env_before=={k:os.environ.get(k) for k in env_before}
    return dict(platform=app.platformName(),environment=env_before,process_local=True,orders=result)


def launch(folder,baseline):
    from portable_gui_launcher import PrivateDesktop
    env=dict(os.environ,QT_QPA_PLATFORM="windows",ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"))
    env.pop("MUJOCO_GL",None)
    env.pop("ARMSTUDIO_NO_RENDER",None)
    with PrivateDesktop() as desk:
        args=["-B","-X","utf8",HERE,"--worker",folder]
        if baseline:
            args.append("--baseline")
        desk.start(sys.executable,args,folder,env)
        assert desk.kernel.WaitForSingleObject(desk.proc,100000)==0,"原生混合渲染测试超时"
        code=wt.DWORD()
        desk.kernel.GetExitCodeProcess(desk.proc,ct.byref(code))
        desk.kernel.CloseHandle(desk.proc)
        desk.proc=None
        text=(folder/"report.json").read_text("utf8")
        assert code.value==0,text
        return json.loads(text)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    parser.add_argument("--baseline",action="store_true",help="复核修复前拒绝组采集时的原生缓存分配")
    parser.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.worker:
        destination=args.worker/"report.json"
        try:
            destination.write_text(json.dumps(exercise(args.worker,args.baseline),ensure_ascii=False),"utf8")
        except BaseException:
            destination.write_text(traceback.format_exc(),"utf8")
            raise
    else:
        with TemporaryDirectory(prefix="混合 GL 会话 ") as tmp:
            data=launch(Path(tmp),args.baseline)
        body=json.dumps(data,ensure_ascii=False,indent=2)
        if args.report:
            args.report.write_text(body+"\n","utf8")
        print(body)
