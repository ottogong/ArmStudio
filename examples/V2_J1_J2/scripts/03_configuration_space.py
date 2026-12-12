"""固定 J2，先看 J1/J2 直线与端面圆弧，再在本次仿真中转动。无需相机。"""
from math import degrees, dist, radians

joints = arm.joints()
start = [joints[name]["value"] for name in ("J1","J2")]
q = joints["J1"]
span = radians(30)
end = [start[0]+span if start[0]+span<=q["maximum"] else max(q["minimum"],start[0]-span),start[1]]
path = arm.configuration_segment(start,end,81)
frames = path["samples"]
arc = sum(dist(a["xyz"],b["xyz"]) for a,b in zip(frames,frames[1:]))
chord = dist(frames[0]["xyz"],frames[-1]["xyz"])
print(f"固定 J2 {degrees(start[1]):.2f}°，J1 从 {degrees(start[0]):.2f}° 到 {degrees(end[0]):.2f}°")
print(f"端面沿弧 {arc*1000:.2f} mm，首末直线距离 {chord*1000:.2f} mm")
if any(frame["blocked"] for frame in frames):
    print("几何采样中发现受阻构型，保持原姿态。")
else:
    arm.trajectory([(1.5,dict(zip(path["names"],end)))])
    arm.wait(.25)
    print("实际仿真端面 XYZ (mm)",[round(v*1000,2) for v in arm.pose()["pos"]])
