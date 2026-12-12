"""从 Windows 构型窗口导出完整折线和动力学现场，经 PowerShell 启动无渲染复算。"""
import argparse
from base64 import b64encode
import csv
from hashlib import sha256
import json
from math import nextafter,inf,radians
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def check(folder,picture):
    import mujoco as mj
    from PySide6 import QtWidgets as W
    from studio.project import Project
    from studio.cspace_route import command
    from studio.scene import make_object
    from studio.ui import MainWindow
    os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"用户目录")
    app=W.QApplication.instance() or W.QApplication([])
    p=Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"O'Brien 与 台架 & 图")
    movable=make_object("可移立柱","block")
    movable.update(pos=[1.,.7,.11],size=[.03,.03,.22])
    p.data["scene"].append(movable)
    p.save()
    entry=p.root/"project.json"
    original={f.relative_to(p.root):sha256(f.read_bytes()).hexdigest() for f in p.root.rglob("*") if f.is_file()}
    host=MainWindow(p)
    host.resize(1220,740)
    host.show()
    host.workspace.select("observe")
    host.physics_timer.stop()
    window=None
    try:
        s=host.session
        s.set_target("J1",.68)
        for _ in range(40):
            s.step()
        free=next(i for i,t in enumerate(s.engine.model.jnt_type) if t==mj.mjtJoint.mjJNT_FREE)
        addr=s.engine.model.jnt_qposadr[free]
        s.engine.data.qpos[addr:addr+3]=[.145,-.005,.11]
        mj.mj_forward(s.engine.model,s.engine.data)
        dock=host.show_tool("cspace")
        space=dock.snapshot()
        knots=[space.start,(radians(48),radians(78)),(radians(65),radians(104))]
        dock.show_segments(space,knots,"三点构型折线")
        clock=s.clock
        before=(clock,s.engine.data.qpos.copy(),s.engine.data.ctrl.copy())
        assert dock.recipe_action.isEnabled() and dock.recipe_action in dock.exports.menu().actions()
        export=folder/"O'Brien & 复算.armroute"
        with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(export),"")):
            dock.recipe_action.trigger()
        import numpy as np
        assert (clock==s.clock and np.array_equal(before[1],s.engine.data.qpos)
                and np.array_equal(before[2],s.engine.data.ctrl))
        app.processEvents()
        field=dock.findChild(W.QPlainTextEdit,"configurationRecipeCommand")
        assert field and field.isVisible(),dock.message.text()
        window=field.window()
        ps=field.toPlainText()
        assert "''Brien" in ps and "--cspace --route" in ps
        if picture:
            assert window.grab().save(str(picture))
        route_bytes=export.read_bytes()
        here=folder/"从不同目录启动"
        here.mkdir()
        python=Path(sys.executable)
        if python.name.lower()=="pythonw.exe":
            python=python.with_name("python.exe")
        assert ps==command(python,ROOT/"main.py",entry,export)
        env=dict(os.environ,QT_QPA_PLATFORM="forbidden",DISPLAY="",PYTHONUTF8="1")
        def cli(*args,ok=True):
            sub=subprocess.run([str(python),"-B","-X","utf8",str(ROOT/"main.py"),str(entry),"--cspace",*map(str,args)],
                             capture_output=True,cwd=here,env=env,timeout=40)
            assert (sub.returncode==0)==ok,(sub.returncode,sub.stderr[-500:])
            return sub
        out=folder/"轨迹 & 坐标.json"
        table=folder/"轨迹.csv"
        if os.name=="nt":
            shell=shutil.which("powershell.exe")
            quoted=lambda path:"'"+str(path).replace("'","''")+"'"
            script=ps+" --grid 23 19 --output "+quoted(out)+" --csv "+quoted(table)+"\nexit $LASTEXITCODE"
            sub=subprocess.run([shell,"-NoProfile","-NonInteractive","-EncodedCommand",
                                b64encode(script.encode("utf-16le")).decode("ascii")],
                               cwd=here,env=env,capture_output=True,timeout=45)
            assert sub.returncode==0,(sub.returncode,sub.stderr[-800:])
        else:
            cli("--route",export,"--grid",23,19,"--output",out,"--csv",table)
        report=json.loads(out.read_bytes())
        assert report["snapshot_time_s"]==clock and report["knots"]==list(map(list,knots))
        assert report["line"]["samples"]==dock.line and len(dock.line)==161
        assert report["grid"]==space.grid(23,19)
        actual=sum(row["blocked"] for row in dock.line)
        with table.open(encoding="utf-8-sig",newline="") as stream:
            records=list(csv.DictReader(stream))
        assert [int(q["blocked"]) for q in records]==[int(q["blocked"]) for q in dock.line]
        assert records[80]["index"]=="80" and tuple(map(float,[records[80]["J1_rad"],records[80]["J2_rad"]]))==knots[1]
        resized=json.loads(cli("--route",export,"--samples",7).stdout)
        assert len(resized["line"]["samples"])==13 and tuple(resized["line"]["samples"][6]["q"])==knots[1]
        fresh=json.loads(cli("--grid",23,19).stdout)
        delta=sum(a!=b for ra,rb in zip(fresh["grid"]["values"],report["grid"]["values"]) for a,b in zip(ra,rb))
        assert delta>15 and fresh["snapshot_time_s"]!=clock,delta
        s.engine.data.qpos[addr]=nextafter(s.engine.data.qpos[addr],inf)
        try:
            dock.recipe_bytes()
        except ValueError as err:
            assert "已变化" in str(err)
        else:
            raise AssertionError("现场变化一个浮点间距后仍然允许把旧轨迹称为同一现场")
        assert original=={f.relative_to(p.root):sha256(f.read_bytes()).hexdigest() for f in p.root.rglob("*") if f.is_file()}
        assert export.read_bytes()==route_bytes
        bad=folder/"损坏.armroute"
        obj=json.loads(route_bytes)
        obj["route"]["knots_rad"][1][0]+=.001
        bad.write_text(json.dumps(obj),"utf8")
        missing=folder/"不应创建.json"
        assert "SHA-256" in cli("--route",bad,"--output",missing,ok=False).stderr.decode("utf8")
        obj["route"]["knots_rad"][1][0]=10**400
        bad.write_text(json.dumps(obj),"utf8")
        err=cli("--route",bad,"--output",missing,ok=False).stderr.decode("utf8")
        assert "弧度" in err and "Traceback" not in err
        cli("--route",export,"--samples",80000,"--output",missing,ok=False)
        cli("--route",export,"--start-deg","0","0","--output",missing,ok=False)
        p.data["base"]["pos"][0]+=.01
        p.save()
        assert "不一致" in cli("--route",export,"--output",missing,ok=False).stderr.decode("utf8")
        assert not missing.exists()
        return dict(platform=app.platformName(),real_powershell=os.name=="nt",samples=len(dock.line),knots_rad=knots,
            snapshot_time_s=clock,contacts_samples=actual,grid_cells=23*19,cells_differ_from_project_initial=delta,
            all_fields_equal_to_native_view=True,files_preserved=True,resampled_count=13,
            one_ulp_state_change_refused=True,damaged_and_incompatible_refused=True)
    finally:
        if window:
            window.close()
        host.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path)
    opts=parser.parse_args()
    with TemporaryDirectory(prefix="ArmStudio 复算 ") as tmp:
        data=check(Path(tmp),opts.image)
    out=json.dumps(data,ensure_ascii=False,indent=2)
    if opts.report:
        opts.report.write_text(out+"\n",encoding="utf8")
    print(out)
