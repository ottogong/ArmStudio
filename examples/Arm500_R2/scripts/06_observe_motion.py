"""从当前现场观察接下来的 200 ms，并留下可在三维回放中逐帧查看的 RGB-D。"""
from math import dist

before = arm.state()
arm.mark("观察开始")
arm.measure("方块位移", 0, "mm")
arm.start_recording("overhead", fps=25, depth=True)
try:
    for _ in range(5):
        arm.wait(0.04)
        current = arm.state()["objects"]["cube"]
        arm.measure("方块位移", 1000 * dist(before["objects"]["cube"], current), "mm")
finally:
    recording = arm.stop_recording()
after = arm.state()
arm.mark("观察结束")

travel = dist(before["objects"]["cube"], after["objects"]["cube"])
print(f"仿真 {before['time']:.3f} 到 {after['time']:.3f} s，方块位移 {travel*1000:.3f} mm")
print(f"俯视相机已保存 {recording['frames']} 帧 RGB-D")
