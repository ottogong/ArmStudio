"""一代 B125 仿真试车。两轴转动，夹爪固定为 30 mm 微张。"""
from math import radians

arm.reset()
for a,b in [(18,-35),(-25,50),(0,0)]:
    arm.trajectory([(1.6,{"J1":radians(a),"J2":radians(b)})])
    arm.wait(.25)
    tcp=arm.pose()["pos"]
    print(f"J1 {a:+d}°  J2 {b:+d}°  末端 XYZ (mm)",[round(v*1000,2) for v in tcp])
