"""Windows 单进程、离屏 Qt、临时 V2。可将同一脚本指向不同版本目录。"""
import time
START = time.perf_counter()
import ctypes as ct
import gc
import json
import multiprocessing as mp
import os
from pathlib import Path
import statistics
import sys
import tempfile
import threading
from types import SimpleNamespace


def rss():
    class Counters(ct.Structure):
        _fields_ = [("cb", ct.c_uint32), ("faults", ct.c_uint32), ("peak", ct.c_size_t),
                    ("working", ct.c_size_t), ("other", ct.c_size_t * 6)]
    info = Counters()
    if not ct.windll.psapi.GetProcessMemoryInfo(ct.c_void_p(-1), ct.byref(info), ct.sizeof(info)):
        raise ct.WinError()
    return round(info.working / 2**20, 2)


def main(root, tmp):
    sys.path.insert(0, str(root))
    os.environ.update(QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR="1", ARMSTUDIO_SETTINGS_DIR=str(tmp))
    from PySide6 import QtWidgets as W, QtCore as C
    from studio import __version__
    from studio.example_workspace import copy_template
    from studio.recent_projects import RecentProjects
    from studio.ui import MainWindow
    from studio.headless import open_project, advance_steps
    from studio.region_layout import PRESETS
    app = W.QApplication([])

    def pump(seconds=0.):
        deadline = time.perf_counter() + seconds
        while True:
            app.processEvents()
            C.QCoreApplication.sendPostedEvents(None, C.QEvent.Type.DeferredDelete)
            if time.perf_counter() >= deadline:
                return
            time.sleep(.003)

    def timed(fn, n=1):
        times = []
        for _ in range(n):
            begin = time.perf_counter()
            fn()
            times.append(round((time.perf_counter()-begin)*1000, 3))
        return statistics.median(times)

    a, b = [copy_template(root/"examples/V2_J1_J2", tmp/k) for k in ("a", "b")]
    w = MainWindow(a, recent=RecentProjects(tmp/"prefs.json"))
    w.resize(1300, 810)
    w.workspace.select("layout")
    w.show()
    pump()
    w._display()
    assert not w._render_failed
    r = dict(version=__version__, startup_ms=round((time.perf_counter()-START)*1000, 2),
             initial_MiB=rss(), dt=w.session.dt, steps=20000)
    pump(.25)
    r["single_view_MiB"] = rss()
    w.workspace.board.load(PRESETS["并排视图"])
    pump(.35)
    assert not w._render_failed and w.workspace.board.find("camera")
    r["two_views_MiB"] = rss()
    w.workspace.board.load(PRESETS["标准布局"])
    w.session.start()
    r["session_ms"] = timed(lambda:w.session.advance(r["steps"]), 3)
    w.session.pause()
    with open_project(a.root) as arm:
        r["headless_ms"] = timed(lambda:advance_steps(arm, r["steps"]), 3)
        grid = [[SimpleNamespace(x=i, y=j) for j in range(500)] for i in range(500)]
        r["grid_250k_ms"] = timed(lambda:arm.draw_cspace("bench", grid, origin=(-50,0),step=.3), 3)
        assert arm.cspace_layers["bench"].xy.shape == (500,500,2)
    del grid
    path = a.root / "scripts/bench.py"
    path.write_text("print(arm.state()['time'])\n", encoding="utf8")

    def f5():
        w.run_script(path)
        until = time.perf_counter()+20
        while w.runner.active:
            pump(.004)
            assert time.perf_counter() < until
        assert "脚本完成" in w.runner.last_record.read_text(encoding="utf8")

    r["script_ms"] = timed(f5, 3)

    def tool():
        panel = w.show_tool("hardware_log", floating=True)
        pump()
        panel.close()
        pump()

    tool()
    gc.collect()
    r["before_tools_MiB"] = rss()
    r["tool_cycle_ms"] = timed(tool, 30)
    gc.collect()
    r["after_tools_MiB"] = rss()

    def switch():
        dest = a if w.project.root == b.root else b
        assert w.open_project(dest.root)
        pump()
        assert w.project.root == dest.root

    r["switch_ms"] = timed(switch, 20)
    gc.collect()
    r["after_switch_MiB"] = rss()
    w.session.start()
    r["soak_MiB"] = []
    for _ in range(8):
        w.session.advance(25000)
        pump(.03)
        r["soak_MiB"].append(rss())
    assert w.close()
    pump(.3)
    gc.collect()
    r.update(children=len(mp.active_children()), threads=[t.name for t in threading.enumerate()],
             total_s=round(time.perf_counter()-START, 3))
    return r


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        data = main(Path(sys.argv[1]).resolve(), Path(folder))
    print(json.dumps(data))
    Path(sys.argv[2]).write_text(json.dumps(data, indent=2), encoding="utf8")
