"""外部 Python 例程。以所选工程当前姿态起步，输出冻结正解和实际步进后的世界坐标。"""
import argparse
import json
import os
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", nargs="?", type=Path, help="工程目录或 project.json，默认 V2 双轴裸臂")
    parser.add_argument("--steps", type=int, default=100, help="推进多少个物理步，默认 100")
    args = parser.parse_args()
    if args.steps < 0:
        parser.error("--steps 须为非负整数")

    # 专用计算进程在首次加载 MuJoCo 前选择关闭图形后端。
    os.environ["MUJOCO_GL"] = "disable"
    adjacent = Path(__file__).resolve().parents[1]
    if (adjacent/"studio/headless.py").is_file():
        sys.path.insert(0, str(adjacent))
    from studio import headless

    project = args.project or Path(headless.__file__).resolve().parents[1]/"examples/V2_J1_J2"
    with headless.open_project(project) as arm:
        space = headless.freeze(arm)
        axis = space.names[0]
        start = headless.snapshot(arm, space.names)
        goal = list(space.start)
        lo, hi = space.limits[0]
        bound = hi if hi-goal[0] >= goal[0]-lo else lo
        goal[0] += .2*(bound-goal[0])
        line = space.line(space.start, goal, samples=21)
        blocked = any(row["blocked"] for row in line["samples"])
        if not blocked:
            arm.set_target(axis, goal[0])
            headless.advance_steps(arm, args.steps)
        print(json.dumps(dict(start=start, geometric_goal=line["samples"][-1], blocked=blocked,
                              executed_steps=0 if blocked else args.steps, dt_s=arm.dt,
                              feedback=headless.snapshot(arm, space.names)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
