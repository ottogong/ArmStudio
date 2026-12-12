"""在实际 Qt 编辑器补全关节名、查接口并用 F5 执行插入的样例。"""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.control import Session
from studio.editor_api import HELP, METHODS, candidates, context, example
from studio.project import Project
from studio.ui import MainWindow
from studio.workbench_editor_api import ApiReference


def check(folder):
    assert set(HELP)==set(METHODS) and all(callable(getattr(Session,k,None)) for k in METHODS)
    for text in ('# arm.', 'print("arm.', 's = """\narm.', 'other.arm.', 'farm.', 's = "an arm.'):
        assert context(text) is None,text
    assert context('message="arm."\narm.ca').prefix=="ca"
    assert context("arm.capture(\n  name='ove").prefix=="ove"
    assert context("print(arm.sensors()['J").kind=="sensors"
    assert context("arm.set_target('x", "left', 0)").right=="left'"
    p=Project.open(ROOT/"examples/Arm500_R2").save_as(folder/"R2")
    main=MainWindow(p)
    main.show()
    ed=main.show_tool("editor")
    ed.new()
    field=ed.code
    field.setFocus()
    aid=field.api_completion
    popup=aid.suggestions.popup()
    def edit(before,after=""):
        popup.hide()
        field.setPlainText(before+after)
        cur=field.textCursor()
        cur.setPosition(len(before.encode("utf-16-le"))//2)
        field.setTextCursor(cur)
    def choices():
        return [aid.model.item(i).data(C.Qt.ItemDataRole.UserRole) for i in range(aid.model.rowCount())]
    def accept(name):
        i=choices().index(name)
        index=aid.suggestions.completionModel().index(i,0)
        popup.setCurrentIndex(index)
        QTest.keyClick(popup,C.Qt.Key.Key_Return)
        await_condition(lambda:not popup.isVisible(),"补全菜单未关闭")
    edit("arm")
    QTest.keyClicks(field,".")
    assert popup.isVisible() and "set_target" in choices()
    accept("set_target")
    assert field.toPlainText()=="arm.set_target()" and field.textCursor().position()==15,field.toPlainText()
    QTest.keyClicks(field,'"')
    assert set(choices())=={"J1","J2","J3","jaw"} and popup.isVisible()
    accept("jaw")
    assert field.toPlainText()=="arm.set_target('jaw')"
    assert field.toPlainText()[field.textCursor().position()]==")"
    field.undo()
    assert field.toPlainText()=='arm.set_target(")'
    edit('tooltip = "🦾"; print(arm.jo','ints()["J2"])')
    QTest.keyClick(field,C.Qt.Key.Key_Space,C.Qt.KeyboardModifier.ControlModifier)
    accept("joints")
    assert field.toPlainText()=='tooltip = "🦾"; print(arm.joints()["J2"])'
    edit('print(arm.joints()["jaw_','"])')
    QTest.keyClick(field,C.Qt.Key.Key_Space,C.Qt.KeyboardModifier.ControlModifier)
    accept("jaw_follower")
    assert field.toPlainText()=="print(arm.joints()['jaw_follower'])"
    edit('frame = arm.capture("ove','rhead")')
    QTest.keyClick(field,C.Qt.Key.Key_Space,C.Qt.KeyboardModifier.ControlModifier)
    accept("overhead")
    assert field.toPlainText()=="frame = arm.capture('overhead')"
    edit('print(arm.sensors()["J1_')
    aid.show(True)
    assert "J1_MT6701" in choices()
    QTest.keyClick(popup,C.Qt.Key.Key_Escape)
    edit("# arm.")
    aid.show(True)
    assert not popup.isVisible()
    edit("# 保留这行，再插入本工程能执行的调用")
    def reference(term,picture=None):
        details={}
        def fill():
            dlg=W.QApplication.activeModalWidget()
            if not isinstance(dlg,ApiReference):
                details["error"]="F1 没有打开 API 参考"
                if dlg:
                    dlg.reject()
                return
            dlg.search.setText(term)
            details["count"]=dlg.list.count()
            details["sample"]=dlg.source.toPlainText()
            if picture:
                details["picture"]=dlg.grab().save(str(ROOT/"evidence"/picture))
            if dlg.insert.isEnabled():
                dlg.insert.click()
            else:
                dlg.reject()
        C.QTimer.singleShot(25,fill)
        ed.actions["reference"].trigger()
        assert details.get("count")==1,details
        return details
    note=reference("set_target","editor-api-reference.png")
    assert note["picture"] and note["sample"] in field.toPlainText()
    assert field.toPlainText().startswith("# 保留这行\n") or field.toPlainText().startswith("# 保留这行，再插入本工程能执行的调用\n")
    reference("arm.capture(")
    script=p.root/"scripts"/"接口试车.py"
    with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(script),"")):
        ed.actions["run"].trigger()
    await_condition(lambda:not main.runner.active,"工程 API 示例未完成",30)
    output=ed.output.toPlainText()
    assert "(480, 640, 3)" in output and "Traceback" not in output,output
    assert abs(main.session.joints()["J1"]["value"]-.523598775598)>.01
    assert script.is_file() and example("transmission",main.session)==""
    v1=Project.open(ROOT/"examples/V1_B125").save_as(folder/"V1")
    assert main.open_project(v1.root)
    fresh=main.show_tool("editor")
    assert {r[0] for r in candidates(context('arm.set_target("'),main.session)}=={"J1","J2"}
    assert fresh.code.api_completion.editor.host.session.project.root==v1.root
    assert fresh.project_sources.root == fresh.drafts.store.project == v1.root
    assert candidates(context('arm.transmission()["'),main.session)==[]
    v2=Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"V2")
    assert main.open_project(v2.root)
    ed=main.show_tool("editor")
    probe=v2.root/"scripts"/"传动参数.py"
    probe.write_text("",encoding="utf8")
    ed.open_path(probe)
    field=ed.code
    aid=field.api_completion
    popup=aid.suggestions.popup()
    ed.activateWindow()
    field.setFocus()
    await_condition(field.hasFocus,"V2 编辑器未获得焦点")
    edit("arm.trans")
    aid.show(True)
    accept("transmission")
    assert field.toPlainText()=="arm.transmission()"
    edit('arm.transmission()["')
    aid.show(True)
    assert set(choices())=={"J1","J2","enabled","payload_kg"}
    accept("J1")
    edit('arm.transmission()["J1"]["')
    aid.show(True)
    axis_keys=choices()
    assert set(axis_keys)=={"backlash_rad","speed_rad_s","acceleration_rad_s2","torque_nm"}
    accept("backlash_rad")
    assert field.toPlainText().endswith("['backlash_rad'")
    edit("# 只读本次试验的参数")
    initial=main.session.transmission()
    note=reference("传动","editor-api-transmission.png")
    assert note["picture"] and "arm.transmission()" in note["sample"]
    reference("arm.mark(")
    reference("arm.measure(")
    ed.activateWindow()
    field.setFocus()
    await_condition(field.hasFocus,"F5 前编辑器未获焦点")
    QTest.keyClick(field,C.Qt.Key_F5)
    await_condition(lambda:main.runner.active,"V2 F5 未启动")
    await_condition(lambda:not main.runner.active,"V2 F5 未结束",30)
    assert main.runner.last_result=="脚本完成" and "J1 齿隙 rad" in ed.output.toPlainText(),ed.output.toPlainText()
    events=[json.loads(line) for line in main.runner.last_record.read_text("utf8").splitlines()]
    assert main.session.transmission()==initial
    assert any(row["event"]=="marker" and row["name"]=="开始观察" for row in events)
    assert any(row["event"]=="measurement" and row["name"]=="末端高度" and row["unit"]=="m" for row in events)
    pad_targets={n:j["target"] for n,j in main.session.joints().items()}
    for method in ("begin_live_jog","update_live_jog","end_live_jog"):
        edit("# 软件点动示例，当前没有输入发布器")
        note=reference("arm."+method+"(")
        assert 'run_joint_jog(arm, source, rates' in note["sample"] and "'J2'" in note["sample"]
    ed.activateWindow()
    field.setFocus()
    await_condition(field.hasFocus,"插入点动示例后编辑器未获得键盘焦点")
    QTest.keyClick(field,C.Qt.Key_F5)
    await_condition(lambda:main.runner.active,"F1 点动示例未启动 · "+ed.output.toPlainText()[-350:])
    await_condition(lambda:not main.runner.active,"F1 点动示例未结束",15)
    assert main.runner.last_result=="脚本完成" and {n:j["target"] for n,j in main.session.joints().items()}==pad_targets
    assert main.close()
    return dict(public_methods=len(METHODS),r2_commandable=["J1","J2","J3","jaw"],follower_read_only=True,
                actual_camera_shape=[480,640,3],surrogate_prefix_and_suffix_preserved=True,incremental_undo=True,
                f5_succeeded=True,model_switch=["J1","J2"],editor_and_drafts_follow_project=True,
                v2_transmission_keys=axis_keys,v2_f5_readonly=True,marker_and_measurement=True,
                jog_help_three_signatures=True,jog_example_f5_without_sender_stayed_still=True)


if __name__=="__main__":
    app=W.QApplication([])
    with TemporaryDirectory() as tmp:
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(Path(tmp)/"settings")
        if app.platformName()=="offscreen":
            G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"])/"Fonts/msyh.ttc"))
        report=check(Path(tmp))
    out=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/editor-api.json").write_text(out+"\n",encoding="utf8")
    print(out)
