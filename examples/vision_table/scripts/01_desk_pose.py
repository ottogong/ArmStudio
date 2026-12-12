"""从彩色像素检测四张桌码，用 Pocket3 同一套算法测三色方块。"""
from studio.vision_source import Processor

markers = Processor("markers")
pocket = Processor("pocket")
arm.reset()
for index in range(9):
    arm.wait(.05)
    sample = arm.capture("overhead")
    # 算法只取得像素、内参和时刻。位姿与方块状态不参与图像测量。
    visual = {k: sample[k] for k in ("bgr", "K", "time")}
    if index == 0:
        labels, tags = markers.apply(visual, index)
        arm.show_image("四角桌码", labels)
        print("检测到的桌码", sorted(tags["ids"]))
    overlay, result = pocket.apply(visual, index)
arm.show_image("Pocket3 · 顶面测量", overlay)
print(result["pose"])
for row in result["objects"]:
    if row.get("x_mm") is not None:
        print(f"{row['color']}  ({row['x_mm']:.2f}, {row['y_mm']:.2f}) mm  "
              f"{row['theta_deg']:.2f}°  稳定={row['stable']}")
