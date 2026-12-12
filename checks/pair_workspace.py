"""联调入口路径优先级、旧主包兼容，以及只读检查记录行为。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sys
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"tools"), str(ROOT)]
import compare_gamepads as pair


def check(root):
    install = root/"只读安装位置"
    example = install/"examples/V1_B125"
    shutil.copytree(ROOT/"examples/V1_B125",example,ignore=shutil.ignore_patterns("runs","__pycache__"))
    catalog = install/"assets/examples/catalog.json"
    catalog.parent.mkdir(parents=True)
    catalog.write_text(json.dumps({"examples":[{"project":"examples/V1_B125/project.json"}]}),encoding="utf8")
    original = (example/"input/gamepad.json").read_bytes()
    user = root/"甲"
    with patch.object(pair,"ROOT",install), patch.dict(os.environ,{"ARMSTUDIO_SETTINGS_DIR":str(user)}):
        # The working checkout still runs in its explicit source location.
        assert pair.comparison_paths(None,None)==(example, example/"runs/pad-compare")
        (install/"portable-manifest.json").write_text("{}",encoding="utf8")
        report = {"common_frames":2,"common_active_frames":1,"common_enabled_frames":1}
        with patch.object(sys,"argv",["pair","--inspect",str(root/"已有记录")]), patch.object(
                pair,"summarize",return_value=report) as inspect, redirect_stdout(StringIO()):
            pair.main()
            inspect.assert_called_once_with(root/"已有记录")
        assert not user.exists()
        chosen=root/"指定项目"
        assert pair.comparison_paths(chosen,None)==(chosen, chosen/"runs/pad-compare")
        assert pair.comparison_paths(example/"project.json",root/"指定输出")==(
            example/"project.json", root/"指定输出")
        assert not user.exists()
        with ThreadPoolExecutor(max_workers=2) as pool:
            paths = list(pool.map(lambda _:pair.comparison_paths(None,None),range(2)))
        project,out=paths[0]
        assert paths[0]==paths[1] and project==user/"example-projects/V1_B125/project.json"
        assert out==project.parent/"runs/pad-compare"
        mapping=project.parent/"input/gamepad.json"
        assert mapping.read_bytes()==original
        data=json.loads(mapping.read_bytes())
        data["bindings"][0]["rate"]=.31
        mapping.write_text(json.dumps(data),encoding="utf8")
        assert pair.comparison_paths(None,root/"外部记录")== (project,root/"外部记录")
        assert json.loads(mapping.read_bytes())["bindings"][0]["rate"]==.31
        legacy=root/"旧主包用户"
        with patch.dict(os.environ,{"ARMSTUDIO_SETTINGS_DIR":str(legacy)}), patch.dict(sys.modules,{"studio.example_workspace":None}):
            other,other_out=pair.comparison_paths(None,None)
            assert other==legacy/"example-projects/V1_B125/project.json" and (other.parent/"input/gamepad.json").read_bytes()==original
            assert other_out==other.parent/"runs/pad-compare" and not other_out.exists()
        assert (example/"input/gamepad.json").read_bytes()==original and not (example/"runs").exists()
    return dict(source_defaults=True, explicit_project=True, explicit_out=True, inspect_creates_nothing=True,
                concurrent_first_open=True, preserves_user_mapping=True, older_core=True)


def control_files(root):
    folder=root/"操作文件"
    folder.mkdir()
    outcome=folder/"结果.json"
    stop=folder/"中止"
    report={"common_frames":2,"common_active_frames":1,"common_enabled_frames":1}
    with patch.object(sys,"argv",["pair","--result-file",str(outcome),"--stop-file",str(stop)]),redirect_stdout(StringIO()):
        stop.touch()
        pair.main()
        assert not outcome.exists()
        stop.unlink()
        with patch.object(pair,"run",return_value=(folder,report)):
            pair.main()
    assert json.loads(outcome.read_bytes())==dict(folder=str(folder),summary=str(folder/"summary.json"))
    assert not list(folder.glob("*.tmp"))
    saved=outcome.read_bytes()
    with patch.object(sys,"argv",["pair","--inspect",str(folder),"--result-file",str(outcome)]),patch.object(
            pair,"summarize",return_value=report),redirect_stdout(StringIO()):
        pair.main()
    assert outcome.read_bytes()==saved
    # Start real short-lived child processes in place of the two GUIs. Each verifies
    # the coordinator gave it the same STOP signal that the genuine receivers consume.
    sandbox=folder/"二维"
    sandbox.mkdir()
    (sandbox/"main.py").touch()
    shutil.copyfile(ROOT/"studio/gamepad_trace.py",sandbox/"gamepad_trace.py")
    script=folder/"接收器.py"
    script.write_text('''from pathlib import Path
import sys, time
out, side, signal, mode = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), sys.argv[4]
if mode == "ready":
    (out/(side+".jsonl")).write_text("ready",encoding="utf-8")
    if side=="2d":
        while not (out/"3d.jsonl").exists():
            time.sleep(.01)
        time.sleep(.15)
if side=="2d":
    signal.touch()
while not (out/"STOP").is_file():
    time.sleep(.01)
(out/(side+".closed")).touch()
''',encoding="utf8")
    real=subprocess.Popen
    args=SimpleNamespace(sandbox=sandbox,sandbox_python=Path(sys.executable),out=folder/"记录",
                         input=folder/"input.json",seconds=30,stop_file=stop,project=ROOT/"examples/V1_B125")
    for mode in ("starting","ready"):
        def start_receiver(command,**kwargs):
            side="3d" if "-m" in command else "2d"
            dest=kwargs["stdout"].name
            return real([sys.executable,script,Path(dest).parent,side,stop,mode],**kwargs)
        with patch.object(pair.subprocess,"Popen",side_effect=start_receiver),patch.object(pair,"summarize",return_value=report),redirect_stdout(StringIO()):
            if mode=="starting":
                try:
                    pair.run(args)
                except pair.StartupStopped:
                    pass
                else:
                    raise AssertionError("启动期退出未被识别")
                target=next(args.out.glob("pad-*"))
            else:
                target,_=pair.run(args)
        assert (target/"3d.closed").is_file() and (target/"2d.closed").is_file()
        stop.unlink()
    return dict(early_cancel=True, stop_during_startup=True, graceful_stop_after_ready=True,
                result_is_utf8_json=True, inspect_preserves_result=True)


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--report",type=Path)
    options=parser.parse_args()
    with TemporaryDirectory(prefix="联调 工程 ") as folder:
        report=check(Path(folder))
        report.update(control_files(Path(folder)))
        if options.report:
            options.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
        print(json.dumps(report,ensure_ascii=False))
