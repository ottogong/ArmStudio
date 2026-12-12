"""成功 F5、缓存字节码、重新载入模块和历史工程迁移的实际源码核对。"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import py_compile
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.project import Project
from studio.run_sources import attachment, read
from studio.ui import MainWindow


def revisions():
    first="# coding: gb18030\nname='肩轴旧增益'\nvalue=0.14\n".encode("gb18030")
    second="# coding: gb18030\nname='肩轴复测的增益'\nvalue=-0.26\n".encode("gb18030")
    return first,second


def source_rows(file):
    return [r for line in file.read_text(encoding="utf8").splitlines() if (r:=json.loads(line))["event"]=="script_source"]


def f5(host,editor):
    editor.activateWindow()
    editor.code.setFocus()
    QTest.qWait(100)
    QTest.keyClick(editor.code,C.Qt.Key.Key_F5)
    assert host.runner.active,host.console.toPlainText()
    await_condition(lambda:not host.runner.active,"F5 未结束")
    return host.runner.last_record


def run(folder,screenshot):
    app=W.QApplication.instance() or W.QApplication([])
    p=Project.open(ROOT/"examples/bench").save_as(folder/"源实验")
    host=MainWindow(p)
    host.show()
    script=p.root/"scripts"/"run.py"
    helper=script.with_name("motor.py")
    first,second=revisions()
    helper.write_bytes(first)
    helper.with_suffix(".data").write_bytes(second)
    stale=script.with_name("stale.py")
    stale.write_bytes(b"val = 10\n")
    stamp=stale.stat()
    py_compile.compile(str(stale),doraise=True)
    stale.write_bytes(b"val = 20\n")
    os.utime(stale,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
    big=script.with_name("large.py")
    big.write_bytes(b"value=8\n#"+b"z"*(1024*1024))
    external=folder/"external"
    external.mkdir()
    (external/"external_only.py").write_text("value=4\n",encoding="utf8")
    script.write_text(f"""from pathlib import Path
import sys, importlib
sys.path.insert(0,{str(external)!r})
import external_only, stale, large, motor
print("first",motor.name,stale.val,large.value,external_only.value)
arm.set_target("shoulder",motor.value)
arm.wait(.08)
p=Path(motor.__file__)
p.write_bytes(p.with_suffix(".data").read_bytes())
importlib.invalidate_caches()
importlib.reload(motor)
print("second",motor.name)
arm.set_target("shoulder",motor.value)
arm.wait(.08)
""",encoding="utf8")
    original_script=script.read_bytes()
    try:
        host.script_clock.setChecked(True)
        editor=host.show_tool("editor")
        editor.open_path(script)
        log=f5(host,editor)
        assert host.runner.last_result=="脚本完成" and host.session.joints()["shoulder"]["target"]==-.26
        output=host.console.toPlainText()
        assert "first 肩轴旧增益 10 8 4" in output and "second 肩轴复测的增益" in output
        rows=source_rows(log)
        versions=[r for r in rows if r["path"]=="scripts/motor.py"]
        assert [read(log,r) for r in versions]==[first,second],rows
        assert read(log,next(r for r in rows if r["path"]=="scripts/run.py"))==original_script
        missing={r["path"]:r["reason"] for r in rows if r["source_state"]=="unavailable"}
        assert "字节码" in missing["scripts/stale.py"] and "MiB" in missing["scripts/large.py"]
        assert not any("external_only" in r["path"] for r in rows)
        assert script.read_bytes()==original_script
        encoded=script.with_name("encoded.py")
        initial=("# coding: gb18030\r\nprint('演示')\r\n").encode("gb18030")
        encoded.write_bytes(initial)
        editor.open_path(encoded)
        editor.code.appendPlainText("print('继续')")
        assert editor.save()
        updated=encoded.read_bytes()
        assert "继续" in updated.decode("gb18030") and b"\n" not in updated.replace(b"\r\n",b"")
        failed=script.with_name("syntax.py")
        failed.write_text("def missing(\n",encoding="utf8")
        editor.open_path(failed)
        failed_log=f5(host,editor)
        assert host.runner.last_result=="脚本异常"
        issue=next(r for r in source_rows(failed_log) if r["source_state"]=="syntax_error")
        assert read(failed_log,issue)==failed.read_bytes()
        editor.close()
        copy=p.save_as(folder/"迁移副本")
        new_log=copy.root/"runs"/log.name
        host.open_project(copy.root)
        analysis=host.show_tool("runs")
        analysis.load(new_log)
        await_condition(lambda:analysis.loader is None and analysis.path==new_log,"未载入记录")
        assert analysis.source_action.isEnabled()
        observed={}
        def examine():
            from studio.workbench_run_sources import RunSourcesDialog
            dialog=app.activeModalWidget()
            if not isinstance(dialog,RunSourcesDialog):
                observed["error"]="未打开历史源码"
                if dialog:
                    dialog.reject()
                return
            try:
                index=next(i for i in range(dialog.files.count()) if dialog.files.itemData(i)["path"]=="scripts/motor.py")
                dialog.files.setCurrentIndex(index)
                dialog.tabs.setCurrentIndex(1)
                diff=dialog.diff.toPlainText()
                assert "-value=0.14" in diff and "+value=-0.26" in diff,diff
                if screenshot:
                    assert dialog.grab().save(str(screenshot))
                exported=folder/"导出的旧版本.py"
                with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(exported),"")):
                    dialog.export_button.click()
                assert exported.read_bytes()==first
                attachment(new_log,versions[0]["sha256"]).write_bytes(b"x"*len(first))
                dialog.select_source()
                assert not dialog.export_button.isEnabled() and "SHA-256" in dialog.info.text()
                observed["ok"]=True
            except Exception as exc:
                observed["error"]=repr(exc)
            finally:
                dialog.reject()
        C.QTimer.singleShot(100,examine)
        analysis.source_action.trigger()
        assert observed.get("ok"),observed
    finally:
        host.close()
    return dict(observed_modules=len(rows),two_gb18030_versions=[sha256(v).hexdigest() for v in (first,second)],
                missing=missing,syntax_error_source=issue["sha256"],excluded_external=True,
                relocated_comparison=True,export_identical=True,tamper_refused=True,
                unchanged_entry_bytes=True,legacy_edit_preserved_encoding_and_crlf=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    parser.add_argument("--screenshot",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as tmp:
        result=run(Path(tmp),args.screenshot)
    text=json.dumps(result,ensure_ascii=False,indent=2)
    print(text)
    if args.report:
        args.report.write_text(text+"\n",encoding="utf8")
