"""用正式版 runtime/python.exe -B -X utf8 本脚本.py 输出父目录。保留导入的工程和两次 F5 记录。"""
import argparse
import csv
from hashlib import sha256
import json
from math import degrees
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from studio.example_workspace import copy_template
from studio.project_archive import export_archive, inspect_archive, stage_import


TITLE="B125 双沙盒反馈轨迹复演"
ENTRY="scripts/00_same_frame.py"
DEMO=Path(__file__).resolve().parents[1]/"examples/paired_lab"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def run_editor(project):
    from PySide6 import QtCore as C, QtTest as T, QtWidgets as W
    from studio.ui import MainWindow

    def wait(predicate):
        end=monotonic()+45
        while monotonic()<end:
            if predicate():
                return
            T.QTest.qWait(10)
        raise TimeoutError("未按时完成 F5 工作流")

    app=W.QApplication([])
    app.setApplicationName("ArmStudio")
    host=MainWindow(project)
    host.show()
    reports={}
    with (project.root/"data/paired.csv").open(encoding="utf-8-sig",newline="") as stream:
        last=list(csv.DictReader(stream))[-1]
    try:
        assert host.scripts.currentData()==ENTRY
        host.script_clock.setChecked(True)
        editor=host.show_tool("editor")
        assert editor.path==project.root/ENTRY
        original=editor.code.toPlainText()
        for source in ("2d","3d"):
            if source=="3d":
                editor.code.setPlainText(original.replace('source = "2d"', 'source = "3d"',1))
            editor.activateWindow()
            editor.code.setFocus()
            app.processEvents()
            T.QTest.keyClick(editor.code,C.Qt.Key_F5)
            wait(lambda:host.runner.active)
            wait(lambda:not host.runner.active)
            log=Path(host.runner.last_record)
            events=[json.loads(line) for line in log.read_bytes().splitlines()]
            assert not any(e["event"]=="exception" for e in events),events[-4:]
            assert events[0]["script_clock"]=="command" and events[-1]["event"]=="end"
            output=[e["text"] for e in events if e["event"]=="output"]
            assert any("来源 "+source in s for s in output) and sum("现场测角" in s for s in output)==2
            joints=host.session.joints()
            recorded={j:float(last[f"{source}_{j}_feedback_deg"]) for j in ("J1","J2")}
            feedback={j:degrees(joints[j]["value"]) for j in recorded}
            targets={j:degrees(joints[j]["target"]) for j in recorded}
            assert all(abs(targets[j]-recorded[j])<1e-8 for j in recorded)
            assert all(abs(feedback[j]-recorded[j])<.25 for j in recorded)
            samples=[e for e in events if e["event"]=="sample"]
            assert len(samples)>20 and any(abs(s["joints"]["J1"]["value"])>.06 for s in samples)
            reports[source]=dict(log=log.relative_to(project.root).as_posix(),log_sha256=digest(log),
                                 recorded_deg=recorded,simulation_deg=feedback,command_deg=targets,
                                 samples=len(samples),sim_s=events[-1]["t"],stdout=output)
        editor.code.setPlainText(original)
        assert editor.save()
        assert (project.root/ENTRY).read_text(encoding="utf8")== (DEMO/"00_same_frame.py").read_text(encoding="utf8")
        editor.close()
        return reports
    finally:
        host.close()


def build(dest):
    runtime=Path(sys.executable).resolve().parents[1]
    source=runtime/"assets/comparison/dual-pad/paired.csv"
    release=json.loads((runtime/"portable-manifest.json").read_bytes())
    dest=Path(dest).resolve()
    dest.mkdir(parents=True,exist_ok=True)
    archive=dest/(TITLE+".armstudio.zip")
    imported=dest/TITLE
    report_file=dest/(TITLE+" · 验收.json")
    if any(p.exists() for p in (archive,imported,report_file)):
        raise FileExistsError("输出目录已有同名交付物，请另选空目录以保留原实验")
    with TemporaryDirectory(prefix="B125 对照实验 ") as name:
        temp=Path(name)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(temp/"个人配置")
        os.environ["QT_QPA_PLATFORM"]="offscreen"
        origin=copy_template(runtime/"examples/V1_B125",temp/"原工程")
        (origin.root/"data").mkdir()
        shutil.copyfile(source,origin.root/"data/paired.csv")
        shutil.copyfile(DEMO/"00_same_frame.py",origin.root/ENTRY)
        shutil.copyfile(DEMO/"实验说明.md",origin.root/"实验说明.md")
        origin.data["name"]=TITLE
        origin.data["scripts"].insert(0,ENTRY)
        origin.save()
        export_archive(origin,archive,records=True)
        manifest=inspect_archive(archive)
        staged=stage_import(archive,imported)
        try:
            restored=staged.publish()
        finally:
            staged.close()
        assert restored.data["scripts"][0]==ENTRY and digest(restored.root/"data/paired.csv")==digest(source)
        reports=run_editor(restored)
    result=dict(release_git=release["application_git_commit"],runtime=release["python"],qt="offscreen",trigger="F5",
                archive=archive.name,archive_bytes=archive.stat().st_size,archive_sha256=digest(archive),
                archive_mode=manifest["mode"],archived_files=len(manifest["files"]),
                imported_project=str(imported/"project.json"),entry=ENTRY,source_csv_sha256=digest(source),
                default_source="2d",requires_physical_gamepad=False,runs=reports)
    report_file.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out",type=Path)
    args=parser.parse_args()
    print(json.dumps(build(args.out),ensure_ascii=False,indent=2))
