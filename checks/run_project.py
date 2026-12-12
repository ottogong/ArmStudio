"""只带走运行目录，从 R2 实际夹运中途重建工程并在桌面复跑。"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from desktop import await_condition
from studio.checkpoint import starting_file
from studio.project import Project
from studio.run_project import stage_run
from studio.ui import MainWindow


def rows(file):
    return [json.loads(line) for line in file.read_text(encoding="utf8").splitlines()]


def rejection(log,dest):
    try:
        stage,session=stage_run(log,dest)
    except ValueError as exc:
        assert not dest.exists()
        return str(exc)
    session.close()
    stage.close()
    raise AssertionError("损坏的起点文件未被拒绝")


def check(folder):
    app=W.QApplication.instance() or W.QApplication([])
    original=Project.open(ROOT/"examples/Arm500_R2").save_as(folder/"原始夹运")
    helper=original.root/"maths"/"实验.py"
    helper.parent.mkdir()
    raw="时间 = .20\r\n".encode("utf-8-sig")
    helper.write_bytes(raw)
    script=original.root/"scripts"/"continue_r2.py"
    script.write_text('from maths.实验 import 时间\narm.wait(时间)\nprint("结束",arm.state()["objects"]["cube"])\n',encoding="utf8")
    result=subprocess.run([sys.executable,str(ROOT/"main.py"),str(original.root),"--script","scripts/continue_r2.py",
                           "--record","--from-checkpoint","checkpoints/双指夹运.armstate"],capture_output=True,
                          encoding="utf8",env={**os.environ,"PYTHONIOENCODING":"utf8"},timeout=30)
    assert result.returncode==0,(result.stdout,result.stderr)
    portable=folder/"仅保留记录"
    (original.root/"runs").rename(portable)
    original.root.rename(folder/"另存原始文件")
    log=next(portable.glob("*.jsonl"))
    initial_rows=rows(log)
    header=initial_rows[0]
    start=header["initial_state"]["time"]
    old=[r for r in initial_rows if r["event"]=="sample"]
    assert start>4 and old[0]["t"]==4.038 and old[-1]["t"]==4.238
    dest=folder/"从记录重建"
    dest.mkdir()
    host=MainWindow(Project.open(ROOT/"examples/bench").save_as(folder/"另一个工程"))
    host.show()
    try:
        editor=host.show_tool("editor")
        editor.new()
        editor.code.insertPlainText("# 还没有保存")
        editor.code.document().setModified(True)
        analysis=host.show_tool("runs")
        analysis.load(log)
        await_condition(lambda:not analysis.loader and analysis.path==log,"未打开带走的运行")
        assert analysis.new_from_run.isEnabled()
        with patch.object(W.QFileDialog,"getExistingDirectory",return_value=str(dest)),patch.object(
                W.QMessageBox,"question",return_value=W.QMessageBox.StandardButton.Cancel):
            analysis.new_from_run.trigger()
        assert host.project.root.name=="另一个工程" and editor.code.document().isModified() and not any(dest.iterdir())
        editor.code.document().setModified(False)
        with patch.object(W.QFileDialog,"getExistingDirectory",return_value=str(dest)):
            analysis.new_from_run.trigger()
        assert host.project.root==dest and host.session.clock==start and host.session.trajectory_active
        assert (dest/"maths/实验.py").read_bytes()==raw and (dest/"scripts/continue_r2.py").is_file()
        assert len(list((dest/"robot/meshes").glob("*.stl")))==21
        assert host.session.status=="paused" and host.project.data["scripts"]==["scripts/continue_r2.py"]
        host.script_clock.setChecked(True)
        editor=host.show_tool("editor")
        editor.open_path(dest/"scripts/continue_r2.py")
        editor.activateWindow()
        editor.code.setFocus()
        QTest.qWait(120)
        QTest.keyClick(editor.code,C.Qt.Key.Key_F5)
        assert host.runner.active
        await_condition(lambda:not host.runner.active,"重建工程 F5 未完成")
        assert host.runner.last_result=="脚本完成",host.console.toPlainText()
        samples=[r for r in rows(host.runner.last_record) if r["event"]=="sample"]
        assert samples==old
    finally:
        host.close()
    legacy,session=stage_run(ROOT/"assets/comparison/bench-kp18.jsonl",folder/"旧记录")
    try:
        assert not legacy.manifest["initial"] and session.clock==0 and legacy.manifest["notes"]
    finally:
        session.close()
        legacy.close()
    stopped=False
    def progress(name,_):
        nonlocal stopped
        stopped=True
    try:
        stage_run(log,folder/"取消",cancelled=lambda:stopped,progress=progress)
    except InterruptedError:
        pass
    else:
        raise AssertionError("未停止重建")
    assert not (folder/"取消").exists()
    file=starting_file(log,header["initial_state"]["sha256"])
    file.write_bytes(file.read_bytes()+b"x")
    reason=rejection(log,folder/"损坏")
    return dict(start_s=start,end_s=old[-1]["t"],equal_full_samples=len(old),original_meshes_recovered=21,
                project_sources=["scripts/continue_r2.py","maths/实验.py"],utf8_bom_and_crlf_preserved=True,
                moved_run_folder_only=True,dirty_cancel_preserved=True,cancelled_extraction_not_published=True,
                legacy_model_opened=True,corrupt_start_rejected=reason,
                block_delta_mm=1000*(old[-1]["objects"]["cube"][1]-old[0]["objects"]["cube"][1]))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as tmp:
        result=check(Path(tmp))
    text=json.dumps(result,ensure_ascii=False,indent=2)
    print(text)
    if args.report:
        args.report.write_text(text+"\n",encoding="utf8")
