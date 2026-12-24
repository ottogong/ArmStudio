"""临时工作台的服务绑定、取消切换、回滚和多视图时钟回归。"""
import gc
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
import weakref

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6 import QtWidgets as W
from studio.project import Project
from studio.region_layout import PRESETS
from studio.ui import MainWindow


def check(root, app):
    a, b = [Project.open(ROOT/"examples"/p).save_as(root/p) for p in ("bench", "V2_J1_J2")]
    w = MainWindow(a)
    w.resize(1250, 760)
    w.physics_timer.stop()
    w.display_timer.stop()
    try:
        w.show()
        w.workspace.select("layout")
        w.workspace.board.load(PRESETS["并排视图"])
        app.processEvents()
        now = [0.]
        w.scheduler.now = lambda: now[0]
        w._transport("start")
        now[0] += .02
        w._tick()
        for _ in range(5):
            w.viewport.dirty = True
            w._display()
        assert not w._render_failed and abs(w.session.clock-.02) < 1e-10
        assert w.scheduler.session is w.project_service.session is w.session
        w._transport("pause")
        old = w.project_service
        with patch.object(w, "_close_tools", return_value=False):
            assert w.open_project(b.root) is False
        assert w.project_service is old and not old.closed and w._transport_paused
        w.select_node("scene", "cube")
        w.fields.widgets["mass"].setText("-3")
        try:
            w.apply_properties()
        except ValueError:
            pass
        else:
            raise AssertionError("negative mass")
        assert w.project_service is old and not old.closed
        w.fields.widgets["mass"].setText("0.123")
        w.apply_properties()
        assert old.closed and old.session.image_sink is None
        assert any(obj["name"] == "cube" and obj["mass"] == .123 for obj in Project.open(a.root).data["scene"])
        del old
        prior = []
        for project in (b, a)*5:
            prior.append(weakref.ref(w.session))
            w._transport("pause")
            assert w.open_project(project.root)
            assert w.scheduler.session is w.session and not w._transport_paused
            assert w.hardware.status()["state"] == "disconnected"
            w._transport("step")
            assert w.session.clock == w.session.dt
            app.processEvents()
        gc.collect()
        assert not any(ref() is not None for ref in prior), "旧现场仍被引用"
        print(f"PASS Qt {w.devicePixelRatioF():g}x, two views, cancelled switch, rollback, ten switches and release")
    finally:
        w.close()


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(Path(tmp)/"settings")
        app = W.QApplication([])
        check(Path(tmp), app)
