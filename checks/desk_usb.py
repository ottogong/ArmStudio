"""显式传入 --usb 后，使用唯一的 OsmoPocket3 验证临时工程。不会启动物理运动或修改标定。"""
from collections import Counter
from copy import deepcopy
import json
from math import radians
from pathlib import Path
import os
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6 import QtWidgets as W
from PySide6.QtTest import QTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.block_sync import undo_blocks
from studio.example_workspace import settings_directory
from studio.recent_projects import RecentProjects
from studio.region_layout import PRESETS
from studio.start_plane import desktop_project
from studio.ui import MainWindow


def test_camera(folder, images=None):
    profile = settings_directory() / "desk_cv"
    os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(folder)
    for name in ("usb_calibration_selection.json", "usb_hues.json"):
        if (profile/name).is_file():
            tmp = folder/"desk_cv"
            tmp.mkdir(exist_ok=True)
            (tmp/name).write_bytes((profile/name).read_bytes())
    project = desktop_project(folder)
    scene = deepcopy(project.data["scene"])
    disk = project.root / "project.json"
    original = disk.read_bytes()
    w = MainWindow(project, recent=RecentProjects(folder / "startup.json"))
    w.resize(1610, 990)
    w.workspace.select("layout")
    w.show()
    board = w.workspace.board
    board.load(PRESETS["视觉清洗与场景"])
    QTest.qWait(280)
    desk = w.workbenches["desk_cv"]
    cam = w.viewport.tools.snapshot()
    samples = []
    accept = desk.accept_frame

    def record(info):
        accept(info)
        if desk.last and info.get("stamp") == desk.last:
            samples.append({k:v for k,v in info.items() if k != "jpg"})

    desk.accept_frame = record
    try:
        assert desk.usb and desk.isVisible() and not desk.proc
        desk.start_btn.click()
        deadline = monotonic()+26
        while monotonic() < deadline and desk.proc:
            QTest.qWait(55)
            if samples and samples[-1]["stamp"] - samples[0]["stamp"] >= 9:
                break
        print(desk.state.text(), desk.rates.text(), flush=True)
        if images:
            images.mkdir(exist_ok=True, parents=True)
            w.grab().save(str(images/"desk-usb.png"))
            desk.pix.save(str(images/"desk-preview.png"))
        assert desk.proc and len(samples) > 1, desk.state.text()
        start = samples[0]["stamp"]
        duration = samples[-1]["stamp"]-start
        assert duration >= 5, duration
        recent = [t for t in samples if t["stamp"]-start >= 5]
        print("CV frames", len(samples), "seconds", round(duration, 2),
              "full window", len(recent), "poses", Counter(t["pose"] for t in recent),
              "measured", Counter(t["measured"] for t in recent),
              "clean", Counter(len(t["rows"]) for t in recent), flush=True)
        rows = desk.presented
        print("Colors", Counter(r["color"] for r in rows))
        print("XY / samples / last measured age",
              [(r["color"]+str(r["id"]),round(r["x_mm"],1),round(r["y_mm"],1),r["samples"],round(r["age_s"],2)) for r in rows])
        if images:
            (images/"measurements.json").write_text(json.dumps(samples, ensure_ascii=False), encoding="utf8")
        assert rows and desk.snapshot.isEnabled(), "没有可冻结的三色方块"
        assert scene == w.project.data["scene"]
        desk.snapshot.click()
        added = w.project.data["scene"][len(scene):]
        assert len(added) == len(rows), desk.feedback.text()
        assert w.viewport.tools.snapshot() == cam
        for obj, row in zip(added, rows):
            assert obj["pos"] == [row["x_mm"]/1000, row["y_mm"]/1000, .025]
            assert obj["euler"][2] == radians(row["theta_deg"])
            assert obj["name"] == row["color"] + str(row["id"])
        QTest.qWait(350)
        if images:
            w.grab().save(str(images/"desk-usb-freeze.png"))
        assert added == w.project.data["scene"][len(scene):]
        assert desk.presented_at > recent[-1]["stamp"] and desk.proc
        undo_blocks(w)
        assert w.viewport.tools.snapshot() == cam and w.project.data["scene"] == scene
        assert disk.read_bytes() == original
        print("Freeze / 3D pose / keep camera / continue / undo / disk unchanged OK", len(added))
        desk.start_btn.click()
        assert not desk.proc and not desk.presented and not desk.snapshot.isEnabled()
    finally:
        if desk.proc:
            desk.stop()
        assert w.close()
        QTest.qWait(90)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--usb", action="store_true", help="用实体 USB 摄像头完成一次 9 秒测试")
    parser.add_argument("--captures", type=Path, help="可选，将测试画面和测量数据另存到指定目录")
    opts = parser.parse_args()
    if not opts.usb:
        print("未选择 --usb，已跳过现场测试。")
        sys.exit(0)
    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as folder:
        test_camera(Path(folder), opts.captures)
