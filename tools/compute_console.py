"""ArmStudio 只计算便携版 · V2 双轴、动力学与标准输入输出"""
import argparse
import multiprocessing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parent
if ROOT.name=="tools" and (ROOT.parent/"studio/headless.py").is_file():
    ROOT=ROOT.parent  # Same entry can be exercised directly in a full checkout or installation.
    sys.path.insert(0,str(ROOT))
TEMPLATE = ROOT/"examples/V2_J1_J2"


def main(argv=None):
    os.environ["ARMSTUDIO_NO_RENDER"]="1"
    os.environ["MUJOCO_GL"]="disable"
    argv = list(sys.argv[1:] if argv is None else argv)
    launcher="compute.cmd" if os.name=="nt" else "sh compute.sh"
    python_launcher=".\\runtime\\python.exe" if os.name=="nt" else "sh compute.sh python"
    parser = argparse.ArgumentParser(description=__doc__, prog=launcher,
        epilog=f"在此目录以 {python_launcher} 启动自己的 Python 程序。详细示例见 使用说明.md。")
    sub=parser.add_subparsers(dest="command",metavar="命令")
    sub.add_parser("demo",help="在临时工程中运行 V2 双轴原生示例")
    new=sub.add_parser("copy",help="把干净 V2 工程复制到指定的新目录或空目录")
    new.add_argument("destination",type=Path)
    if (ROOT/"studio/v2_layout.py").is_file():
        layout=sub.add_parser("layout",help="把 V2 裸臂另存到新目录，可更换大臂孔位或底座世界位姿")
        layout.add_argument("source",type=Path)
        layout.add_argument("destination",type=Path)
        layout.add_argument("--upper-mm",type=int,choices=(290,300,310,320),help="肩轴至肘轴的孔距，毫米")
        layout.add_argument("--base-mm",metavar=("X","Y","Z"),nargs=3,type=float,help="整个底座的世界位置，毫米")
        layout.add_argument("--base-deg",metavar=("RX","RY","RZ"),nargs=3,type=float,help="与场景一致的底座 XYZ 欧拉角，度")
    script=sub.add_parser("run",help="执行普通项目脚本，支持 input()、指令时钟记录")
    script.add_argument("project",type=Path)
    script.add_argument("script",help="相对工程的脚本名，或绝对路径")
    script.add_argument("--record",action="store_true")
    script.add_argument("--from-checkpoint",type=Path)
    space=sub.add_parser("space",help="计算双轴构型直线、末端路径与占用网格")
    space.add_argument("project",nargs="?",type=Path,default=TEMPLATE)
    for key in ("--start-deg","--end-deg"):
        space.add_argument(key,nargs=2,type=float,metavar=("J1","J2"))
    space.add_argument("--samples",type=int)
    space.add_argument("--grid",nargs=2,type=int,metavar=("NX","NY"))
    space.add_argument("--compare-paths",action="store_true")
    if (ROOT/"studio/cspace_differential.py").is_file():
        space.add_argument("--local",action="store_true",help="查询当前或 --start-deg 指定姿态的端面切向量，世界 mm/度")
    space.add_argument("--route",type=Path)
    space.add_argument("--from-checkpoint",type=Path)
    space.add_argument("--output",type=Path)
    space.add_argument("--csv",type=Path)
    space.add_argument("--overwrite",action="store_true")
    sub.add_parser("waypoints",help="按原仿真时间试走路点，导出逐步 JSONL")
    sub.add_parser("stdio",help="启动 JSONL 局部进程接口")
    if (ROOT/"studio/cspace_plot.py").is_file():
        sub.add_parser("chart",help="从构型或双路线 JSON 生成可离线浏览的单文件 HTML")
    if (ROOT/"studio/encoder_report.py").is_file():
        sub.add_parser("encoder",help="离线汇总编码器观察角差并查看某个主机时刻")
    if (ROOT/"studio/gamepad_trial.py").is_file():
        sub.add_parser("tape",help="按已录输入带在仿真步上重走，不连接手柄；缺省使用 V2 与键盘示例带")
    try:
        if argv[:1]==["chart"] and (ROOT/"studio/cspace_plot.py").is_file():
            from studio.cspace_plot import main as chart
            return chart(argv[1:])
        if argv[:1]==["tape"] and (ROOT/"studio/gamepad_trial.py").is_file():
            from studio.gamepad_trial import main as replay
            take=ROOT/"assets/telemetry/keyboard-demo.pad.json"
            if not take.is_file():
                take=ROOT/"examples/bench/input/recordings/keyboard-demo.pad.json"
            return replay(argv[1:],default_project=TEMPLATE,default_take=take)
        if argv[:1]==["encoder"] and (ROOT/"studio/encoder_report.py").is_file():
            from studio.encoder_report import main as encoders
            return encoders(argv[1:])
        if argv[:1]==["stdio"]:
            from studio.headless_stream import main as serve
            return serve(argv[1:] or [str(TEMPLATE)])
        if argv[:1]==["waypoints"]:
            from studio.waypoint_run import main as trial
            return trial(argv[1:])
        args=parser.parse_args(argv)
        if args.command is None:
            parser.print_help()
            return 0
        if args.command=="layout":
            import json
            from math import radians,degrees
            from studio.project import Project
            from studio.v2_layout import inspect_layout,Layout,save_variant
            if args.upper_mm is None and args.base_mm is None and args.base_deg is None:
                parser.error("请至少指定 --upper-mm、--base-mm 或 --base-deg 中的一项")
            dst=args.destination.resolve()
            if dst.is_relative_to(ROOT):
                parser.error("请选择安装目录以外的个人工程位置")
            source=Project.open(args.source.resolve())
            current=inspect_layout(source)
            wanted=Layout(args.upper_mm if args.upper_mm is not None else current.arm_mm,
                          tuple(args.base_mm) if args.base_mm is not None else current.base_mm)
            euler=None if args.base_deg is None else [radians(n) for n in args.base_deg]
            out=save_variant(source,wanted,dst,base_euler_rad=euler)
            print(json.dumps(dict(format="armstudio.v2-layout/v1",project=str(out.root),
                                  upper_mm=wanted.arm_mm,base_mm=wanted.base_mm,
                                  base_euler_deg=[degrees(x) for x in out.data["base"]["euler"]]),ensure_ascii=False))
            return 0
        if args.command=="space":
            from studio.cspace_cli import run
            if args.route and any(x is not None for x in (args.start_deg,args.end_deg,args.from_checkpoint)):
                parser.error("--route 已含现场与端点，不能同时指定端点或另一个现场")
            if args.compare_paths and args.grid:
                parser.error("双路线对照和占用网格请分别运行")
            return run(args.project.resolve(),args)
        from studio.example_workspace import copy_template, ensure_example_workspace, settings_directory
        if args.command=="copy":
            dest=args.destination.resolve()
            if dest.is_relative_to(ROOT):
                parser.error("请选择计算包目录以外的个人工程位置")
            print(copy_template(TEMPLATE,dest).root)
            return 0
        from studio.cli_run import run
        if args.command=="demo":
            with TemporaryDirectory(prefix="ArmStudio V2 demo ") as tmp:
                project=copy_template(TEMPLATE,Path(tmp)/"V2")
                return run(project.root,project.data["scripts"][0])
        project=args.project.resolve()
        if project in (TEMPLATE,TEMPLATE/"project.json"):
            profile=os.environ.get("ARMSTUDIO_COMPUTE_HOME")
            if not profile:
                os.environ.pop("ARMSTUDIO_SETTINGS_DIR",None)
                profile=settings_directory().with_name("ArmStudioCompute")
            project=ensure_example_workspace(TEMPLATE,profile=profile)
            print(f"COMPUTE_PROJECT={project.parent}",file=sys.stderr,flush=True)
        return run(project,args.script,record=args.record,checkpoint=args.from_checkpoint)
    except (OSError,ValueError,RuntimeError,ImportError) as exc:
        print(f"计算未完成 · {exc}",file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__=="__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
