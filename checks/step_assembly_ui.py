"""用桌面菜单选择真实 CAD 发生件，验证安装、恢复与两代后台取消。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import mujoco as mj
import numpy as np
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from cad_parts import verts
from desktop import await_condition
from studio.cad_parts import HISTORY
from studio.control import Session
from studio.project import Project
from studio.ui import MainWindow

SAMPLE = ROOT/"assets/import/paired_carriers.step"
V1 = ROOT.parent/"二轴机械臂_整机_微张夹爪_B125_下挂座53.5mm.step"


def ready(win,mode,seconds=45):
    await_condition(lambda: win.mode==mode or (win.proc is None and win.mode=="idle"),
                    f"等待 STEP {mode}",seconds)
    assert win.mode==mode,win.status.text()


def scan(win,source):
    with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(source),"")):
        win.open_btn.click()
    assert win.mode=="scan"
    await_condition(lambda: win.proc is None,"STEP 层级",45)
    assert win.nodes,win.status.text()


def select(win,keys):
    win.tree.clearSelection()
    for i,key in enumerate(keys):
        item=win.items[key]
        win.tree.scrollToItem(item)
        W.QApplication.processEvents()
        QTest.mouseClick(win.tree.viewport(),C.Qt.LeftButton,C.Qt.ControlModifier if i else C.Qt.NoModifier,
                         win.tree.visualItemRect(item).center())
    assert set(keys)==set(win.selected_ids()),(keys,win.selected_ids())


def assign(win,keys,body):
    select(win,keys)
    win.body.setCurrentText(body)
    win.map_button.click()
    assert all(win.mapping[k]==body for k in keys)


def filelist(project):
    return {x.relative_to(project.root).as_posix():hashlib.sha256(x.read_bytes()).hexdigest()
            for x in project.root.rglob("*") if x.is_file()}


def case(folder,source,v1):
    p=Project.open(ROOT/"examples/V1_B125").save_as(folder/"个人装配")
    host=MainWindow(p)
    host.show()
    host.physics_timer.stop()
    host.display_timer.stop()
    try:
        action=host.findChild(G.QAction,"action_step_parts")
        action.trigger()
        w=host.workbenches["step_parts"]
        w.resize(975,615)
        W.QApplication.processEvents()
        initial=filelist(p)
        # 真正中止读取；可再开另一文件。同一源 CAD 内容在全过程只读。
        digest=hashlib.sha256(source.read_bytes()).hexdigest()
        with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(source),"")):
            w.open_btn.click()
        proc=w.proc
        assert proc is not None
        w.abort.click()
        assert w.proc is None and not w.nodes and filelist(p)==initial
        scan(w,source)
        assert w.catalog["sha256"]==digest
        occurrences=sum(w.leaf(n) for n in w.nodes.values())
        if v1:
            assert occurrences==170
            a,b=["1/1/2","1/1/3"],["1/5/44","1/5/45"]
            w.filter.setText("LCF6-2020-200")
            assign(w,a,"mount")
            w.filter.setText("微张夹爪")
        else:
            assert occurrences==4 and not w.nodes["1/3"]["selectable"]
            a,b=["1/1/1","1/2/1"],["1/1/2","1/2/2"]
            w.filter.setText("Gauge")
            # 选中筛选后的祖先，只映射匹配的叶件。
            root=w.items["1"]
            w.tree.setCurrentItem(root)
            assert set(w.selected_ids())==set(a)
            w.body.setCurrentText("mount")
            w.map_button.click()
            w.filter.setText("Pin")
        assign(w,b,"tool_link")
        assert w.nodes[a[0]]["definition"]==w.nodes[a[1]]["definition"]
        w.filter.clear()
        w.mapped.setChecked(True)
        assert {key for key,n in w.nodes.items() if w.leaf(n) and not w.items[key].isHidden()}==set(a+b)
        w.axis.setCurrentIndex(w.axis.findData("y_up"))
        w.offset[2].setValue(62.5)
        w.build.click()
        assert w.mode=="mesh",w.status.text()
        worker_folder=w.folder
        w.abort.click()
        assert filelist(p)==initial and not worker_folder.exists() and len(w.mapping)==4
        if not v1:
            w.build.click()
            ready(w,"stage")
            compiling=w.folder
            w.abort.click()
            assert filelist(p)==initial and not compiling.exists()
        w.build.click()
        ready(w,"ready")
        await_condition(lambda: not w.view.image.isNull(),"独立预览图像")
        assert filelist(p)==initial
        w.only.setChecked(False)
        frame=w.view.image.copy()
        QTest.qWait(150)
        await_condition(lambda: w.view.image!=frame,"切换全装配画面")
        w.only.setChecked(True)
        QTest.qWait(150)
        ready(w,"ready")
        initial_view=w.view.image.copy()
        QTest.mousePress(w.view,C.Qt.LeftButton,pos=C.QPoint(60,50))
        QTest.mouseMove(w.view,C.QPoint(110,73))
        QTest.mouseRelease(w.view,C.Qt.LeftButton,pos=C.QPoint(110,73))
        await_condition(lambda: w.view.image!=initial_view,"拖转候选画面")
        w.fit_btn.click()
        QTest.qWait(150)
        tag="v1" if v1 else "sample"
        assert w.grab().save(str(ROOT/"evidence"/f"step-assembly-{tag}.png"))
        proposal=w.proposal
        before=host.session.engine.model
        mass=before.body_mass.copy()
        inertia=before.body_inertia.copy()
        rows=proposal["record"]["import"]["occurrences"]
        # 目标已在磁盘出现异内容时，整个导入不发布，并保留原冲突内容。
        rel=next(k for k in proposal["files"] if k.endswith(".stl"))
        occupied=p.root/rel
        occupied.parent.mkdir(parents=True,exist_ok=True)
        occupied.write_bytes(b"foreign immutable resource")
        w.apply.click()
        assert w.mode=="ready" and hashlib.sha256((p.root/"project.json").read_bytes()).hexdigest()==initial["project.json"]
        assert occupied.read_bytes()==b"foreign immutable resource"
        occupied.unlink()
        assert filelist(p)==initial
        if not v1:
            with patch.object(Project,"save",side_effect=OSError("模拟清单落盘失败")):
                w.apply.click()
            assert w.mode=="ready" and filelist(p)==initial and "落盘失败" in w.status.text()
        committed_folder = w.folder
        w.apply.click()
        assert w.mode=="idle" and host.project.data["robot"]==proposal["revision"],w.status.text()
        assert host.session.clock==0 and np.array_equal(mass,host.session.engine.model.body_mass)
        assert np.array_equal(inertia,host.session.engine.model.body_inertia)
        # 通过通常的项目入口重开；此时临时网格目录已删除。
        assert not committed_folder.exists()
        host.save_project()
        assert host.open_project(host.project.root/"project.json")
        model=host.session.engine.model
        out=[]
        r=np.array([[1,0,0],[0,0,-1],[0,1,0]])
        for row in rows:
            g=model.geom(row["geom"]).id
            assert int(model.geom_bodyid[g])==model.body(row["body"]).id
            assert model.geom_contype[g]==model.geom_conaffinity[g]==0
            if not v1:
                expected=w.nodes[row["id"]]["rgba"]
                assert expected and np.allclose(model.geom_rgba[g],expected,atol=1e-6)
            actual=verts(host.session.engine,row["geom"])*1000
            bounds=np.array(row["bounds_mm"])@r.T+[0,0,62.5]
            error=np.max(np.abs(np.stack([actual.min(0),actual.max(0)])-
                                np.stack([bounds.min(0),bounds.max(0)])))
            assert error<.002,(row["name"],error)
            out.append(dict(id=row["id"],name=row["name"],body=row["body"],triangles=row["triangles"],
                            world_center_mm=((actual.max(0)+actual.min(0))/2).tolist(),bounds_error_mm=float(error)))
        repeated=[item["world_center_mm"] for item in out if item["id"] in a]
        repeated_distance=float(np.linalg.norm(np.subtract(*repeated)))
        assert repeated_distance>1
        e=host.session.engine
        stationary=verts(e,rows[0]["geom"]).copy()
        moving=next(row["geom"] for row in rows if row["body"]=="tool_link")
        before_move=verts(e,moving).copy()
        e.data.qpos[e._joints["J2"].q]+=.27
        mj.mj_forward(model,e.data)
        assert np.allclose(stationary,verts(e,rows[0]["geom"]))
        movement=float(np.max(np.linalg.norm(verts(e,moving)-before_move,axis=1))*1000)
        assert movement>10
        staged=host.project.data[HISTORY][-1]
        assert staged["import"]["source_sha256"]==digest and len(staged["geoms"])==4
        assert staged["import"]["target_links"]==["mount","tool_link"] and "target_link" not in staged["import"]
        assert hashlib.sha256(source.read_bytes()).hexdigest()==digest
        if not v1:
            action.trigger()
            sw=host.workbenches["step_parts"]
            scan(sw,source)
            sw.filter.setText("Gauge")
            assign(sw,a,"mount")
            sw.build.click()
            ready(sw,"ready")
            host._change(lambda _:None)
            sw.apply.click()
            assert sw.mode=="ready" and "更换" in sw.status.text()
            directory=sw.folder
            QTest.keyClick(sw,C.Qt.Key_Escape)
            assert not directory.exists()
        return dict(source=source.name,sha256=digest,nodes=len(w.nodes),selectable_leaves=occurrences,
                    restored_parts=out,active_files_unchanged_until_apply=True,
                    inputs_preserved=True,collisions_inertia_preserved=True,
                    repeated_instance_spacing_mm=repeated_distance,J2_appearance_movement_mm=movement)
    finally:
        host.close()


if __name__=="__main__":
    args=argparse.ArgumentParser()
    args.add_argument("--v1-step",type=Path,default=None)
    options=args.parse_args()
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp:
        root=Path(tmp)
        report=dict(sample=case(root/"轻量样件",SAMPLE,False))
        v1=options.v1_step or V1
        if v1.is_file():
            report["v1"]=case(root/"生产装配",v1,True)
        report.update(qt_platform=app.platformName(),qt_scale=os.environ.get("QT_SCALE_FACTOR","system"))
    (ROOT/"evidence/step-assembly-ui.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(json.dumps(report,ensure_ascii=True))
