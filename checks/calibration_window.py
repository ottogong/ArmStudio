"""在实际 Qt 对话框中读入实拍、留出/剔除/重算、应用并验证处理子进程。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep
from unittest.mock import patch

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.calibration_ui import CalibrationDialog
from studio.project import Project
from studio.vision_ui import VisionWindow
from camera_calibration import REAL


def wait(ready,hint):
    limit=monotonic()+30.
    while not ready() and monotonic()<limit:
        QTest.qWait(12)
        sleep(.002)
    assert ready(),hint


def verify(folder):
    p=Project.create(folder/"project")
    host=VisionWindow(p)
    host.show()
    evidence={}
    errors=[]
    def exercise():
        dialog=host.findChild(CalibrationDialog)
        try:
            assert dialog and dialog.isVisible()
            dialog.kind.setCurrentIndex(1)
            assert dialog.marker.isVisible() and dialog.dims.text()=="方格列×行"
            dialog.kind.setCurrentIndex(0)
            with patch.object(W.QFileDialog,"getExistingDirectory",return_value=str(REAL)):
                dialog.directory.click()
            wait(lambda:dialog.task is None,"角点检测未完成")
            assert len(dialog.views)==18 and dialog.table.rowCount()==18
            assert dialog.mode.text().startswith("Pocket 3 USB")
            dialog.solve.click()
            wait(lambda:dialog.task is None,"拟合未完成")
            assert len(dialog.result["holdout_per_view_rms_px"])==4
            baseline=dialog.result["rms_px"]
            role=dialog.table.cellWidget(1,1)
            role.setCurrentIndex(role.findData("exclude"))
            assert not dialog.save.isEnabled() and dialog.result is None
            dialog.solve.click()
            wait(lambda:dialog.task is None,"未完成剔除与重算")
            assert len(dialog.result["used_images"])==13 and "pose_02.png" in dialog.result["excluded_per_view_rms_px"]
            dialog.table.selectRow(3)
            QTest.qWait(50)
            assert not dialog.preview_image.isNull()
            assert dialog.grab().save(str(ROOT/"evidence/calibration-window.png"))
            dialog.map_view.click()
            QTest.qWait(40)
            assert dialog.grab().save(str(ROOT/"evidence/calibration-coverage.png"))
            dialog.save.click()
            assert host.calibration and Path(host.calibration).is_file() and "已应用" in dialog.status.text()
            applied=json.loads(Path(host.calibration).read_text(encoding="utf8"))
            assert len(applied["used_images"])==13 and applied["mode"]==dialog.mode.text()
            evidence.update(loaded_files=18,inner_corners_per_file=54,first_fit_rms_px=baseline,
                            recalculated_rms_px=applied["rms_px"],holdout_rms_px=applied["holdout_rms_px"],
                            fit_images=13,holdout_images=4,excluded_images=applied["excluded_images"])
        except BaseException as exc:
            errors.append(exc)
        finally:
            dialog.reject()
    C.QTimer.singleShot(50,exercise)
    host.solve_calibration.click()
    if errors:
        raise errors[0]
    persisted=json.loads(host.settings.read_text(encoding="utf8"))
    assert (p.root/persisted["calibration"]).resolve()==Path(host.calibration).resolve()
    host.open_source("image",str(REAL/"pose_03.png"),"undistort")
    wait(lambda:host.index==0 or not host.proc,"去畸变子进程未返回")
    assert host.index==0,host.measurements.toPlainText()
    data=json.loads(host.result)["result"]
    assert data["image_size"]==[1280,720] and data["calibration_size"]==[1280,720]
    host.probe(.2,.2)
    wait(lambda:not host.pending,"原图像素回读未返回")
    assert "原图像素" in host.status.text()
    host.close()
    reopened=VisionWindow(Project.open(p.root))
    assert Path(reopened.calibration).is_file()
    reopened.close()
    evidence.update(project_reopened=True,processor_result=data)
    return evidence


if __name__=="__main__":
    app=W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as tmp:
        data=verify(Path(tmp))
    dest=ROOT/"evidence/calibration-window.json"
    dest.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(dest)
