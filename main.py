"""启动 ArmStudio，或在无界面模式下运行同一项目脚本。"""
import argparse
import multiprocessing
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description="ArmStudio 机械臂工作台")
    parser.add_argument("project", nargs="?", help="项目文件 project.json")
    parser.add_argument("--script", help="无界面执行项目内的 Python 脚本")
    parser.add_argument("--example-copy",type=Path,metavar="空目录",help="将所选内置模板复制为独立新工程，并在其中运行脚本")
    parser.add_argument("--tool", choices=("editor", "gamepad", "gamepad-panel", "cspace", "vision", "desk-cv"),
                        help="启动后打开 Python 编辑器、手柄窗口、停靠手柄面板、双轴构型图、视觉实验室或视觉清洗与场景")
    parser.add_argument("--record",action="store_true",help="使用桌面指令时钟，保存可分析与三维回放的脚本记录")
    parser.add_argument("--from-checkpoint",metavar="FILE",help="从保存的动力学现场开始运行脚本或构型计算，支持工程相对路径或绝对路径")
    parser.add_argument("--no-render",action="store_true",help="只计算，在脚本中禁用相机和三维渲染")
    parser.add_argument("--cspace",action="store_true",help="无渲染导出双轴构型直线、世界端点与可选碰撞网格")
    parser.add_argument("--local",action="store_true",help="配合 --cspace，查看当前构型每轴正转的端面切向量；可用 --start-deg 指定两轴姿态")
    parser.add_argument("--compare-paths", action="store_true",
                        help="配合 --cspace，用相同端点对照关节直线与端面直线，不移动仿真")
    parser.add_argument("--start-deg",nargs=2,type=float,metavar=("J1","J2"))
    parser.add_argument("--end-deg",nargs=2,type=float,metavar=("J1","J2"))
    parser.add_argument("--samples",type=int,help="构型线段采样点数，含首末")
    parser.add_argument("--grid",nargs=2,type=int,metavar=("NX","NY"),help="计算静态场景中的构型占用网格")
    parser.add_argument("--route",type=Path,metavar="FILE.armroute",help="用构型图导出的原现场和折线做无渲染复算")
    parser.add_argument("--output",metavar="JSON",type=Path,help="将构型空间结果写入 JSON")
    parser.add_argument("--csv",type=Path,help="另存关节弧度与末端世界坐标轨迹")
    parser.add_argument("--overwrite",action="store_true",help="允许覆盖明确指定的输出文件")
    args = parser.parse_args()
    if args.cspace and (args.tool or args.script or args.record):
        parser.error("--cspace 为独立的无渲染操作")
    if args.compare_paths and (not args.cspace or args.grid is not None):
        parser.error("--compare-paths 需要 --cspace。碰撞网格请单独用 --cspace --grid 导出")
    if args.local and not args.cspace:
        parser.error("--local 需要 --cspace")
    if not args.cspace and any(v is not None for v in (args.start_deg,args.end_deg,args.samples,args.grid,args.output,args.csv,args.route)):
        parser.error("这些构型参数需要 --cspace")
    if args.route and any(v is not None for v in (args.start_deg,args.end_deg,args.from_checkpoint)):
        parser.error("--route 已包含折线和现场，不能同时指定起终点或另一个现场")
    if args.overwrite and not args.cspace:
        parser.error("--overwrite 需要 --cspace")
    if args.no_render and not (args.script or args.cspace):
        parser.error("--no-render 需要 --script 或 --cspace")
    if args.record and not args.script:
        parser.error("--record 需要 --script")
    if args.example_copy is not None and not args.script:
        parser.error("--example-copy 需要 --script 和内置示例工程")
    if args.from_checkpoint and not (args.script or args.cspace):
        parser.error("--from-checkpoint 需要 --script 或 --cspace")
    if args.tool and args.script:
        parser.error("--tool 用于桌面启动，不能与 --script 同时使用")
    if args.no_render or args.cspace:
        import os
        os.environ["MUJOCO_GL"]="disable"
        os.environ["ARMSTUDIO_NO_RENDER"]="1"
    source = Path(args.project).resolve() if args.project else ROOT / ("examples/V2_J1_J2/project.json" if args.cspace else "examples/bench/project.json")
    if args.cspace:
        from studio.cspace_cli import run
        try:
            return run(source,args)
        except (ValueError,OSError,RuntimeError) as exc:
            parser.exit(2,f"构型空间未完成 · {exc}\n")
    if args.script:
        from studio.cli_run import ExampleSelectionError, run
        try:
            return run(source,args.script,record=args.record,checkpoint=args.from_checkpoint,example_copy=args.example_copy)
        except ExampleSelectionError as exc:
            parser.exit(2,f"未能运行示例 · {exc}\n")

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox
    from studio.control import Session
    from studio.start_plane import desktop_project
    from studio.recent_projects import RecentProjects, settings_directory
    from studio.ui import MainWindow
    app = QApplication(sys.argv[:1])
    app.setApplicationName("ArmStudio")
    app.setWindowIcon(QIcon(str(ROOT/"assets/armstudio.ico")))
    recent = RecentProjects(settings_directory() / "startup.json")
    restore = recent.resolve(recent.data["last"]) if recent.data["restore"] and not args.project else None
    # 桌面视觉与普通入口使用同一工作平面。老工具快捷方式保留原来的示例。
    layout = args.tool in (None, "desk-cv")
    initial = source if args.project or not layout else None
    warning = ""
    try:
        try:
            project = desktop_project(recent.profile, restore or initial)
            session = Session(project)
        except Exception as exc:
            if restore is None:
                raise
            project = desktop_project(recent.profile, initial)
            warning = f"未能恢复 {restore.parent.name}，已打开{project.data.get('name', project.root.name)}。{exc}"
            session = Session(project)
        window = MainWindow(project, recent=recent, session=session,
                            remember_start=bool(args.project or restore) and not warning)
        if layout:
            window.workspace.select("layout")
        if warning:
            window.log(warning)
            window.statusBar().showMessage(warning, 15000)
    except Exception as exc:
        QMessageBox.critical(None, "ArmStudio · 启动失败", str(exc))
        raise
    window.show()
    from studio.block_link import enable_block_sync
    enable_block_sync(window)
    if args.tool:
        from PySide6.QtCore import QTimer
        def open_tool():
            if args.tool == "desk-cv":
                from studio.region_layout import PRESETS
                window.workspace.board.load(PRESETS["视觉清洗与场景"])
                return
            if args.tool == "gamepad-panel":
                window.workspace.select("observe")
                window.show_tool("gamepad", dock=True)
                return
            if args.tool=="cspace":
                window.workspace.select("observe")
                dock=window.show_tool("cspace")
                dock.example()
                return
            tool = window.show_tool(args.tool)
            if args.tool == "gamepad":
                tool.view_button.setChecked(True)
        QTimer.singleShot(0, open_tool)
    return app.exec()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
