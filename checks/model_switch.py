"""驱动 Qt 的真实导入路径与确认对话框，核对取消、部分保存、自动仪器及重开。"""
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest
from studio.project import Project
from studio.ui import MainWindow


def choose(win, path, accept):
    labels = []
    def answer():
        dialog = W.QApplication.activeModalWidget()
        if dialog is None:
            return
        listing = dialog.findChild(W.QListWidget,"incompatibleBindings")
        if listing is None:
            dialog.reject()
            return
        labels.extend(listing.item(i).text() for i in range(listing.count()))
        if not accept:
            dialog.grab().save(str(ROOT/"evidence/model-switch-dialog.png"))
        button = "removeBindingsAndImport" if accept else "cancelRobotImport"
        dialog.findChild(W.QPushButton,button).click()
    C.QTimer.singleShot(60,answer)
    result = win.import_robot(path)
    assert result == accept and labels
    return labels


def main():
    app = W.QApplication([])
    src = Project.open(ROOT/"examples/Arm500_R2")
    bench = ROOT/"examples/bench/robot/robot.xml"
    camera = dict(name="bench_view",mount="world",pos=[.03,.11,.62],quat=[1,0,0,0],
                  width=368,height=224,fovy_deg=52)
    with TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        project = src.save_as(tmp/"R2")
        project.data["cameras"] = [camera,dict(camera,name="fore_link",mount="forearm"),
                                   dict(camera,name="wrist_cam",mount="wrist")]
        project.save()
        manifest = project.root/"project.json"
        saved_bytes = manifest.read_bytes()
        files = {p.relative_to(project.root) for p in project.root.rglob("*") if p.is_file()}
        win = MainWindow(project)
        win.show()
        QTest.qWait(100)
        session = win.session
        before = deepcopy(win.project.data)
        canceled = choose(win,bench,False)
        assert win.session is session and win.project.data == before
        assert manifest.read_bytes() == saved_bytes
        assert files == {p.relative_to(project.root) for p in project.root.rglob("*") if p.is_file()}
        assert len(canceled) == len(project.data["sensors"])+1
        assert any("wrist_cam" in s and "缺少连杆 wrist" in s for s in canceled)
        assert any("J1_MT6701" in s and "缺少关节 J1" in s for s in canceled)

        accepted = choose(win,bench,True)
        assert accepted == canceled
        reopened = Project.open(project.root)
        assert reopened.data["sensors"] == [] and reopened.data["cameras"] == before["cameras"][:2]
        assert list(win.session.joints()) == ["shoulder","elbow"]
        for key in before.keys() - {"robot","tip","cameras","sensors"}:
            assert before[key] == reopened.data[key], key
        assert win.session.capture("fore_link")["bgr"].shape == (224,368,3)

        # 新模型中同名且同类型的轴保留其量化/频率/方向设置；同名异单位则需确认移除。
        source = ET.parse(bench)
        source.find(".//joint[@name='shoulder']").set("name","J1")
        source.find("actuator/position[@joint='shoulder']").set("joint","J1")
        source.find(".//joint[@name='elbow']").set("name","jaw")
        source.find("actuator/position[@joint='elbow']").set("joint","jaw")
        mixed = tmp/"mixed.xml"
        source.write(mixed,encoding="utf-8")
        original = src.save_as(tmp/"partial")
        win.open_project(original.root)
        listed = choose(win,mixed,True)
        preserved = [s for s in original.data["sensors"] if s["joint"]=="J1"]
        assert win.project.data["sensors"] == preserved
        assert any("jaw_position" in s and "slide → hinge" in s for s in listed)
        assert win.session.sensors()["J1_MT6701"]["bits"] == 14

        # 只有缺键才表示自动配置。纯自动旧项目无弹窗且不写显式设备数组。
        automatic = Project.open(ROOT/"examples/bench").save_as(tmp/"legacy")
        win.open_project(automatic.root)
        with patch.object(win,"_confirm_binding_removal", side_effect=AssertionError("自动模式不应询问")):
            assert win.import_robot(src.root/src.data["robot"])
        legacy = Project.open(automatic.root)
        assert not ({"sensors","cameras"} & legacy.data.keys())
        assert len(win.session.sensors())==10 and len(win.session.cameras())==1
        win.close()
    report = dict(r2_to_bench_confirmation=canceled, cancel_manifest_identical=True,
                  cancel_project_files_identical=True, retained_cameras=["bench_view","fore_link"],
                  unchanged_other_fields=True, partial_replacement_sensors=[s["name"] for s in preserved],
                  joint_unit_mismatch_reported=True, legacy_regenerated_sensors=10, legacy_prompt_count=0)
    (ROOT/"evidence/model-switch.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("模型替换、取消、部分绑定保留及自动模式通过")


if __name__ == "__main__":
    main()
