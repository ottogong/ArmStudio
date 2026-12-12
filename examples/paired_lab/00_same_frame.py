"""在 B125 的位置驱动上复演一段双沙盒实录。F5 运行，可直接修改下一行。"""
source = "2d"  # "2d" 选二维反馈，"3d" 选三维反馈。

import csv
from math import degrees, radians
from pathlib import Path

speed = 0.5  # 半速复演
if source not in ("2d", "3d"):
    raise ValueError('source 可填 "2d" 或 "3d"')

path = Path(arm.project_dir()) / "data" / "paired.csv"
with path.open(encoding="utf-8-sig", newline="") as stream:
    rows = list(csv.DictReader(stream))

arm.reset()
start_ns = int(rows[0]["source_ns"])
points = []
for row in rows:
    elapsed = (int(row["source_ns"]) - start_ns) / 1_000_000_000
    goal = {j: radians(float(row[f"{source}_{j}_feedback_deg"])) for j in ("J1", "J2")}
    points.append((0.02 + elapsed / speed, goal))

print(f"来源 {source}，共 {len(points)} 帧，按 {speed} 倍速将反馈角作为位置目标")
arm.trajectory(points)  # 两帧之间由控制器平滑过渡，模型关节实际跟踪。
arm.wait(0.6)           # 保持末目标，让执行器稳定。
measured = arm.joints()
for j in ("J1", "J2"):
    recorded = float(rows[-1][f"{source}_{j}_feedback_deg"])
    actual = degrees(measured[j]["value"])
    print(f"{j} 记录末角 {recorded:+.5f}°，现场测角 {actual:+.5f}°")
