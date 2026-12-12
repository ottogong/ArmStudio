"""根据 RGB-D 测得的方块位移结束推程，录像同步记录编码器样本。"""
from math import dist

from studio.vision import colored_tops, draw_tops

arm.reset()
arm.wait(.2)
print("本次采集目录", arm.start_recording("overhead", fps=12, depth=True))
initial = None
try:
    # 每次增加一点肩轴目标。停止条件来自像素与深度测量。
    for i in range(22):
        frame = arm.capture("overhead", depth=True)
        tops = colored_tops(frame)
        if not tops:
            raise RuntimeError("相机未见橙色顶面，请检查视野、颜色与顶面高度")
        xy = tops[0]["world_m"][:2]
        if initial is None:
            initial = xy
        distance_mm = 1000 * dist(initial, xy)
        arm.show_image("RGB-D 顶面测量", draw_tops(frame, tops))
        if distance_mm >= 30:
            print(f"视觉条件达到，测得位移 {distance_mm:.1f} mm")
            break
        arm.trajectory([(.09, {"shoulder": .025*(i+1), "elbow": 0})])
    else:
        raise RuntimeError("在给定行程内未观测到 30 mm 位移")
finally:
    print("录像记录", arm.stop_recording())
