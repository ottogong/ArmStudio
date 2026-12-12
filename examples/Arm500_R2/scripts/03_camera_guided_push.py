"""Arm500 R2：从相机定位单个方块，按测得位置接近、推移并复测。"""
from math import acos, atan2
from studio.vision import colored_tops, draw_tops


def locate():
    frame = arm.capture("overhead", depth=True)
    # 50 mm 方块顶面，排除小反光块；部分遮挡时允许短边缩短。
    faces = [o for o in colored_tops(frame) if all(.035 < n < .061 for n in o["sides_m"])]
    if len(faces) != 1:
        raise RuntimeError(f"需要看到一个完整的橙色方块顶面，当前候选数 {len(faces)}")
    arm.show_image("R2 · 相机定位", draw_tops(frame, faces))
    return faces[0]["world_m"][:2]


def pose(x, y):
    # 此示例使用 R2 锁紧档：两根 300 mm 杆，肩在世界 (0,-150) mm，腕保持朝向 0。
    dx, dy = x, y+.150
    cosine = (dx*dx+dy*dy-.18)/.18
    if abs(cosine)>1:
        raise ValueError("目标超出两段 R2 臂长")
    elbow = acos(cosine)
    shoulder = atan2(dy,dx)-elbow/2
    return dict(J1=shoulder,J2=elbow,J3=-elbow-shoulder)


arm.reset()
arm.wait(.2)
x, y = locate()
print(f"初次视觉测量 ({x*1000:.1f}, {y*1000:.1f}) mm")
arm.start_recording("overhead", fps=10)
try:
    arm.trajectory([(1., dict(pose(x+.072,y+.055),jaw=0.)),
                    (2., pose(x+.065,y)), (2.65,pose(x+.055,y)),
                    (3.95,pose(x+.008,y))])
    touched = any({c["a"],c["b"]}=={"cube","left_pad"} for c in arm.contacts())
    # 退开后复测，避免指背遮住被测顶面。
    arm.trajectory([(.6,pose(x+.075,y)),(1.25,pose(x+.095,y+.065))])
    arm.set_target("jaw",.008)
    arm.wait(.4)
    end_x, end_y = locate()
    moved = 1000*(x-end_x)
    print(f"指背接触 {touched}；相机复测沿 −X 推移 {moved:.1f} mm，横向偏差 {(end_y-y)*1000:.1f} mm")
    if not touched or moved < 20:
        raise RuntimeError("未达到该预设的接触和视觉位移条件")
finally:
    arm.stop_recording()
