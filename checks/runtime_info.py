"""对照独立脚本解释器的版本、新旧记录和实际 Qt 对照窗。"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6 import QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.project import Project
from studio.runtime_info import COMPONENTS
from studio.ui import MainWindow


def wait(predicate):
    end=monotonic()+18
    while not predicate():
        if monotonic()>end:
            raise AssertionError("等待运行环境窗口超时")
        QTest.qWait(20)


def check(folder):
    project=Project.open(ROOT/"examples/bench").save_as(folder/"我的台架")
    script=project.root/"scripts/读解释器.py"
    script.write_text(
        'import sys,json,platform\nfrom importlib import metadata\nfrom pathlib import Path\n'
        'v={k:metadata.version(k) for k in ("mujoco","numpy","opencv-python-headless","PySide6_Essentials","cadquery-ocp-novtk")}\n'
        'v["python"]=sys.implementation.name+" "+platform.python_version()\n'
        'Path("worker.json").write_text(json.dumps(v),encoding="utf8")\n'
        'arm.wait(.02)\n',encoding="utf8")
    result=subprocess.run([sys.executable,"-X","utf8",str(ROOT/"main.py"),str(project.root),
                           "--script","scripts/读解释器.py","--record"],cwd=folder,capture_output=True,timeout=40)
    assert result.returncode==0,result.stderr
    log,=(project.root/"runs").glob("*.jsonl")
    rows=[json.loads(line) for line in log.read_text("utf8").splitlines()]
    observed=json.loads((project.root/"worker.json").read_bytes())
    archived=rows[0]["runtime"]
    assert all(archived[k]==value for k,value in observed.items())
    assert not any(str(folder) in str(v) for v in archived.values())
    app=W.QApplication.instance() or W.QApplication([])
    win=MainWindow(project)
    win.show()
    try:
        w=win.show_tool("runs")
        def table_for(path):
            w.load(path)
            wait(lambda:w.path==path and w.loader is None and w.runtime_action.isEnabled())
            w.runtime_action.trigger()
            dialog=next(d for d in w.findChildren(W.QDialog) if d.isVisible() and d.windowTitle()=="运行环境对照")
            table=dialog.findChild(W.QTableWidget)
            data={table.item(i,0).text():(table.item(i,1).text(),table.item(i,2).text(),table.item(i,2).font().bold())
                  for i in range(table.rowCount())}
            dialog.close()
            app.processEvents()
            return data
        table=table_for(log)
        assert all(table[k][0]==table[k][1] for k in COMPONENTS)
        rows[0]["runtime"]=dict(archived,numpy="测试旧版本")
        other=log.with_name("其他版本.jsonl")
        other.write_text("\n".join(json.dumps(r,ensure_ascii=False) for r in rows)+"\n",encoding="utf8")
        assert table_for(other)["NumPy"]==(observed["numpy"],"测试旧版本",True)
        rows[0].pop("runtime")
        old=log.with_name("旧记录.jsonl")
        old.write_text("\n".join(json.dumps(r,ensure_ascii=False) for r in rows)+"\n",encoding="utf8")
        assert all(r[1]=="未记录" for r in table_for(old).values())
        return dict(worker_confirmed=observed,recorded_platform=archived["platform"],differences_shown=True,
                    old_log_without_versions=True,record_relative_paths=True)
    finally:
        win.close()


if __name__=="__main__":
    arg=argparse.ArgumentParser()
    arg.add_argument("--report",type=Path)
    opts=arg.parse_args()
    with TemporaryDirectory() as tmp:
        data=check(Path(tmp))
    out=json.dumps(data,ensure_ascii=False,indent=2)+"\n"
    if opts.report:
        opts.report.write_text(out,encoding="utf8")
    print(out,end="")
