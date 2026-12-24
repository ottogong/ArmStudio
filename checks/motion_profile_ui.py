"""V3.2.1 Qt 离屏，真实 HardwareService 和纯内存台架，不枚举串口。"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6 import QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest
from studio.hardware.mock import MockRobotDriver
from studio.hardware.service import HardwareService
from studio.motion_profile_ui import MotionProfileDialog


def check(app, root):
    bench = MockRobotDriver(duration=.06, settle_s=0.)
    service = HardwareService(bench)
    tool = MotionProfileDialog(service)
    try:
        tool.show()
        app.processEvents()
        assert tool.trace is not None and tool.trace.total_s == 6.5625
        tool.axis.setItemText(0, "Translated joint")
        tool.fields["long_ms"].setValue(3)
        assert tool.trace.total_s == 7.875
        assert service.motion_profile()["joints"]["J1"]["planning"]["long_ms"] == 3
        file = root/"settings.json"
        with patch.object(W.QFileDialog, "getSaveFileName", return_value=(str(file), "")):
            tool._save()
        assert file.exists()
        tool._reset()
        assert tool.trace.total_s == 6.5625
        with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(file), "")):
            tool._load()
        assert tool.trace.total_s == 7.875
        tool.axis.setCurrentIndex(1)
        assert tool.trace.total_s == 3.28125
        tool.delta.setValue(5.)
        assert tool.trace.curve == "trapezoid"
        tool.delta.setValue(0.)
        assert tool.trace is None and not tool.plot.series
        tool.delta.setValue(45.)
        tool.tabs.setCurrentIndex(1)
        tool.preset.setCurrentIndex(1)
        tool.angle.setValue(90)
        assert abs(tool.trace.total_s-6.65) < 1e-9
        assert tuple(map(len, tool.trace.edges_s)) == (416, 446)
        for mode in range(tool.mode.count()):
            tool.mode.setCurrentIndex(mode)
            tool.preset.setCurrentIndex(tool.preset.count()-1)
            for i in range(tool.metric_box.count()):
                tool.metric_box.setCurrentIndex(i)
                QTest.mouseMove(tool.plot, tool.plot.rect().center())
                app.processEvents()
                assert tool.plot.series and not tool.plot.grab().isNull()
        assert bench.opens == bench.starts == 0
        plain = MockRobotDriver(joints=("A", "B", "C"))
        service.select(plain)
        tool._sync()
        assert not tool.tabs.isTabEnabled(1) and tool.axis.count() == 3
        assert tool.tabs.currentIndex() != 1
        tool.tabs.setCurrentIndex(0)
        tool.fields["ratio"].setValue(2.)
        assert service.motion_profile()["joints"]["A"]["hardware"]["ratio"] == 2
        service.select(bench)
        tool._reset()  # 切设备后的过期界面不得覆盖该设备之前的配置
        assert tool.fields["long_ms"].value() == 3
        assert bench.opens == bench.starts == plain.opens == 0
        service.connect().result(2)
        service.enable(True)
        service.start("hold", dict(confirmed=True)).result(2)
        service.start("test_line", dict(confirmed=True, angle=90, distance=35)).result(2)
        service.release().result(2)
        tool.tabs.setCurrentIndex(2)
        assert list(tool.plot.series) == ["mock"]
        assert len(tool.plot.series["mock"].x) >= 50
        assert not tool.grab().isNull()
        for _ in range(3):
            tool.close()
            tool.show()
            app.processEvents()
        assert bench.opens == bench.starts == 1
        print(f"PASS motion profiles Qt {tool.devicePixelRatioF():g}x, 7 metrics, 6 presets groups, "
              "save/load, device switch, mock feedback")
    finally:
        tool.close()
        service.close()


if __name__ == "__main__":
    app = W.QApplication([])
    font = Path(os.environ.get("WINDIR", ""))/"Fonts/msyh.ttc"
    if font.is_file():
        G.QFontDatabase.addApplicationFont(str(font))
        app.setFont(G.QFont("Microsoft YaHei UI", 9))
    with TemporaryDirectory() as tmp:
        check(app, Path(tmp))
