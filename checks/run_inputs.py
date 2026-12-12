"""Rebuild from runs alone, rerun the actual GUI script, then change the recovered CSV."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic,sleep
from unittest.mock import patch

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio import run_inputs
from studio.project import Project
from studio.parameter_sweep import read_experiment,run_sweep
from studio.run_project import stage_run
from studio.ui import MainWindow
from studio.workbench_run_inputs import RunInputsDialog


def wait(fn):
    deadline=monotonic()+20
    while not fn():
        W.QApplication.processEvents()
        QTest.qWait(8)
        if monotonic()>deadline:
            raise AssertionError("运行或读取未在规定时间内完成")


def rows(log,event):
    return [r for r in map(json.loads,log.read_text(encoding="utf8").splitlines()) if r.get("event")==event]


def record(project,rel):
    process=subprocess.run([sys.executable,str(ROOT/"main.py"),str(project.root),"--script",rel,"--record"],
                           env={**os.environ,"PYTHONUTF8":"1"},capture_output=True,encoding="utf8",timeout=30)
    assert process.returncode==0,process.stdout+process.stderr
    return Path(next(s.removeprefix("RUN_RECORD=") for s in process.stdout.splitlines() if s.startswith("RUN_RECORD=")))


def rejected(fn,word):
    try:
        fn()
    except (ValueError,OSError) as exc:
        assert word in str(exc),str(exc)
    else:
        raise AssertionError(word)


def exercise(folder):
    seed=Project.open(ROOT/"examples/bench").save_as(folder/"原项目")
    csv="data/肩轴试验.csv"
    rel="scripts/05_csv_experiment.py"
    raw=(seed.root/csv).read_bytes()
    ignored=seed.root/"data/未登记.txt"
    ignored.write_text("ordinary reads are not archived",encoding="utf8")
    original=record(seed,rel)
    experiment=run_sweep(seed,rel,"kp:shoulder",[14.,18.],"shoulder")
    trials=read_experiment(experiment)["trials"]
    assert all(t["status"]=="success" for t in trials)
    sweep_runs=folder/"仅复制扫描"/"runs"
    shutil.copytree(experiment.parent/"runs",sweep_runs)
    for i,trial in enumerate(trials):
        trial_log=sweep_runs/Path(trial["log"]).name
        data=rows(trial_log,"project_input")
        assert len(data)==1 and run_inputs.read_version(trial_log,data[0])==raw
        staged,trial_session=stage_run(trial_log,folder/f"试次{i}")
        try:
            assert (staged.project.root/csv).read_bytes()==raw
        finally:
            trial_session.close()
            staged.close()
    assert len(list((sweep_runs/"inputs").glob("*.bin")))==1
    first=rows(original,"project_input")
    assert len(first)==1 and first[0]["sha256"]==sha256(raw).hexdigest()
    start_value=rows(original,"measurement")[0]["value"]
    moved=folder/"仅复制运行"/"runs"
    shutil.copytree(original.parent,moved)
    original=moved/original.name
    seed.root.rename(folder/"已移走原项目")
    replacement=Project.open(ROOT/"examples/Arm500_R2").save_as(folder/"其他工程")
    owner=MainWindow(replacement)
    owner.display_timer.stop()
    owner.script_clock.setChecked(True)
    dest=folder/"恢复的 台架"
    dest.mkdir()
    try:
        analysis=owner.show_tool("runs")
        analysis.load(original)
        wait(lambda:analysis.loader is None)
        exported=folder/"另存的中文.csv"
        ui_result={}
        def check_dialog():
            dlg=W.QApplication.activeModalWidget()
            if not isinstance(dlg,RunInputsDialog):
                return
            try:
                dlg.verify.click()
                ui_result["verified"]="已核验" in dlg.info.text() and "时间_s" in dlg.preview.toPlainText()
                with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(exported),"")):
                    dlg.export.click()
            finally:
                dlg.accept()
        C.QTimer.singleShot(30,check_dialog)
        analysis.inputs_action.trigger()
        assert ui_result.get("verified") and exported.read_bytes()==raw
        with patch.object(W.QFileDialog,"getExistingDirectory",return_value=str(dest)):
            analysis.new_from_run.trigger()
        assert owner.project.root==dest and (dest/csv).read_bytes()==raw and not (dest/"data/未登记.txt").exists()
        editor=owner.show_tool("editor")
        editor.open_path(dest/rel)
        def f5():
            editor.actions["run"].trigger()
            wait(lambda:not owner.runner.active)
            assert owner.runner.last_result=="脚本完成",owner.runner.last_failure
            return owner.runner.last_record
        rerun=f5()
        assert rows(rerun,"measurement")[0]["value"]==start_value
        assert rows(rerun,"sample")==rows(original,"sample")
        changed=raw.replace(b"0.5,-6",b"0.5,16")
        assert raw!=changed
        (dest/csv).write_bytes(changed)
        owner.session.reset()
        edited=f5()
        different=rows(edited,"measurement")[0]["value"]
        assert different!=start_value and rows(edited,"project_input")[0]["sha256"]==sha256(changed).hexdigest()
        # Cancel an actual F5 script waiting for a slow read. No incomplete observation is advertised.
        entered=Event()
        done=Event()
        real=run_inputs.bounded_read
        def slower(path,cancelled=lambda:False):
            entered.set()
            try:
                while not cancelled():
                    sleep(.005)
                return real(path,cancelled)
            finally:
                done.set()
        with patch.object(run_inputs,"bounded_read",slower):
            editor.actions["run"].trigger()
            wait(entered.is_set)
            owner.runner.stop()
            wait(done.is_set)
        assert owner.runner.last_result=="已中止脚本" and not rows(owner.runner.last_record,"project_input")
    finally:
        owner.close()
    p=Project.open(ROOT/"examples/Arm500_R2").save_as(folder/"多版 R2")
    path="数据/参考.csv"
    file=p.root/path
    file.parent.mkdir()
    file.write_bytes(b"first\r\n")
    script=p.root/"scripts/versions.py"
    script.write_text('from pathlib import Path\np=Path("数据/参考.csv")\n'
        'assert arm.read_input(p)==arm.read_input(p)==b"first\\r\\n"\n'
        'p.write_bytes(b"second")\nassert arm.read_input(p)==b"second"\n'
        'p.write_bytes(b"first\\r\\n")\nassert arm.read_input(p)==b"first\\r\\n"\n',encoding="utf8")
    history=record(p,"scripts/versions.py")
    versions=rows(history,"project_input")
    assert len(versions)==3 and [run_inputs.read_version(history,r) for r in versions]==[b"first\r\n",b"second",b"first\r\n"]
    assert len(list((history.parent/"inputs").glob("*.bin")))==2
    stage,session=stage_run(history,folder/"复现多版")
    try:
        assert (stage.project.root/path).read_bytes()==b"first\r\n" and any("2 个版本" in n for n in stage.manifest["notes"])
    finally:
        session.close()
        stage.close()
    ledger=run_inputs.InputLedger(type("Live",(),{"project":p,"engine":None})(),history)
    too_large=p.root/"too-large.bin"
    with too_large.open("wb") as f:
        f.truncate(run_inputs.FILE_LIMIT+1)
    rejected(lambda:ledger.read(too_large.name,lambda:False),"MiB")
    for protected in ("../外部.csv","C:/outside.csv","project.json","runs/private.bin","scripts/versions.py","checkpoints/运行起点.armstate"):
        rejected(lambda:ledger.read(protected,lambda:False),"路径")
    forged=history.parent/"冲突.jsonl"
    lines=history.read_text("utf8").splitlines()
    for forbidden in ("project.json",p.data["robot"],"scripts/versions.py"):
        row=dict(versions[0],path=forbidden)
        forged.write_text("\n".join(lines[:-1]+[json.dumps(row),lines[-1]])+"\n",encoding="utf8")
        rejected(lambda:stage_run(forged,folder/"冲突"),"路径" if forbidden!=p.data["robot"] else "冲突")
        assert not (folder/"冲突").exists()
    blob=run_inputs.attachment(history,versions[1]["sha256"])
    blob.write_bytes(b"broken")
    rejected(lambda:stage_run(history,folder/"损坏"),"SHA-256")
    return dict(csv_sha256=first[0]["sha256"],csv_bytes=len(raw),sim_samples=len(rows(original,"sample")),
        first_deg=start_value,restored_deg=start_value,edited_deg=different,exact_samples_equal=True,
        gui_export_equal=True,unrequested_file_absent=True,versions_seen=len(versions),distinct_blobs=2,
        per_read_cancelled=True,corrupt_version_rejected=True,model_and_script_conflicts_rejected=True,
        isolated_sweep_logs_restored=len(trials),sweep_shared_blobs=1)


if __name__=="__main__":
    app=W.QApplication([])
    with TemporaryDirectory() as tmp:
        report=exercise(Path(tmp))
    out=json.dumps(report,ensure_ascii=False,indent=2)
    (ROOT/"evidence/run-inputs.json").write_text(out+"\n",encoding="utf8")
    print(out)
