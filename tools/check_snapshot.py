"""在某次提交的独立中文路径归档上，串行验收 GUI、限并发验收纯计算。"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import file_digest
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp
from time import monotonic
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
COMPUTE = ("core","r2","instruments","absolute_encoder","motion_replay","teach","vision_table",
           "r2_vision_grip","parameter_sweep","joystick_bridge","contact_forces","collision_planning")
DESKTOP = ("desktop","model_switch","urdf_import","gamepad_tape","teach_window","replay_window",
           "recorded_observations","vision_lab","experiment_movie","project_debugger","editor_search")
SPECIAL = {
    "build_r2":"生成 R2 示例，需原装配缓存", "build_v1":"生成 V1 示例，需原 STEP 和 HTML",
    "assembly_sources":"生成装配搜索索引，需源 STEP / 缓存", "example_previews":"重新生成发布缩略图",
    "camera_calibration":"需要原始 Pocket3 标定照片和内参", "calibration_window":"需要外部 Pocket3 原照片",
    "gamepad_pair":"需要原二维项目及其解释器，另有实测便携附包",
    "gamepad_tape_2d":"需要外部旧二维项目、pygame 和 Shapely", "v1":"直接对照外部 V1 CAD",
    "portable_runtime":"需要已构建 Windows ZIP，单独验收", "portable_sandbox":"需要发布 ZIP，独立 SDL 前台验收",
    "portable_addon_manifest":"需要单独的二维附包 ZIP，检验篡改或缺失",
    "firmware_r2":"专项窗口用例会进入安装工具链流程，组合验收只调用已安装 CLI 编译同一草图",
    "build_v1_mass":"重建 STEP 体积与惯量清单，另需原 CAD 和 OCCT",
    "installed_examples":"另有可选的正式 ZIP 受限安装验收，需要同提交发行包及 Windows ACL",
    "portable_cad":"针对完整 ZIP 实测离线 CAD 原生运行库及只读安装",
    "portable_gui_launcher":"在最终 ZIP 或已解压成品上验证原生应用入口",
    "pair_launch_ui":"需可运行的原二维工程或完整双沙盒 ZIP",
    "joystick_calibration":"双端回读已校准摇杆，需要原二维工程和独立解释器",
}
EXTRA = {"recorded_observations":["--report","evidence/snapshot-recordings.json"], "frames":["--desktop"]}
BASE = (*COMPUTE,*DESKTOP,"firmware","compile_rp2040")


@dataclass(frozen=True)
class ReleaseCheck:
    group: str
    purpose: str
    result: str
    files: tuple[str,...] = ()
    report_flag: bool = False
    timeout: int = 180


# 运行器只调用普通验收入口。安装包、原 CAD 和原照片各自有独立输入。
RELEASE = {
    "first_experiment": ReleaseCheck("projects","个人工程、新脚本及明确 F5","first-experiment",
                                     ("assets/examples/catalog.json",)),
    "recent_projects": ReleaseCheck("projects","多进程恢复与中文工程路径","recent-projects"),
    "project_archive": ReleaseCheck("projects","工程包导入、迁移与损坏回滚","project-archive"),
    "script_input": ReleaseCheck("python","F5 中文输入、EOF、命令时钟与批量运行","script-input"),
    "run_sources": ReleaseCheck("python","多文件 Python、编码及历史执行源码","run-sources",report_flag=True),
    "script_clock": ReleaseCheck("python","实时及指令时钟、不同显示节奏","script-clock",report_flag=True),
    "record_cli": ReleaseCheck("recording","终端录制与 F5 RGB-D 同初态","record-cli",
                               ("examples/Arm500_R2/checkpoints/双指夹运.armstate",),True),
    "checkpoint": ReleaseCheck("recording","保存非静止现场、独立进程继续运行","checkpoint",report_flag=True),
    "run_project": ReleaseCheck("recording","由独立归档和源码重建可运行工程","run-project",
                                ("assets/comparison/bench-kp18.jsonl","examples/Arm500_R2/checkpoints/双指夹运.armstate"),True),
    "gamepad_f5": ReleaseCheck("motion","软件手柄心跳、交接和 F5 控制","gamepad-f5",
                               ("examples/V1_B125/scripts/04_live_gamepad.py",)),
    "path_rehearsal": ReleaseCheck("motion","动态副本与正式执行的完整状态","path-rehearsal",report_flag=True),
    "actuator_semantics": ReleaseCheck("motion","位置执行器、导入与归档模型一致性","actuator-semantics",
                                       ("assets/import/rotary_gripper.urdf",)),
    "cad_parts": ReleaseCheck("models","共同坐标网格、运行姿态与单位","cad-parts",
                              ("examples/V1_B125/robot/meshes/s2_377ec0.stl",)),
    "cad_mass": ReleaseCheck("models","随包分件清单、称重、质量中心及惯量","cad-mass",
                             ("assets/assembly/parts.json","examples/V1_B125/engineering/step-solids.json")),
    "colliders": ReleaseCheck("models","局部几何编辑、双指接触与回滚","edited-colliders"),
    "point_cloud": ReleaseCheck("measurement","RGB-D、局部与世界坐标 PLY 回读","point-cloud",
                                ("examples/vision_table/project.json",)),
    "encoder_compare": ReleaseCheck("measurement","两轴跨时钟分段、串口软件回环","encoder-compare",
                                    ("assets/telemetry/clock-alignment/r2-loopback.jsonl",
                                     "assets/telemetry/clock-alignment/r2-joints.jsonl",
                                     "assets/telemetry/clock-alignment/calibration.json")),
    "compare_movie": ReleaseCheck("film","双归档视频编码与实际帧解码","compare-movie",
                                 ("assets/comparison/bench-kp18.jsonl","assets/comparison/bench-kp4.jsonl"),timeout=360),
    "long_run": ReleaseCheck("performance","600 仿真秒、分析和三维回放三个独立进程","long-run",
                             ("assets/motion/r2-grip/transfer.jsonl",),timeout=300),
    "editor_entry": ReleaseCheck("python","在辅助模块内断点和 F5 仍运行选定入口","editor-entry"),
    "console_load": ReleaseCheck("python","长行、并发打印、界面响应和完整输出","console-load",report_flag=True),
    "run_inputs": ReleaseCheck("recording","恢复实际读入的文件、多版本与再次运行","run-inputs"),
    "script_measurements": ReleaseCheck("measurement","脚本上报数值、命名标记与原物理采样","script-measurements",report_flag=True),
    "compare_measurements": ReleaseCheck("measurement","按实验标记对齐两次运行并解码影片","compare-measurements"),
    "sweep_measurements": ReleaseCheck("measurement","独立扫描试次的分段统计、缺测与单位","sweep-measurements"),
    "board_feedback": ReleaseCheck("measurement","F5、板卡软件回环与连接状态","board-feedback"),
    "frames": ReleaseCheck("measurement","世界坐标树、相机及脚本实窗","frames",report_flag=True),
    "multiview": ReleaseCheck("measurement","同一物理步双相机 RGB-D、投影与遮挡","multiview"),
    "pose_ik": ReleaseCheck("motion","具名关节在位置和朝向约束下的逆解","pose-ik",
                            ("examples/pose_stage/project.json",),True),
    "planning_orientation": ReleaseCheck("motion","桌面位姿试算、世界轴旋转及不可达反馈","planning-orientation",report_flag=True),
    "planning_preview": ReleaseCheck("motion","回看碰撞点和绕障路径，保持仿真原状","planning-preview",report_flag=True),
    "replay_force_vectors": ReleaseCheck("film","原记录的接触力、三维箭头和影片","replay-force-vectors"),
    "step_geometry": ReleaseCheck("models","多层 STEP、重复实例、单位及原生颜色","step-geometry",
                                  ("assets/import/paired_carriers.step",),True),
    "step_assembly_ui": ReleaseCheck("models","Qt 分件挂载、保存重开、模拟运动与取消","step-assembly-ui",
                                    ("assets/import/paired_carriers.step",)),
    "example_import": ReleaseCheck("projects","旧个人副本补入台架、一代和 R2 新实验","example-import"),
    "runtime_info": ReleaseCheck("python","脚本实际解释器、归档组件版本与旧记录","runtime-info",report_flag=True),
    "gamepad_view": ReleaseCheck("motion","单次渲染、屏幕摇杆与同步三维操控画面","gamepad-pilot",report_flag=True),
    "pair_workspace": ReleaseCheck("motion","双沙盒个人映射、停止信号与结果发布","pair-workspace",report_flag=True),
    "paired_gamepad_view": ReleaseCheck("motion","同源联调记录、逐帧角度与回看时间轴","paired-gamepad-view",
                                     tuple("assets/comparison/dual-pad/"+n for n in ("paired.csv","summary.json","2d.jsonl","3d.jsonl"))),
}
GROUPS = tuple(dict.fromkeys(c.group for c in RELEASE.values()))


def checksum(f):
    with Path(f).open("rb") as stream:
        return file_digest(stream,"sha256").hexdigest()


def always_new(parent,prefix):
    parent.mkdir(parents=True,exist_ok=True)
    return Path(mkdtemp(prefix=prefix,dir=parent))


def installed_cli():
    local = Path(os.environ.get("LOCALAPPDATA",""))
    pf = Path(os.environ.get("ProgramFiles","C:/Program Files"))
    for candidate in (os.environ.get("ARMSTUDIO_ARDUINO_CLI"),shutil.which("arduino-cli"),
                      local/"ArmStudio/toolchains/arduino-cli-1.6.0/arduino-cli.exe",
                      pf/"Arduino IDE/resources/app/lib/backend/resources/arduino-cli.exe",
                      local/"Programs/Arduino IDE/resources/app/lib/backend/resources/arduino-cli.exe"):
        if candidate and Path(candidate).is_file():
            return str(Path(candidate).resolve())


def classify(archive):
    result = {}
    for p in sorted((archive/"checks").glob("*.py")):
        n = p.stem
        if n in COMPUTE:
            category = "计算 / 无交互"
        elif n in DESKTOP:
            category = "桌面串行"
        elif n in RELEASE:
            case=RELEASE[n]
            category=f"扩展发布 / {case.group} / {case.purpose}"
        elif n == "firmware":
            category = "已安装 CLI / 桌面软件编译及回环"
        else:
            category = SPECIAL.get(n,"其他独立专项，本轮组合不重复运行")
        result[n] = category
    return result


def execute(argv,root,env,log,timeout):
    with log.open("xb") as stream:
        with subprocess.Popen(argv,cwd=root,env=env,stdout=stream,stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL) as child:
            try:
                return child.wait(timeout),False
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    killer=Path(os.environ["SystemRoot"])/"System32/taskkill.exe"
                    subprocess.run([str(killer),"/PID",str(child.pid),"/T","/F"],stdout=stream,stderr=stream)
                else:
                    child.kill()
                child.wait(15)
                return child.returncode,True


def case_interpreter(python, work, scratch):
    """Rebase an embedded runtime's fixed paths for this case, including independently launched children."""
    exe=Path(python)
    runtime=exe.parent
    configs=list(runtime.glob("python*._pth"))
    if os.name!="nt" or not configs:
        return str(exe)
    if len(configs)!=1:
        raise ValueError(f"便携运行时有多个 ._pth 配置，无法核对其应用路径：{runtime}")
    config=configs[0]
    paths=[]
    includes_site=False
    for line in config.read_text("utf-8-sig").splitlines():
        item=line.strip()
        if not item or item.startswith("#"):
            continue
        if item=="import site":
            includes_site=True
            continue
        location=(runtime/item).resolve()
        if location==runtime.parent:
            continue  # The application comes from the extracted commit, including for python -m.
        if not location.is_relative_to(runtime):
            raise ValueError(f"无法确认便携解释器的运行库路径：{location}")
        paths.append(str(location))
    clone=scratch/"验收解释器"
    clone.mkdir()
    # CPython locates its DLL-specific ._pth next to python3*.dll. These few binaries suffice;
    # the standard library, wheels and native extension dependencies stay in the selected runtime.
    for file in runtime.iterdir():
        if file.is_file() and file.suffix.lower() in (".dll",".exe"):
            shutil.copyfile(file,clone/file.name)
    paths.extend([str(work),str(work/"checks")])
    if includes_site:
        paths.append("import site")
    (clone/config.name).write_text("\n".join(paths)+"\n",encoding="utf-8")
    return str(clone/exe.name)


