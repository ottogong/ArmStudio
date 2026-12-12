"""从工程 CSV 读取肩轴试验，并在运行日志中留下实际使用的原始字节。"""
import csv
from io import StringIO
from math import degrees, radians

raw = arm.read_input("data/肩轴试验.csv")
rows = csv.DictReader(StringIO(raw.decode("utf-8-sig")))
points = [(float(row["时间_s"]), {"shoulder": radians(float(row["目标_deg"]))}) for row in rows]
arm.trajectory(points)
angle = degrees(arm.joints()["shoulder"]["value"])
arm.measure("结束时肩轴实际角", angle, "deg")
print(f"读取 {len(raw)} 字节，执行 {len(points)} 个路点，结束时肩轴实际角 {angle:.6f}°")
