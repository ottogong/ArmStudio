"""离线预览与 F1。读取实验快照时不执行旧脚本。"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio import experiments as e
from studio.editor_api import context, candidates
from studio.experiment_help import API, snippet
from studio.experiment_movie import _film_font
from studio.experiment_preview import show_preview
from studio.example_workspace import copy_template
from studio.recent_projects import RecentProjects
from studio.ui import MainWindow
from studio.workbench_editor_api import ApiReference


def pump(app, condition):
    end=monotonic()+12
    while not condition():
        assert monotonic()<end, "等待预览超时"
        app.processEvents()
        sleep(.01)


def check(tmp):
    os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(tmp)
    app=W.QApplication([])
    app.setFont(G.QFont(_film_font(app),9))
    source=ROOT/"examples/V2_J1_J2"
    w=MainWindow(copy_template(source,tmp/"workspace"),recent=RecentProjects(tmp/"recent.json"))
    w.show()
    session=w.session
    before=session.engine.data.qpos.copy()
    editor=w.show_tool("editor",floating=True)
    help_dialog=ApiReference(editor)
    for kind, catalogue in API.items():
        for key in catalogue:
            ctx=context(kind+"."+key)
            assert key in [k for k,_,_ in candidates(ctx,session)]
            assert ctx.replacement(key,"")[0]==key+("()" if catalogue[key][0] else "")
            help_dialog.filter(kind+"."+key)
            assert help_dialog.list.count()>=1 and help_dialog.insert.isEnabled()
            compile(snippet(kind,key),"snippet","exec")
    assert context("# case.log") is None and context("'experiment.run") is None
    help_dialog.close()
    editor.close()
    for name in ("sorting","search","reach"):
        root=e.run(directory=tmp,script=ROOT/f"examples/experiments/{name}.py", count=2, seed=12345,
                   workers=1,project=source if name=="reach" else None)
        row=next(e.results(root))
        assert row["status"] in ("failure","success")
        dialog=show_preview(w,root,row)
        pump(app, lambda:not dialog.view.image.isNull())
        old=dialog.view.image.copy()
        if "--capture" in sys.argv:
            dest=Path(sys.argv[sys.argv.index("--capture")+1])
            dest.mkdir(parents=True,exist_ok=True)
            assert dialog.grab().save(str(dest/f"preview-{name}.png"))
        QTest.mousePress(dialog.view,C.Qt.LeftButton,pos=C.QPoint(120,120))
        QTest.mouseMove(dialog.view,C.QPoint(194,205))
        QTest.mouseRelease(dialog.view,C.Qt.LeftButton,pos=C.QPoint(194,205))
        pump(app,lambda:dialog.view.image!=old)
        assert w.session is session and session.clock==0 and (session.engine.data.qpos==before).all()
        dialog.close()
        app.processEvents()
    assert w.close()
    print("F1, completion, isolated 3D previews and cameras OK")


if __name__=="__main__":
    with TemporaryDirectory() as tmp:
        check(Path(tmp))