def check_embedded_paths(python,work,scratch,env):
    # A fresh process with an unrelated cwd also covers python -m, Qt workers and other subprocesses.
    source=("import importlib.util as u,json,sys\n"
            "def origin(name):\n"
            "    found=u.find_spec(name)\n"
            "    return found.origin if found else None\n"
            "print(json.dumps([origin('studio'),origin('desktop'),sys.flags.isolated,sys.flags.no_site]))")
    raw=subprocess.check_output([python,"-X","utf8","-c",source],cwd=scratch,env=env,timeout=15)
    studio,desktop,isolated,no_site=json.loads(raw)
    app=work/"studio/__init__.py"
    helper=work/"checks/desktop.py"
    if not isolated or not studio or Path(studio).resolve()!=app.resolve():
        raise ValueError(f"便携子进程没有从当前用例的归档读取 studio：{studio}")
    if helper.is_file() and (not desktop or Path(desktop).resolve()!=helper.resolve()):
        raise ValueError(f"便携子进程没有从当前用例的归档读取 checks/desktop.py：{desktop}")
    return dict(application=app.relative_to(work).as_posix(),sibling="checks/desktop.py" if helper.is_file() else None,
                isolated=bool(isolated),site_enabled=not no_site)


def portable_report(out,report):
    """保存适合随项目携带的复验信息，原始绝对路径、命令和日志保留在原目录。"""
    base=str(out)
    def redact(row):
        item=dict(row)
        if "argv" in item:
            item["argv"]=[arg.replace(base,"{run}") for arg in item["argv"]]
            if report.get("release_zip"):
                item["argv"]=["{release-zip}" if arg==report["release_zip"] else arg for arg in item["argv"]]
            item["argv"][0]="{arduino-cli}" if row["argv"][0]==report.get("cli") else "{python}"
            item["cwd"]=row["cwd"].replace(base,"{run}")
        log=out/row.get("log","")
        if log.is_file():
            item["log_sha256"]=checksum(log)
        if "stages" in item:
            item["stages"]=[redact(step) for step in item["stages"]]
        if item.get("reason"):
            item["reason"]=item["reason"].replace(base,"{run}")
        return item
    rows=[redact(row) for row in report["cases"]]
    return dict(commit=report["commit"],suite=report["suite"],source_archive_sha256=report["source_archive_sha256"],
                release_zip_sha256=report.get("release_zip_sha256"),
                started_utc=report["started_utc"],python_version=report["python_version"],
                cpu_workers=report["compute_parallelism"],desktop_workers=1,inventory=report["inventory"],
                case_count=len(rows),passed=sum(r["status"]=="passed" for r in rows),cases=rows)


def long_run(work,scratch,out,env,python,report):
    folder=scratch/"十分钟记录"
    report["stages"]=[]
    report.pop("log")
    combined={}
    for mode in ("generate","analysis","replay"):
        result=scratch/(mode+".json")
        log=f"logs/long_run-{mode}.log"
        argv=[python,"-X","utf8","checks/long_run.py",mode,str(folder),"--report",str(result)]
        print(f"开始 long_run/{mode}",flush=True)
        start=monotonic()
        timeout=RELEASE["long_run"].timeout
        rc,expired=execute(argv,work,env,out/log,timeout)
        report["stages"].append(dict(name=mode,argv=argv,cwd=str(work),log=log,exit_code=rc,
                                     timeout_s=timeout,timed_out=expired,elapsed_s=round(monotonic()-start,3)))
        if rc or expired:
            report.update(status="failed",log=log,exit_code=rc,timed_out=expired,
                          reason=f"{mode} 超时" if expired else (out/log).read_text("utf8",errors="replace")[-1400:])
            return
        combined[mode]=json.loads(result.read_text("utf8"))
    summary=out/"measurements/long_run.json"
    summary.write_text(json.dumps(combined,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    report.update(status="passed",exit_code=0,timed_out=False,measurement=summary.relative_to(out).as_posix(),
                  measurement_sha256=checksum(summary))


def one(archive,out,name,cli,python,release_zip):
    began=monotonic()
    report=dict(name=name, log=f"logs/{name}.log")
    print(f"开始 {name}",flush=True)
    try:
        with TemporaryDirectory(prefix=f"{name} ",dir=out/"试验副本") as tmp:
            work=Path(tmp)/"工程"
            shutil.copytree(archive,work)
            env=os.environ.copy()
            env.update(PYTHONUTF8="1",PYTHONIOENCODING="utf-8",PYTHONNOUSERSITE="1",PYTHONPATH="")
            env["ARMSTUDIO_SETTINGS_DIR"]=str(Path(tmp)/"个人设置")
            if cli:
                env["ARMSTUDIO_ARDUINO_CLI"]=cli
            spec=RELEASE.get(name)
            if name!="compile_rp2040":
                case_python=case_interpreter(python,work,Path(tmp))
                report["python_mode"]="embedded-archive" if case_python!=python else "direct"
                if case_python!=python:
                    report["module_origin"]=check_embedded_paths(case_python,work,Path(tmp),env)
                python=case_python
            if name=="long_run":
                long_run(work,Path(tmp),out,env,python,report)
                return report
            if name=="compile_rp2040":
                binaries=Path(tmp)/"编译结果"
                argv=[cli,"compile","--fqbn","rp2040:rp2040:waveshare_rp2040_zero",
                      "--output-dir",str(binaries),"examples/Arm500_R2/firmware/R2EncoderFeedback"]
            else:
                argv=[python,"-X","utf8",f"checks/{name}.py",*EXTRA.get(name,[])]
            if spec:
                summary=work/"evidence"/(spec.result+".json")
                # 归档已有历史证据，验收必须得到本次执行新写的结果。
                summary.unlink(missing_ok=True)
                if spec.report_flag:
                    argv.extend(["--report",str(summary)])
            if name=="installed_examples":
                argv.extend(["--release",str(release_zip)])
                summary=work/"evidence/installed-examples.json"
                summary.unlink(missing_ok=True)
            timeout=spec.timeout if spec else 180
            if name in ("firmware","compile_rp2040","installed_examples"):
                timeout=450
            report.update(argv=argv,cwd=str(work),timeout_s=timeout)
            rc,timeout=execute(argv,work,env,out/report["log"],report["timeout_s"])
            report.update(exit_code=rc,timed_out=timeout,status="passed" if rc==0 and not timeout else "failed")
            if rc!=0 or timeout:
                lines=(out/report["log"]).read_text(encoding="utf8",errors="replace").splitlines()
                report["reason"]="超过用例时间上限" if timeout else "\n".join(lines[-8:])[-1500:]
            elif spec or name=="installed_examples":
                result=out/"measurements"/(name+".json")
                json.loads(summary.read_text("utf8"))
                shutil.copyfile(summary,result)
                report.update(measurement=result.relative_to(out).as_posix(),measurement_sha256=checksum(result))
            elif name=="compile_rp2040":
                fw=next(binaries.glob("*.uf2"))
                data=fw.read_bytes()
                assert len(data)>=512 and len(data)%512==0
                for k in range(0,len(data),512):
                    m1,m2,flags,_,size,i,count,family=struct.unpack_from("<8I",data,k)
                    assert (m1,m2)==(0x0a324655,0x9e5d5157) and flags & 0x2000
                    assert 0<size<=476 and i==k//512 and count==len(data)//512 and family==0xe48bff56
                    assert struct.unpack_from("<I",data,k+508)[0]==0x0ab16f30
                report["artifact"]=dict(bytes=len(data),sha256=checksum(fw),format="RP2040 UF2",uploaded=False)
    except Exception as exc:
        report.update(status="failed",reason=f"{type(exc).__name__}: {exc}")
    finally:
        report["elapsed_s"]=round(monotonic()-began,3)
        print(f"{report.get('status','interrupted')} {name} · {report['elapsed_s']} s",flush=True)
    return report


def run(args):
    dest=args.out.resolve()
    if dest.is_relative_to(ROOT):
        raise ValueError("归档和验收日志应保存在项目目录外")
    sha=subprocess.check_output(["git","rev-parse","--verify","--end-of-options",args.ref+"^{commit}"],
                                cwd=ROOT,text=True).strip()
    if args.group and (args.suite!="release" or args.only):
        raise ValueError("--group 配合 --suite release 使用；单项改用 --only")
    if args.only:
        selected=tuple(dict.fromkeys(args.only))
    elif args.suite=="release":
        selected=tuple(name for name,c in RELEASE.items() if not args.group or c.group in args.group)
        if args.release_zip and not args.group:
            selected+=("installed_examples",)
    else:
        selected=BASE
    unknown=set(selected)-set(BASE)-set(RELEASE)-{"installed_examples"}
    if unknown:
        raise ValueError("未列入经审阅的组合检查："+", ".join(sorted(unknown)))
    tracked=set(subprocess.check_output(["git","ls-tree","-r","--name-only","-z",sha],cwd=ROOT).decode("utf8").split("\0"))
    missing={}
    for name in selected:
        required=([f"checks/{name}.py"] if name!="compile_rp2040" else
                  ["examples/Arm500_R2/firmware/R2EncoderFeedback/R2EncoderFeedback.ino"])
        if name in RELEASE:
            required.extend(RELEASE[name].files)
        absent=[path for path in required if path not in tracked]
        if absent:
            missing[name]="此固定提交未包含 "+", ".join(absent)
    release_zip=args.release_zip.resolve() if args.release_zip else None
    if "installed_examples" in selected:
        if release_zip is None:
            missing["installed_examples"]="需要 --release-zip 指定同一提交生成的便携 ZIP"
        else:
            with ZipFile(release_zip) as z:
                commit=json.loads(z.read("ArmStudio/portable-manifest.json")).get("application_git_commit")
            if commit!=sha:
                raise ValueError(f"发行 ZIP 对应提交 {commit}，当前验收目标为 {sha}")
    elif release_zip:
        raise ValueError("--release-zip 用于 --suite release 或 --only installed_examples")
    python=str(args.python.resolve()) if args.python else sys.executable
    embedded=Path(python).parent.parent/"portable-manifest.json"
    if embedded.is_file() and json.loads(embedded.read_text("utf8"))["application_git_commit"]!=sha:
        raise ValueError("所选便携解释器与固定提交不匹配")
    if args.list:
        print(f"提交 {sha} · {len(selected)} 项")
        for name in selected:
            case=RELEASE.get(name)
            description=f"{case.group} / {case.purpose} / {case.timeout} s" if case else name
            print(f"{name:23} {description}"+(" · "+missing[name] if name in missing else ""))
            if case and case.files:
                print("    输入 "+"、".join(case.files))
            if name=="long_run":
                print("    分别执行 generate、analysis、replay，共享同一临时工程外记录目录")
        return 2 if missing else 0
    out=always_new(dest,f"验收 {sha[:8]} ")
    (out/"logs").mkdir()
    (out/"measurements").mkdir()
    (out/"试验副本").mkdir()
    archive=out/"中文 归档工程"
    package=out/"source.zip"
    subprocess.run(["git","archive","--format=zip","-o",str(package),sha],cwd=ROOT,check=True)
    with ZipFile(package) as z:
        z.extractall(archive)
    catalog=classify(archive)
    cli=installed_cli()
    version=subprocess.check_output([python,"-c","import platform; print(platform.python_version())"],text=True).strip()
    report=dict(commit=sha,started_utc=datetime.now(timezone.utc).isoformat(),source_archive_sha256=checksum(package),
                root=str(out),source=str(archive),python=python,python_version=version,suite="selection" if args.only else args.suite,
                release_zip=str(release_zip) if release_zip else None,release_zip_sha256=checksum(release_zip) if release_zip else None,
                gui_parallelism=1,compute_parallelism=args.jobs,inventory=catalog,cli=cli,cases=[])
    output=out/"report.json"

    def save(row):
        report["cases"].append(row)
        output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")

    print(f"归档提交 {sha}\n结果目录 {out}",flush=True)
    for name,why in missing.items():
        save(dict(name=name,status="unavailable",reason=why))
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures=[pool.submit(one,archive,out,name,cli,python,release_zip)
                 for name in COMPUTE if name in selected and name not in missing]
        for future in as_completed(futures):
            save(future.result())
    for name in (*DESKTOP,"firmware","compile_rp2040",*RELEASE,"installed_examples"):
        if name not in selected or name in missing:
            continue
        if name in ("firmware","compile_rp2040") and not cli:
            save(dict(name=name,status="unavailable",reason="未找到已安装 Arduino CLI"))
        else:
            save(one(archive,out,name,cli,python,release_zip))
    compact=portable_report(out,report)
    (out/"portable-report.json").write_text(json.dumps(compact,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print(output,flush=True)
    return int(any(r["status"]!="passed" for r in report["cases"]))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref",default="HEAD")
    parser.add_argument("--out",type=Path,default=ROOT.parent/"releases/ArmStudio/组合验收")
    parser.add_argument("--jobs",type=int,choices=(1,2),default=2)
    parser.add_argument("--only",nargs="+",help="只重做指定的已登记用例")
    parser.add_argument("--suite",choices=("base","release"),default="base",help="base 为原 25 项，release 为扩展矩阵")
    parser.add_argument("--group",choices=GROUPS,nargs="+",help="release 中的一个或多个分组")
    parser.add_argument("--list",action="store_true",help="只核对目标提交的用例与输入，不创建目录、不运行")
    parser.add_argument("--python",type=Path,help="替代当前环境执行各用例，例如同提交解压后的 runtime/python.exe")
    parser.add_argument("--release-zip",type=Path,help="另验同提交的完整 Windows 发行包及只读安装目录")
    raise SystemExit(run(parser.parse_args()))
